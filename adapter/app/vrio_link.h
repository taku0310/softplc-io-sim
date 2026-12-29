#ifndef VRIO_LINK_H
#define VRIO_LINK_H
#include <stdbool.h>
#include <stdint.h>

/* Whether something is still writing the PLC inputs over Modbus.
 *
 * With a timeout set, the emulated Remote IO behaves as if it had no power
 * while nobody writes: no connection until writes have lasted
 * VRIO_LINK_SETTLE_MS, and none once they have stopped for timeout_ms or the
 * writer has disconnected (the service decides which clients count).
 *
 * The wait keeps the first values of a starting simulator from the PLC: they
 * can be all 0 before its sensors report, which looks like an opened door. */
#define VRIO_LINK_SETTLE_MS 500u
typedef struct {
    uint32_t timeout_ms;     /* 0 = off: always connectable */
    uint32_t count;          /* input_writes as last seen */
    uint32_t disconnects;    /* writer_disconnects as last seen */
    uint64_t first_write_ms; /* of the writes that have not stopped since */
    uint64_t last_write_ms;
    bool written;            /* a write within timeout_ms */
} VrioLink;

/* NULL and "" mean 0. -1 when text is not a whole number from 0 to 3600000. */
int vrio_link_parse_timeout(const char *text, uint32_t *timeout_ms);
void vrio_link_init(VrioLink *, uint32_t timeout_ms, uint32_t count, uint32_t disconnects);
/* Call regularly with the current counts. True = the PLC may be connected. */
bool vrio_link_update(VrioLink *, uint32_t count, uint32_t disconnects, uint64_t now_ms);

#endif
