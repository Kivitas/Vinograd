#define _POSIX_C_SOURCE 200809L
/*
 * test_linux_backend.c - exercises the Linux sysfs backend against a fake
 * sysfs tree (VINOGRAD_SYSFS_ROOT). No real pins are touched.
 */
#include "actuator_backend.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static int failures = 0;
static char root[256];

static void check(int cond, const char *what) {
    if (!cond) { fprintf(stderr, "LINUX BACKEND FAIL: %s\n", what); failures++; }
}

static void put(const char *rel, const char *content) {
    char path[512];
    snprintf(path, sizeof path, "%s/%s", root, rel);
    FILE *f = fopen(path, "w");
    if (f) { fputs(content, f); fclose(f); }
}

static int get(const char *rel) {
    char path[512], buf[64] = {0};
    snprintf(path, sizeof path, "%s/%s", root, rel);
    FILE *f = fopen(path, "r");
    if (!f) return -999999;
    if (!fgets(buf, sizeof buf, f)) buf[0] = 0;
    fclose(f);
    return atoi(buf);
}

static int is_out(const char *rel) {
    char path[512], buf[16] = {0};
    snprintf(path, sizeof path, "%s/%s", root, rel);
    FILE *f = fopen(path, "r");
    if (!f) return 0;
    if (!fgets(buf, sizeof buf, f)) buf[0] = 0;
    fclose(f);
    return strncmp(buf, "out", 3) == 0;
}

static void mk(const char *rel) {
    char path[512];
    snprintf(path, sizeof path, "%s/%s", root, rel);
    mkdir(path, 0755);
}

int main(void) {
    snprintf(root, sizeof root, "/tmp/vg_fake_sysfs_%d", (int)getpid());
    mkdir(root, 0755);
    mk("class"); mk("class/pwm"); mk("class/pwm/pwmchip0"); mk("class/gpio");
    for (int ch = 0; ch < 5; ch++) {
        char d[96], f[128];
        snprintf(d, sizeof d, "class/pwm/pwmchip0/pwm%d", ch); mk(d);
        const char *files[] = {"period", "duty_cycle", "enable"};
        for (int i = 0; i < 3; i++) { snprintf(f, sizeof f, "%s/%s", d, files[i]); put(f, "0"); }
    }
    mk("class/gpio/gpio17"); put("class/gpio/gpio17/direction", "in"); put("class/gpio/gpio17/value", "0");
    mk("class/gpio/gpio27"); put("class/gpio/gpio27/direction", "in"); put("class/gpio/gpio27/value", "0");
    put("class/pwm/pwmchip0/export", ""); put("class/gpio/export", "");
    setenv("VINOGRAD_SYSFS_ROOT", root, 1);

    hal_backend_config_t cfg;
    hal_backend_config_defaults(&cfg);
    cfg.kind = HAL_BACKEND_LINUX;
    cfg.pwm_chip = 0;
    cfg.throttle_pin = 0; cfg.pitch_pin = 1; cfg.yaw_pin = 2; cfg.fin_pin = 3; cfg.parachute_pin = 4;
    cfg.igniter_pin = 17; cfg.arm_pin = 27;

    char err[256] = {0};
    hal_backend_t *b = hal_backend_open(&cfg, err, sizeof err);
    check(b != NULL, "opens against fake sysfs");
    if (!b) { fprintf(stderr, "%s\n", err); return 1; }
    check(get("class/pwm/pwmchip0/pwm0/period") == 20000000, "20 ms period set");
    check(is_out("class/gpio/gpio17/direction"), "igniter direction written");
    check(get("class/gpio/gpio17/value") == 0, "igniter low after open");
    check(get("class/pwm/pwmchip0/pwm0/duty_cycle") == 1000000, "throttle at 1000 us after open (safe)");

    hal_actuator_cmd_t c;
    memset(&c, 0, sizeof c);
    c.armed = 1; c.throttle_pct = 50.0; c.tvc_pitch_deg = 15.0; c.tvc_yaw_deg = -15.0;
    hal_backend_write(b, 1, &c);
    check(get("class/pwm/pwmchip0/pwm0/duty_cycle") == 1500000, "throttle 50% = 1500 us");
    check(get("class/pwm/pwmchip0/pwm1/duty_cycle") == 2000000, "pitch +max = 2000 us");
    check(get("class/pwm/pwmchip0/pwm2/duty_cycle") == 1000000, "yaw -max = 1000 us");
    check(get("class/pwm/pwmchip0/pwm0/enable") == 1, "pwm enabled");
    check(get("class/gpio/gpio17/value") == 1, "igniter high when armed and throttling");

    c.abort = 1;
    hal_backend_write(b, 2, &c);
    check(get("class/gpio/gpio17/value") == 0, "abort drops igniter");

    c.abort = 0;
    hal_backend_write(b, 3, &c);
    check(get("class/gpio/gpio17/value") == 1, "igniter re-arms without abort");
    hal_backend_close(b);
    check(get("class/gpio/gpio17/value") == 0, "close forces igniter low");
    check(get("class/gpio/gpio27/value") == 0, "close forces arm low");
    check(get("class/pwm/pwmchip0/pwm0/duty_cycle") == 1000000, "close forces throttle off");

    char cmd[300];
    snprintf(cmd, sizeof cmd, "rm -rf %s", root);
    if (system(cmd) != 0) fprintf(stderr, "cleanup failed\n");
    if (failures) return 1;
    puts("linux backend (fake sysfs) OK");
    return 0;
}
