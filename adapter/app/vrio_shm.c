#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "vrio_shm.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

enum {
    OFF_MAGIC = 0, OFF_VERSION = 4, OFF_IN_SIZE = 6, OFF_OUT_SIZE = 8,
    OFF_OUT_SEQ = 12, OFF_OUT = 16, OFF_IN_SEQ = 80, OFF_IN = 84,
    OFF_STATUS_SEQ = 148, OFF_STATUS = 152, OFF_ADAPTER_HB = 172,
    OFF_SERVICE_HB = 176, OFF_INPUT_WRITES = 180, OFF_WRITER_DISCONNECTS = 184, STATUS_LEN = 20
};

/* Cross-language contract pins (docs/shm-layout.md). Status block is
 * serialized field by field at fixed offsets, never via a packed struct. */
_Static_assert(OFF_OUT + VRIO_AREA_MAX == OFF_IN_SEQ, "out area end");
_Static_assert(OFF_IN + VRIO_AREA_MAX == OFF_STATUS_SEQ, "in area end");
_Static_assert(OFF_STATUS + STATUS_LEN == OFF_ADAPTER_HB, "status block end");
_Static_assert(OFF_WRITER_DISCONNECTS + 4 <= VRIO_SHM_SIZE, "fits in 256");

#define READ_TRIES 16

typedef struct {
    uint8_t conn_state;
    uint16_t io_conn_count;
    uint32_t forward_open_count;
    uint32_t timeout_count;
    uint64_t last_rx_ms;
} StatusCache;

struct VrioShm {
    uint8_t *base;
    StatusCache st;
};

static uint32_t *u32p(VrioShm *s, int off) { return (uint32_t *)(void *)(s->base + off); }

static void seq_begin(VrioShm *s, int off) {
    uint32_t *p = u32p(s, off);
    uint32_t v = __atomic_load_n(p, __ATOMIC_RELAXED);
    __atomic_store_n(p, v + 1, __ATOMIC_RELAXED);
    __atomic_thread_fence(__ATOMIC_RELEASE);
}

static void seq_end(VrioShm *s, int off) {
    uint32_t *p = u32p(s, off);
    __atomic_thread_fence(__ATOMIC_RELEASE);
    uint32_t v = __atomic_load_n(p, __ATOMIC_RELAXED);
    __atomic_store_n(p, v + 1, __ATOMIC_RELAXED);
}

VrioShm *vrio_shm_open(const char *name, uint16_t in_size, uint16_t out_size) {
    if (!name || in_size > VRIO_AREA_MAX || out_size > VRIO_AREA_MAX) return NULL;
    int fd = shm_open(name, O_RDWR | O_CREAT, 0666);
    if (fd < 0) { perror("shm_open"); return NULL; }
    struct stat st;
    int fresh = 0;
    if (fstat(fd, &st) != 0) { perror("fstat"); close(fd); return NULL; }
    if (st.st_size != VRIO_SHM_SIZE) {
        fresh = 1;
        if (ftruncate(fd, 0) != 0 || ftruncate(fd, VRIO_SHM_SIZE) != 0) {
            perror("ftruncate"); close(fd); return NULL;
        }
    }
    void *m = mmap(NULL, VRIO_SHM_SIZE, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    if (m == MAP_FAILED) { perror("mmap"); return NULL; }
    VrioShm *s = calloc(1, sizeof *s);
    if (!s) { munmap(m, VRIO_SHM_SIZE); return NULL; }
    s->base = m;

    uint32_t magic;
    memcpy(&magic, s->base + OFF_MAGIC, 4);
    if (magic != VRIO_SHM_MAGIC) fresh = 1;  /* foreign content: drop `in` too */

    /* Invalidate first so a waiting service never sees a half-initialized file. */
    __atomic_store_n(u32p(s, OFF_MAGIC), 0, __ATOMIC_RELAXED);
    __atomic_thread_fence(__ATOMIC_RELEASE);
    if (fresh) memset(s->base, 0, VRIO_SHM_SIZE);
    memset(s->base + 4, 0, OFF_IN_SEQ - 4);               /* header + out */
    memset(s->base + OFF_STATUS_SEQ, 0, VRIO_SHM_SIZE - OFF_STATUS_SEQ);
    uint16_t v = VRIO_SHM_LAYOUT_VERSION;
    memcpy(s->base + OFF_VERSION, &v, 2);
    memcpy(s->base + OFF_IN_SIZE, &in_size, 2);
    memcpy(s->base + OFF_OUT_SIZE, &out_size, 2);
    __atomic_thread_fence(__ATOMIC_RELEASE);
    __atomic_store_n(u32p(s, OFF_MAGIC), VRIO_SHM_MAGIC, __ATOMIC_RELAXED);  /* last */
    return s;
}

void vrio_shm_close(VrioShm *s) {
    if (!s) return;
    munmap(s->base, VRIO_SHM_SIZE);
    free(s);
}

void vrio_shm_write_out(VrioShm *s, const uint8_t *data, size_t len) {
    if (len > VRIO_AREA_MAX) len = VRIO_AREA_MAX;
    seq_begin(s, OFF_OUT_SEQ);
    memcpy(s->base + OFF_OUT, data, len);
    seq_end(s, OFF_OUT_SEQ);
}

void vrio_shm_clear_out(VrioShm *s) {
    seq_begin(s, OFF_OUT_SEQ);
    memset(s->base + OFF_OUT, 0, VRIO_AREA_MAX);
    seq_end(s, OFF_OUT_SEQ);
}

int vrio_shm_read_in(VrioShm *s, uint8_t *dst, size_t len) {
    if (len > VRIO_AREA_MAX) len = VRIO_AREA_MAX;
    uint8_t tmp[VRIO_AREA_MAX];
    uint32_t *p = u32p(s, OFF_IN_SEQ);
    for (int i = 0; i < READ_TRIES; i++) {
        uint32_t s1 = __atomic_load_n(p, __ATOMIC_RELAXED);
        if (s1 & 1) continue;
        __atomic_thread_fence(__ATOMIC_ACQUIRE);
        memcpy(tmp, s->base + OFF_IN, len);
        __atomic_thread_fence(__ATOMIC_ACQUIRE);
        if (__atomic_load_n(p, __ATOMIC_RELAXED) == s1) {
            memcpy(dst, tmp, len);
            return 0;
        }
    }
    return -1;
}

static void status_publish(VrioShm *s) {
    uint8_t *b = s->base + OFF_STATUS;
    seq_begin(s, OFF_STATUS_SEQ);
    b[0] = s->st.conn_state;
    b[1] = 0;
    memcpy(b + 2, &s->st.io_conn_count, 2);
    memcpy(b + 4, &s->st.forward_open_count, 4);
    memcpy(b + 8, &s->st.timeout_count, 4);
    memcpy(b + 12, &s->st.last_rx_ms, 8);
    seq_end(s, OFF_STATUS_SEQ);
}

uint64_t vrio_shm_now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000u + (uint64_t)ts.tv_nsec / 1000000u;
}

void vrio_shm_set_status(VrioShm *s, uint8_t conn_state, uint16_t io_conn_count) {
    s->st.conn_state = conn_state;
    s->st.io_conn_count = io_conn_count;
    status_publish(s);
}

void vrio_shm_inc_forward_open(VrioShm *s) { s->st.forward_open_count++; status_publish(s); }
void vrio_shm_inc_timeout(VrioShm *s) { s->st.timeout_count++; status_publish(s); }
void vrio_shm_touch_rx(VrioShm *s) { s->st.last_rx_ms = vrio_shm_now_ms(); status_publish(s); }

void vrio_shm_heartbeat(VrioShm *s) {
    uint32_t *p = u32p(s, OFF_ADAPTER_HB);
    __atomic_store_n(p, __atomic_load_n(p, __ATOMIC_RELAXED) + 1, __ATOMIC_RELEASE);
}

uint32_t vrio_shm_input_writes(VrioShm *s) {
    return __atomic_load_n(u32p(s, OFF_INPUT_WRITES), __ATOMIC_ACQUIRE);
}

uint32_t vrio_shm_writer_disconnects(VrioShm *s) {
    return __atomic_load_n(u32p(s, OFF_WRITER_DISCONNECTS), __ATOMIC_ACQUIRE);
}
