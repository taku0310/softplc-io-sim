#include "vrio_conf.h"

#include <ctype.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void defaults(VrioConf *c) {
    memset(c, 0, sizeof *c);
    c->vendor_id = 47;
    c->device_type = 12;
    c->product_code = 1660;
    c->rev_major = 1;
    c->rev_minor = 3;
    c->serial = 305419896u;
    strcpy(c->product_name, "NX-EIC202");
    c->in_instance = 100;
    c->in_size = 10;
    c->out_instance = 148;
    c->out_size = 8;
    c->config_instance = 199;
    c->input_only_hb = 197;
    c->listen_only_hb = 198;
    strcpy(c->shm_name, "/vrio-eic202-line1");
}

static char *trim(char *s) {
    while (isspace((unsigned char)*s)) s++;
    char *e = s + strlen(s);
    while (e > s && isspace((unsigned char)e[-1])) *--e = '\0';
    return s;
}

static int parse_num(const char *v, unsigned long long max, unsigned long long *out) {
    if (!*v || !isdigit((unsigned char)*v)) return -1;
    char *end;
    errno = 0;
    unsigned long long n = strtoull(v, &end, 10);
    if (errno || *end || n > max) return -1;
    *out = n;
    return 0;
}

int vrio_conf_load(const char *path, VrioConf *out) {
    defaults(out);
    FILE *f = fopen(path, "r");
    if (!f) { perror(path); return -1; }
    char line[512];
    int rc = 0, lineno = 0;
    while (fgets(line, sizeof line, f)) {
        lineno++;
        char *l = trim(line);
        if (!*l || *l == '#') continue;
        char *eq = strchr(l, '=');
        if (!eq) { fprintf(stderr, "%s:%d: missing '='\n", path, lineno); rc = -1; break; }
        *eq = '\0';
        char *k = trim(l), *v = trim(eq + 1);
        unsigned long long n = 0;
#define NUM(key, field, max) \
    if (!strcmp(k, key)) { \
        if (parse_num(v, max, &n)) { fprintf(stderr, "%s:%d: bad number for %s\n", path, lineno, key); rc = -1; break; } \
        out->field = (__typeof__(out->field))n; continue; }
        NUM("vendor_id", vendor_id, 0xFFFF)
        NUM("device_type", device_type, 0xFFFF)
        NUM("product_code", product_code, 0xFFFF)
        NUM("rev_major", rev_major, 0xFF)
        NUM("rev_minor", rev_minor, 0xFF)
        NUM("serial", serial, 0xFFFFFFFFull)
        NUM("in_instance", in_instance, 0xFFFF)
        NUM("in_size", in_size, 0xFFFF)
        NUM("out_instance", out_instance, 0xFFFF)
        NUM("out_size", out_size, 0xFFFF)
        NUM("config_instance", config_instance, 0xFFFF)
        NUM("input_only_hb", input_only_hb, 0xFFFF)
        NUM("listen_only_hb", listen_only_hb, 0xFFFF)
#undef NUM
        if (!strcmp(k, "product_name")) {
            if (strlen(v) > sizeof out->product_name - 1) {
                fprintf(stderr, "%s:%d: product_name truncated to 32 chars\n", path, lineno);
            }
            snprintf(out->product_name, sizeof out->product_name, "%s", v);
        } else if (!strcmp(k, "shm_name")) {
            if (strlen(v) > sizeof out->shm_name - 1) {
                fprintf(stderr, "%s:%d: shm_name too long\n", path, lineno); rc = -1; break;
            }
            snprintf(out->shm_name, sizeof out->shm_name, "%s", v);
        } else {
            fprintf(stderr, "%s:%d: warning: unknown key '%s'\n", path, lineno, k);
        }
    }
    fclose(f);
    return rc;
}
