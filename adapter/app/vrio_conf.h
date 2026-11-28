#ifndef VRIO_CONF_H
#define VRIO_CONF_H
#include <stdint.h>

typedef struct {
    uint16_t vendor_id, device_type, product_code;
    uint8_t rev_major, rev_minor;
    uint32_t serial;
    char product_name[33];
    uint16_t in_instance, in_size, out_instance, out_size, config_instance,
        input_only_hb, listen_only_hb;
    char shm_name[64];
} VrioConf;

/* Returns 0 on success, -1 on I/O error or malformed/out-of-range number.
 * Missing keys keep NX-EIC202 defaults. Unknown keys: warning on stderr.
 * product_name longer than 32 chars is truncated with a warning.
 * shm_name longer than 63 chars is an error. */
int vrio_conf_load(const char *path, VrioConf *out);

#endif
