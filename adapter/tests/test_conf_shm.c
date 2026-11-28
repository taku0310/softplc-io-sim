#define _GNU_SOURCE
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#include "vrio_conf.h"
#include "vrio_shm.h"

static int g_fail = 0;
#define CHECK(c) do { if (!(c)) { fprintf(stderr, "%s:%d: CHECK failed: %s\n", __FILE__, __LINE__, #c); g_fail++; } } while (0)
#define CHECK_EQ(a, b) do { unsigned long long _a = (a), _b = (b); if (_a != _b) { fprintf(stderr, "%s:%d: %s == %llu, expected %llu\n", __FILE__, __LINE__, #a, _a, _b); g_fail++; } } while (0)

static char g_name[64];
static void unique_name(const char *tag) { snprintf(g_name, sizeof g_name, "/vrio-ut-%s-%d", tag, (int)getpid()); }

static const char *write_tmp(const char *content) {
    static char path[128];
    snprintf(path, sizeof path, "/tmp/vrio-ut-%d.conf", (int)getpid());
    FILE *f = fopen(path, "w");
    fputs(content, f);
    fclose(f);
    return path;
}

/* raw access to the shm file by name */
static uint8_t *raw_map(const char *name, int *fd) {
    *fd = shm_open(name, O_RDWR, 0666);
    if (*fd < 0) return NULL;
    void *p = mmap(NULL, 256, PROT_READ | PROT_WRITE, MAP_SHARED, *fd, 0);
    return p == MAP_FAILED ? NULL : p;
}
static uint32_t rd32(const uint8_t *b, int o) { uint32_t v; memcpy(&v, b + o, 4); return v; }
static uint16_t rd16(const uint8_t *b, int o) { uint16_t v; memcpy(&v, b + o, 2); return v; }
static uint64_t rd64(const uint8_t *b, int o) { uint64_t v; memcpy(&v, b + o, 8); return v; }

static void conf_defaults(void) {
    VrioConf c;
    CHECK_EQ(vrio_conf_load(write_tmp(""), &c), 0);
    CHECK_EQ(c.vendor_id, 47);
    CHECK_EQ(c.device_type, 12);
    CHECK_EQ(c.product_code, 1660);
    CHECK_EQ(c.rev_major, 1);
    CHECK_EQ(c.rev_minor, 3);
    CHECK(strcmp(c.product_name, "NX-EIC202") == 0);
    CHECK_EQ(c.in_instance, 100);
    CHECK_EQ(c.in_size, 10);
    CHECK_EQ(c.out_instance, 148);
    CHECK_EQ(c.out_size, 8);
    CHECK_EQ(c.config_instance, 199);
    CHECK_EQ(c.input_only_hb, 197);
    CHECK_EQ(c.listen_only_hb, 198);
    unlink(write_tmp(""));
}

static void conf_parses_generated(void) {
    VrioConf c;
    CHECK_EQ(vrio_conf_load(GENERATED_CONF, &c), 0);
    CHECK_EQ(c.vendor_id, 47);
    CHECK_EQ(c.serial, 305419896u);
    CHECK(strcmp(c.product_name, "NX-EIC202") == 0);
    CHECK(strcmp(c.shm_name, "/vrio-eic202-line1") == 0);
}

static void conf_misc(void) {
    VrioConf c;
    CHECK_EQ(vrio_conf_load(write_tmp("# c\n\n  vendor_id = 5 \nfoo=1\nproduct_name = My Dev x \n"), &c), 0);
    CHECK_EQ(c.vendor_id, 5);
    CHECK(strcmp(c.product_name, "My Dev x") == 0);
    CHECK_EQ(vrio_conf_load("/nonexistent/vrio.conf", &c), -1);
    unlink(write_tmp(""));
}

static void conf_rejects_bad_number(void) {
    VrioConf c;
    CHECK_EQ(vrio_conf_load(write_tmp("vendor_id=abc\n"), &c), -1);
    CHECK_EQ(vrio_conf_load(write_tmp("vendor_id=12x\n"), &c), -1);
    CHECK_EQ(vrio_conf_load(write_tmp("vendor_id=70000\n"), &c), -1);
    CHECK_EQ(vrio_conf_load(write_tmp("rev_major=300\n"), &c), -1);
    CHECK_EQ(vrio_conf_load(write_tmp("vendor_id=\n"), &c), -1);
    unlink(write_tmp(""));
}

static void shm_layout_offsets(void) {
    unique_name("lay");
    VrioShm *s = vrio_shm_open(g_name, 10, 8);
    CHECK(s != NULL);
    if (!s) return;
    const uint8_t out[8] = {1, 2, 3, 4, 5, 6, 7, 8};
    vrio_shm_write_out(s, out, 8);
    int fd;
    uint8_t *r = raw_map(g_name, &fd);
    CHECK(r != NULL);
    if (r) {
        CHECK_EQ(rd32(r, 0), 0x4F495256u);
        CHECK_EQ(rd16(r, 4), 1);
        CHECK_EQ(rd16(r, 6), 10);
        CHECK_EQ(rd16(r, 8), 8);
        CHECK(memcmp(r + 16, out, 8) == 0);
        CHECK_EQ(rd32(r, 12), 2);
        CHECK_EQ(rd32(r, 12) & 1, 0);
        munmap(r, 256); close(fd);
    }
    vrio_shm_close(s);
    shm_unlink(g_name);
}

static void shm_read_in(void) {
    unique_name("in");
    VrioShm *s = vrio_shm_open(g_name, 10, 8);
    int fd;
    uint8_t *r = raw_map(g_name, &fd);
    CHECK(s && r);
    if (!s || !r) return;
    for (int i = 0; i < 10; i++) r[84 + i] = (uint8_t)(0xA0 + i);
    uint8_t dst[10];
    CHECK_EQ(vrio_shm_read_in(s, dst, 10), 0);
    CHECK_EQ(dst[0], 0xA0);
    CHECK_EQ(dst[9], 0xA9);
    /* odd in_seq (writer stuck mid-write): fail after 16 tries, dst untouched */
    uint32_t odd = 7; memcpy(r + 80, &odd, 4);
    memset(dst, 0x55, 10);
    CHECK_EQ(vrio_shm_read_in(s, dst, 10) , (unsigned long long)-1);
    CHECK_EQ(dst[0], 0x55);
    munmap(r, 256); close(fd);
    vrio_shm_close(s);
    shm_unlink(g_name);
}

static void shm_preserves_in_on_reopen(void) {
    unique_name("keep");
    VrioShm *s = vrio_shm_open(g_name, 10, 8);
    int fd;
    uint8_t *r = raw_map(g_name, &fd);
    CHECK(s && r);
    if (!s || !r) return;
    for (int i = 0; i < 10; i++) r[84 + i] = (uint8_t)(0x10 + i);
    const uint8_t out[8] = {9, 9, 9, 9, 9, 9, 9, 9};
    vrio_shm_write_out(s, out, 8);
    vrio_shm_inc_forward_open(s);
    vrio_shm_close(s);
    s = vrio_shm_open(g_name, 10, 8);
    CHECK(s != NULL);
    CHECK_EQ(r[84], 0x10);
    CHECK_EQ(r[93], 0x19);
    CHECK_EQ(r[16], 0);          /* out zeroed */
    CHECK_EQ(rd32(r, 156), 0);   /* status zeroed */
    CHECK_EQ(rd32(r, 0), 0x4F495256u);
    munmap(r, 256); close(fd);
    vrio_shm_close(s);
    shm_unlink(g_name);
}

static void shm_reinit_on_wrong_size(void) {
    unique_name("bad");
    int fd = shm_open(g_name, O_RDWR | O_CREAT, 0666);
    CHECK(fd >= 0);
    CHECK(ftruncate(fd, 100) == 0);
    uint8_t junk[100]; memset(junk, 0xEE, sizeof junk);
    CHECK(write(fd, junk, sizeof junk) == (ssize_t)sizeof junk);
    close(fd);
    VrioShm *s = vrio_shm_open(g_name, 10, 8);
    CHECK(s != NULL);
    uint8_t *r = raw_map(g_name, &fd);
    CHECK(r != NULL);
    if (r && s) {
        CHECK_EQ(rd32(r, 0), 0x4F495256u);
        CHECK_EQ(r[84], 0);  /* in zeroed on reinit */
        munmap(r, 256); close(fd);
    }
    vrio_shm_close(s);
    shm_unlink(g_name);
}

static void shm_clear_out(void) {
    unique_name("clr");
    VrioShm *s = vrio_shm_open(g_name, 10, 8);
    CHECK(s != NULL);
    if (!s) return;
    const uint8_t out[8] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
    vrio_shm_write_out(s, out, 8);
    vrio_shm_clear_out(s);
    int fd;
    uint8_t *r = raw_map(g_name, &fd);
    CHECK(r != NULL);
    if (r) {
        for (int i = 0; i < 64; i++) CHECK_EQ(r[16 + i], 0);
        CHECK_EQ(rd32(r, 12), 4);
        munmap(r, 256); close(fd);
    }
    vrio_shm_close(s);
    shm_unlink(g_name);
}

static void shm_status_offsets(void) {
    unique_name("st");
    VrioShm *s = vrio_shm_open(g_name, 10, 8);
    CHECK(s != NULL);
    if (!s) return;
    vrio_shm_set_status(s, 1, 3);
    vrio_shm_inc_forward_open(s);
    vrio_shm_inc_forward_open(s);
    vrio_shm_inc_timeout(s);
    vrio_shm_touch_rx(s);
    vrio_shm_heartbeat(s);
    vrio_shm_heartbeat(s);
    int fd;
    uint8_t *r = raw_map(g_name, &fd);
    CHECK(r != NULL);
    if (r) {
        CHECK_EQ(rd32(r, 148), 10);  /* 5 seqlock writes */
        CHECK_EQ(r[152], 1);
        CHECK_EQ(r[153], 0);
        CHECK_EQ(rd16(r, 154), 3);
        CHECK_EQ(rd32(r, 156), 2);
        CHECK_EQ(rd32(r, 160), 1);
        CHECK(rd64(r, 164) > 0);
        CHECK_EQ(rd32(r, 172), 2);
        CHECK_EQ(rd32(r, 176), 0);
        munmap(r, 256); close(fd);
    }
    vrio_shm_close(s);
    shm_unlink(g_name);
}

int main(void) {
    conf_defaults();
    conf_parses_generated();
    conf_misc();
    conf_rejects_bad_number();
    shm_layout_offsets();
    shm_read_in();
    shm_preserves_in_on_reopen();
    shm_reinit_on_wrong_size();
    shm_clear_out();
    shm_status_offsets();
    if (g_fail) { fprintf(stderr, "%d check(s) failed\n", g_fail); return 1; }
    puts("all vrio unit tests passed");
    return 0;
}
