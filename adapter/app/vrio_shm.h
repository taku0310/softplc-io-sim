#ifndef VRIO_SHM_H
#define VRIO_SHM_H
#include <stddef.h>
#include <stdint.h>

/* Layout contract: docs/shm-layout.md */
#define VRIO_SHM_SIZE 256
#define VRIO_SHM_MAGIC 0x4F495256u
#define VRIO_SHM_LAYOUT_VERSION 1
#define VRIO_AREA_MAX 64

typedef struct VrioShm VrioShm;

VrioShm *vrio_shm_open(const char *name, uint16_t in_size, uint16_t out_size);
void vrio_shm_close(VrioShm *);
void vrio_shm_write_out(VrioShm *, const uint8_t *data, size_t len);
void vrio_shm_clear_out(VrioShm *);
/* 0 = consistent read, -1 = 16 failed attempts (keep previous value). */
int vrio_shm_read_in(VrioShm *, uint8_t *dst, size_t len);
void vrio_shm_set_status(VrioShm *, uint8_t conn_state, uint16_t io_conn_count);
void vrio_shm_inc_forward_open(VrioShm *);
void vrio_shm_inc_timeout(VrioShm *);
void vrio_shm_touch_rx(VrioShm *);
void vrio_shm_heartbeat(VrioShm *);
/* Modbus writes of the inputs so far; wraps around. */
uint32_t vrio_shm_input_writes(VrioShm *);
/* Times the Modbus client that kept writing the inputs disconnected; wraps around. */
uint32_t vrio_shm_writer_disconnects(VrioShm *);
uint64_t vrio_shm_now_ms(void);  /* CLOCK_MONOTONIC */

#endif
