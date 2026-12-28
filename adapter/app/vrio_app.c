/* Virtual Remote IO: OpENer application emulating an OMRON NX-EIC202.
 *
 * Replaces OpENer's POSIX sampleapplication.c (same callback set). Process
 * data is exchanged with the Python service through shared memory
 * (docs/shm-layout.md, vrio_shm.h).
 *
 * conn_state rules (Exclusive Owner connection only; Input Only / Listen Only
 * connections change only io_conn_count and forward_open/timeout counters):
 *   Opened   -> outputs cleared, IDLE until a Run header arrives
 *   Run hdr  -> RUN, outputs follow the received data
 *   Idle hdr -> IDLE, outputs cleared
 *   TimedOut -> TIMEOUT, outputs cleared
 *   Closed   -> NONE, outputs cleared; but TIMEOUT is kept if the owner had
 *               timed out: OpENer closes the timed-out connection right after
 *               (it drops the originator's TCP session, or the PLC re-opens),
 *               which would otherwise make TIMEOUT unobservable.
 *
 * io_conn_count is not tracked with +1/-1 on events: OpENer can report Closed
 * twice for one connection (cascade close of Input/Listen Only after an EO
 * timeout; Closed after TimedOut). It is recounted from OpENer's
 * connection_list (IO connections in Established state). During a Closed or
 * TimedOut callback the connection is still Established, so the recount runs
 * on Opened (the new connection is already Established) and on every
 * HandleApplication() cycle (each OpENer timer tick), which publishes the
 * corrected count within one tick after a close/timeout.
 */
#include <signal.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "opener_api.h"
#include "appcontype.h"
#include "trace.h"
#include "cipidentity.h"
#include "ciptcpipinterface.h"
#include "cipqos.h"
#include "nvdata.h"
#include "cipconnectionobject.h"
#include "doublylinkedlist.h"
#if defined(OPENER_ETHLINK_CNTRS_ENABLE) && 0 != OPENER_ETHLINK_CNTRS_ENABLE
  #include "cipethernetlink.h"
  #include "ethlinkcbs.h"
#endif

#include "vrio_conf.h"
#include "vrio_link.h"
#include "vrio_shm.h"

#define VRIO_DEFAULT_CONF "/etc/vrio/adapter.conf"

enum { CONN_NONE = 0, CONN_RUN = 1, CONN_IDLE = 2, CONN_TIMEOUT = 3 };

/* Defined in OpENer (cipioconnection.c / main.c) without a public header. */
extern EipUint32 g_run_idle_state;
extern volatile int g_end_stack;

static VrioConf s_conf;
static VrioShm *s_shm;
static EipUint8 s_in_data[VRIO_AREA_MAX];  /* T->O, Input assembly  */
static EipUint8 s_out_data[VRIO_AREA_MAX]; /* O->T, Output assembly */
static uint8_t s_conn_state = CONN_NONE;
static uint16_t s_io_conn_count;
static VrioLink s_link;
static bool s_accepts; /* false = as if this device had no power */

static uint16_t count_io_connections(void) {
  uint16_t n = 0;
  for (const DoublyLinkedListNode *node = connection_list.first; NULL != node;
       node = node->next) {
    const CipConnectionObject *c = node->data;
    if (ConnectionObjectIsTypeIOConnection(c) &&
        kConnectionObjectStateEstablished == ConnectionObjectGetState(c)) {
      n++;
    }
  }
  return n;
}

static void publish_state(uint8_t state) {
  s_conn_state = state;
  vrio_shm_set_status(s_shm, s_conn_state, s_io_conn_count);
}

static void clear_outputs(void) {
  memset(s_out_data, 0, sizeof s_out_data);
  vrio_shm_clear_out(s_shm);
}

/* OpENer's main() ignores ApplicationInitialization()'s result in release
 * builds, so a fatal setup error terminates the process here. */
static EipStatus fatal(const char *msg) {
  fprintf(stderr, "vrio: %s\n", msg);
  exit(EXIT_FAILURE);
  return kEipStatusError;
}

/* PID 1 in a container ignores SIGTERM by default: end the stack loop. */
static void on_sigterm(int sig) {
  g_end_stack = sig;
}

static void install_sigterm_handler(void) {
  struct sigaction sa;
  memset(&sa, 0, sizeof sa);
  sa.sa_handler = on_sigterm;
  sigemptyset(&sa.sa_mask);
  sigaction(SIGTERM, &sa, NULL);
}

EipStatus ApplicationInitialization(void) {
  setvbuf(stdout, NULL, _IOLBF, 0);

  const char *path = getenv("VRIO_CONF");
  if (NULL == path || '\0' == *path) {
    path = VRIO_DEFAULT_CONF;
  }
  if (0 != vrio_conf_load(path, &s_conf)) {
    return fatal("failed to load adapter conf");
  }
  if (s_conf.in_size > VRIO_AREA_MAX || s_conf.out_size > VRIO_AREA_MAX) {
    return fatal("in_size/out_size exceeds 64 bytes");
  }

  SetDeviceVendorId(s_conf.vendor_id);
  SetDeviceType(s_conf.device_type);
  SetDeviceProductCode(s_conf.product_code);
  SetDeviceRevision(s_conf.rev_major, s_conf.rev_minor);
  SetDeviceSerialNumber(s_conf.serial);
  SetDeviceProductName(s_conf.product_name);
  printf("vrio: conf %s: vendor_id=%u device_type=%u product_code=%u "
         "revision=%u.%u serial=%lu product_name=\"%s\" in=%u(%u bytes) "
         "out=%u(%u bytes) config=%u hb=%u/%u shm=%s\n",
         path, s_conf.vendor_id, s_conf.device_type, s_conf.product_code,
         s_conf.rev_major, s_conf.rev_minor, (unsigned long)s_conf.serial,
         s_conf.product_name, s_conf.in_instance, s_conf.in_size,
         s_conf.out_instance, s_conf.out_size, s_conf.config_instance,
         s_conf.input_only_hb, s_conf.listen_only_hb, s_conf.shm_name);

  CreateAssemblyObject(s_conf.in_instance, s_in_data, s_conf.in_size);
  CreateAssemblyObject(s_conf.out_instance, s_out_data, s_conf.out_size);
  /* Size 0: patch 0001 accepts and discards config data of any length. */
  CreateAssemblyObject(s_conf.config_instance, NULL, 0);
  CreateAssemblyObject(s_conf.input_only_hb, NULL, 0);
  CreateAssemblyObject(s_conf.listen_only_hb, NULL, 0);

  ConfigureExclusiveOwnerConnectionPoint(0, s_conf.out_instance,
                                         s_conf.in_instance,
                                         s_conf.config_instance);
  ConfigureInputOnlyConnectionPoint(0, s_conf.input_only_hb,
                                    s_conf.in_instance,
                                    s_conf.config_instance);
  ConfigureListenOnlyConnectionPoint(0, s_conf.listen_only_hb,
                                     s_conf.in_instance,
                                     s_conf.config_instance);

  s_shm = vrio_shm_open(s_conf.shm_name, s_conf.in_size, s_conf.out_size);
  if (NULL == s_shm) {
    return fatal("failed to open shared memory");
  }
  vrio_shm_read_in(s_shm, s_in_data, s_conf.in_size);
  uint32_t timeout_ms;
  if (0 != vrio_link_parse_timeout(getenv("VRIO_INPUT_TIMEOUT_MS"), &timeout_ms)) {
    return fatal("VRIO_INPUT_TIMEOUT_MS must be a whole number from 0 to 3600000");
  }
  vrio_link_init(&s_link, timeout_ms, vrio_shm_input_writes(s_shm),
                 vrio_shm_writer_disconnects(s_shm));
  s_accepts = (0 == timeout_ms);
  if (!s_accepts) {
    printf("vrio: no PLC connection until the inputs are written over Modbus "
           "(timeout %lu ms)\n", (unsigned long)timeout_ms);
  }
  publish_state(CONN_NONE);
  install_sigterm_handler();

  /* NV data callbacks, as in the OpENer sample application. */
  InsertGetSetCallback(GetCipClass(kCipQoSClassCode), NvQosSetCallback,
                       kNvDataFunc);
  InsertGetSetCallback(GetCipClass(kCipTcpIpInterfaceClassCode),
                       NvTcpipSetCallback,
                       kNvDataFunc);

#if defined(OPENER_ETHLINK_CNTRS_ENABLE) && 0 != OPENER_ETHLINK_CNTRS_ENABLE
  {
    CipClass *p_eth_link_class = GetCipClass(kCipEthernetLinkClassCode);
    InsertGetSetCallback(p_eth_link_class, EthLnkPreGetCallback, kPreGetFunc);
    InsertGetSetCallback(p_eth_link_class, EthLnkPostGetCallback,
                         kPostGetFunc);
    for (int idx = 0; idx < OPENER_ETHLINK_INSTANCE_CNT; ++idx) {
      CipAttributeStruct *p_eth_link_attr;
      CipInstance *p_eth_link_inst =
        GetCipInstance(p_eth_link_class, idx + 1);
      OPENER_ASSERT(p_eth_link_inst);
      p_eth_link_attr = GetCipAttribute(p_eth_link_inst, 4);
      p_eth_link_attr->attribute_flags |= (kPreGetFunc | kPostGetFunc);
      p_eth_link_attr = GetCipAttribute(p_eth_link_inst, 5);
      p_eth_link_attr->attribute_flags |= (kPreGetFunc | kPostGetFunc);
    }
  }
#endif

  return kEipStatusOk;
}

/* Called by the connection manager (patch 0002) for every Forward Open. */
bool VrioAcceptsConnections(void) {
  return s_accepts;
}

/* Input writes stopped or came back: drop, or allow, the PLC's connections. */
static void update_link(void) {
  const bool accepts = vrio_link_update(&s_link, vrio_shm_input_writes(s_shm),
                                        vrio_shm_writer_disconnects(s_shm),
                                        vrio_shm_now_ms());
  if (accepts == s_accepts) {
    return;
  }
  s_accepts = accepts;
  if (accepts) {
    printf("vrio: inputs are being written, PLC connections allowed\n");
  } else {
    printf("vrio: writer disconnected or no input write for %lu ms, PLC connections closed\n",
           (unsigned long)s_link.timeout_ms);
    CloseAllConnections();
  }
}

void HandleApplication(void) {
  vrio_shm_heartbeat(s_shm);
  update_link();
  const uint16_t n = count_io_connections();
  if (n != s_io_conn_count) {
    s_io_conn_count = n;
    publish_state(s_conn_state);
  }
}

void CheckIoConnectionEvent(unsigned int output_assembly_id,
                            unsigned int input_assembly_id,
                            IoConnectionEvent io_connection_event) {
  const bool owner = (output_assembly_id == s_conf.out_instance);
  static const char *const names[] = {"opened", "timed out", "closed"};
  printf("vrio: io connection %s (O->T %u, T->O %u)\n",
         (unsigned)io_connection_event < 3 ? names[io_connection_event] : "?",
         output_assembly_id, input_assembly_id);

  switch (io_connection_event) {
    case kIoConnectionEventOpened:
      vrio_shm_inc_forward_open(s_shm);
      s_io_conn_count = count_io_connections();
      if (owner) {
        /* Start from all-OFF; RUN only after the first Run header. Reset the
         * stack's Run/Idle state so that header triggers RunIdleChanged. */
        g_run_idle_state = 0;
        clear_outputs();
        publish_state(CONN_IDLE);
      } else {
        publish_state(s_conn_state);
      }
      break;
    case kIoConnectionEventTimedOut:
      vrio_shm_inc_timeout(s_shm);
      if (owner) {
        g_run_idle_state = 0;
        clear_outputs();
        publish_state(CONN_TIMEOUT);
      } else {
        publish_state(s_conn_state);
      }
      break;
    case kIoConnectionEventClosed:
      if (owner) {
        g_run_idle_state = 0;
        clear_outputs();
        publish_state(CONN_TIMEOUT == s_conn_state ? CONN_TIMEOUT : CONN_NONE);
      } else {
        publish_state(s_conn_state);
      }
      break;
    default:
      break;
  }
}

EipStatus AfterAssemblyDataReceived(CipInstance *instance) {
  if (instance->instance_number == s_conf.out_instance) {
    if (g_run_idle_state & 1u) {
      vrio_shm_write_out(s_shm, s_out_data, s_conf.out_size);
    } else {
      clear_outputs();
    }
    vrio_shm_touch_rx(s_shm);
  }
  /* Config assembly: never reached for Forward Open config data (patch
   * 0001 discards it); any other assembly: nothing to do. */
  return kEipStatusOk;
}

EipBool8 BeforeAssemblyDataSend(CipInstance *instance) {
  if (instance->instance_number == s_conf.in_instance) {
    /* On a failed (contended) read the previous input value is kept. */
    vrio_shm_read_in(s_shm, s_in_data, s_conf.in_size);
  }
  return true;
}

EipStatus ResetDevice(void) {
  CloseAllConnections();
  CipQosUpdateUsedSetQosValues();
  return kEipStatusOk;
}

EipStatus ResetDeviceToInitialConfiguration(void) {
  g_tcpip.encapsulation_inactivity_timeout = 120;
  CipQosResetAttributesToDefaultValues();
  ResetDevice();
  return kEipStatusOk;
}

void *CipCalloc(size_t number_of_elements, size_t size_of_element) {
  return calloc(number_of_elements, size_of_element);
}

void CipFree(void *data) {
  free(data);
}

void RunIdleChanged(EipUint32 run_idle_value) {
  if (run_idle_value & 1u) {
    CipIdentitySetExtendedDeviceStatus(kAtLeastOneIoConnectionInRunMode);
    publish_state(CONN_RUN);
  } else {
    CipIdentitySetExtendedDeviceStatus(
      kAtLeastOneIoConnectionEstablishedAllInIdleMode);
    /* A header-only Idle packet never reaches AfterAssemblyDataReceived. */
    clear_outputs();
    publish_state(CONN_IDLE);
  }
}
