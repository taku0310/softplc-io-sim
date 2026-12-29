#include "vrio_link.h"

#include <stddef.h>

#define TIMEOUT_MAX_MS 3600000u

int vrio_link_parse_timeout(const char *text, uint32_t *timeout_ms) {
    uint32_t ms = 0;
    for (const char *p = text; p != NULL && *p != '\0'; p++) {
        if (*p < '0' || *p > '9') return -1;
        ms = ms * 10 + (uint32_t)(*p - '0');
        if (ms > TIMEOUT_MAX_MS) return -1;
    }
    *timeout_ms = ms;
    return 0;
}

void vrio_link_init(VrioLink *l, uint32_t timeout_ms, uint32_t count, uint32_t disconnects) {
    l->timeout_ms = timeout_ms;
    l->count = count;
    l->disconnects = disconnects;
    l->first_write_ms = 0;
    l->last_write_ms = 0;
    l->written = false;
}

bool vrio_link_update(VrioLink *l, uint32_t count, uint32_t disconnects, uint64_t now_ms) {
    if (l->timeout_ms == 0) return true;
    if (disconnects != l->disconnects) {
        l->disconnects = disconnects;
        l->count = count; /* start over with the next write */
        l->written = false;
    } else if (count != l->count) {
        l->count = count;
        if (!l->written) l->first_write_ms = now_ms;
        l->last_write_ms = now_ms;
        l->written = true;
    } else if (now_ms - l->last_write_ms >= l->timeout_ms) {
        l->written = false;
    }
    return l->written && l->last_write_ms - l->first_write_ms >= VRIO_LINK_SETTLE_MS;
}
