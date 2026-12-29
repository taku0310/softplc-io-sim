#include <stddef.h>
#include <stdio.h>

#include "vrio_link.h"

static int g_fail = 0;
#define CHECK(c) do { if (!(c)) { fprintf(stderr, "%s:%d: CHECK failed: %s\n", __FILE__, __LINE__, #c); g_fail++; } } while (0)

static void timeout_parse(void) {
    uint32_t ms = 7;
    CHECK(vrio_link_parse_timeout(NULL, &ms) == 0 && ms == 0);
    CHECK(vrio_link_parse_timeout("", &ms) == 0 && ms == 0);
    CHECK(vrio_link_parse_timeout("0", &ms) == 0 && ms == 0);
    CHECK(vrio_link_parse_timeout("1000", &ms) == 0 && ms == 1000);
    CHECK(vrio_link_parse_timeout("3600000", &ms) == 0 && ms == 3600000);
    CHECK(vrio_link_parse_timeout("3600001", &ms) == -1);
    CHECK(vrio_link_parse_timeout("-1", &ms) == -1);
    CHECK(vrio_link_parse_timeout("1s", &ms) == -1);
    CHECK(vrio_link_parse_timeout(" 5", &ms) == -1);
    CHECK(vrio_link_parse_timeout("99999999999999999999", &ms) == -1);
}

static void disabled_always_true(void) {
    VrioLink l;
    vrio_link_init(&l, 0, 5, 0);
    CHECK(vrio_link_update(&l, 5, 0, 0));
    CHECK(vrio_link_update(&l, 5, 0, 100000));
    CHECK(vrio_link_update(&l, 5, 1, 100001));
}

static void refuses_until_first_write(void) {
    VrioLink l;
    vrio_link_init(&l, 1000, 5, 0);
    CHECK(!vrio_link_update(&l, 5, 0, 0));
    CHECK(!vrio_link_update(&l, 5, 0, 5000));
    CHECK(!vrio_link_update(&l, 6, 0, 5010));
}

/* The first values a starting simulator writes may not be real yet. */
static void waits_until_writes_have_lasted(void) {
    VrioLink l;
    vrio_link_init(&l, 1000, 5, 0);
    CHECK(!vrio_link_update(&l, 6, 0, 2000));
    CHECK(!vrio_link_update(&l, 7, 0, 2499));
    CHECK(vrio_link_update(&l, 8, 0, 2500));
    CHECK(vrio_link_update(&l, 9, 0, 2510));
}

/* One write followed by silence is not a running simulator. */
static void single_write_is_not_enough(void) {
    VrioLink l;
    vrio_link_init(&l, 10000, 5, 0);
    CHECK(!vrio_link_update(&l, 6, 0, 2000));
    CHECK(!vrio_link_update(&l, 6, 0, 2500));
    CHECK(!vrio_link_update(&l, 6, 0, 9000));
    CHECK(vrio_link_update(&l, 7, 0, 9100));
}

/* The writer hung up: no waiting for timeout_ms, and what it wrote no longer counts. */
static void drops_when_writer_disconnects(void) {
    VrioLink l;
    vrio_link_init(&l, 1000, 5, 9);
    vrio_link_update(&l, 6, 9, 2000);
    CHECK(vrio_link_update(&l, 7, 9, 2500));
    CHECK(!vrio_link_update(&l, 8, 10, 2510));
    CHECK(!vrio_link_update(&l, 9, 10, 2520));  /* another writer */
    CHECK(!vrio_link_update(&l, 10, 10, 3019));
    CHECK(vrio_link_update(&l, 11, 10, 3020));
}

static void waits_again_after_a_stop(void) {
    VrioLink l;
    vrio_link_init(&l, 1000, 5, 0);
    vrio_link_update(&l, 6, 0, 2000);
    CHECK(vrio_link_update(&l, 7, 0, 2500));
    CHECK(!vrio_link_update(&l, 7, 0, 3500));
    CHECK(!vrio_link_update(&l, 8, 0, 9000));
    CHECK(!vrio_link_update(&l, 9, 0, 9499));
    CHECK(vrio_link_update(&l, 10, 0, 9500));
}

static void expires(void) {
    VrioLink l;
    vrio_link_init(&l, 1000, 5, 0);
    CHECK(!vrio_link_update(&l, 6, 0, 2000));
    CHECK(vrio_link_update(&l, 7, 0, 2500));
    CHECK(vrio_link_update(&l, 7, 0, 3499));
    CHECK(!vrio_link_update(&l, 7, 0, 3500));
    CHECK(!vrio_link_update(&l, 7, 0, 3501));
}

static void count_wraps(void) {
    VrioLink l;
    vrio_link_init(&l, 1000, 0xFFFFFFFFu, 0);
    vrio_link_update(&l, 0, 0, 10);
    CHECK(vrio_link_update(&l, 1, 0, 510));
}

int main(void) {
    timeout_parse();
    disabled_always_true();
    refuses_until_first_write();
    waits_until_writes_have_lasted();
    single_write_is_not_enough();
    drops_when_writer_disconnects();
    waits_again_after_a_stop();
    expires();
    count_wraps();
    if (g_fail) fprintf(stderr, "%d failures\n", g_fail);
    return g_fail != 0;
}
