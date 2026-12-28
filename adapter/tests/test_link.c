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
    vrio_link_init(&l, 0, 5);
    CHECK(vrio_link_update(&l, 5, 0));
    CHECK(vrio_link_update(&l, 5, 100000));
}

static void refuses_until_first_write(void) {
    VrioLink l;
    vrio_link_init(&l, 1000, 5);
    CHECK(!vrio_link_update(&l, 5, 0));
    CHECK(!vrio_link_update(&l, 5, 5000));
    CHECK(vrio_link_update(&l, 6, 5010));
}

static void expires(void) {
    VrioLink l;
    vrio_link_init(&l, 1000, 5);
    CHECK(vrio_link_update(&l, 6, 2000));
    CHECK(vrio_link_update(&l, 6, 2999));
    CHECK(!vrio_link_update(&l, 6, 3000));
    CHECK(!vrio_link_update(&l, 6, 3001));
    CHECK(vrio_link_update(&l, 7, 9000));
}

static void count_wraps(void) {
    VrioLink l;
    vrio_link_init(&l, 1000, 0xFFFFFFFFu);
    CHECK(vrio_link_update(&l, 0, 10));
}

int main(void) {
    timeout_parse();
    disabled_always_true();
    refuses_until_first_write();
    expires();
    count_wraps();
    if (g_fail) fprintf(stderr, "%d failures\n", g_fail);
    return g_fail != 0;
}
