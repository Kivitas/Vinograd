/*
 * actuator_backend.c - NULL / serial / Linux-sysfs actuator outputs.
 *
 * Serial protocol "VG1" (see actuator_backend.h). The receiving node
 * (firmware/esp32 or firmware/arduino) checks CRC and sequence, centres
 * servos and cuts the igniter on any gap, CRC error, or explicit safe
 * frame. The host never trusts the node to be alive.
 *
 * Linux backend uses the stable sysfs ABI only:
 *   /sys/class/pwm/pwmchip<N>/pwm<M>/{export,period,duty_cycle,enable}
 *   /sys/class/gpio/{export,gpio<N>/direction,gpio<N>/value}
 * No libgpiod dependency, works on any board that exposes sysfs PWM.
 *
 * Every function here is written so that a NULL handle is safe: callers
 * in the engine do not need to branch on backend presence per step.
 */
#define _POSIX_C_SOURCE 200809L

#include "actuator_backend.h"

#include "hal.h" /* hal_crc32 */

#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <termios.h>
#include <unistd.h>

struct hal_backend {
    hal_backend_config_t cfg;
    int fd;                /* serial fd, -1 when not serial */
    uint64_t frames;       /* applied commands sent */
    int igniter_on;        /* last driven state, for safe transitions */
    char rx_buf[512];
    size_t rx_len;
    hal_node_reading_t last_node;
};

/* Compile-time backend registry. The default build has exactly one entry.
 * The hardware build adds serial and Linux sysfs. */
static const hal_backend_entry_t k_backend_table[] = {
    {HAL_BACKEND_NULL, "null"},
#if VINOGRAD_HARDWARE
    {HAL_BACKEND_SERIAL, "serial"},
    {HAL_BACKEND_LINUX, "linux"},
#endif
};

size_t hal_backend_count(void) {
    return sizeof(k_backend_table) / sizeof(k_backend_table[0]);
}

const hal_backend_entry_t *hal_backend_table(void) {
    return k_backend_table;
}

void hal_backend_config_defaults(hal_backend_config_t *cfg) {
    memset(cfg, 0, sizeof(*cfg));
    cfg->kind = HAL_BACKEND_NULL;
    cfg->serial_device[0] = '\0';
    cfg->baud = 115200;
    cfg->pwm_chip = 0;
    cfg->throttle_pin = -1;
    cfg->pitch_pin = -1;
    cfg->yaw_pin = -1;
    cfg->fin_pin = -1;
    cfg->parachute_pin = -1;
    cfg->igniter_pin = -1;
    cfg->arm_pin = -1;
}

#if VINOGRAD_HARDWARE
static int clamp_int(int v, int lo, int hi) {
    if (v < lo) return lo;
    if (v > hi) return hi;
    return v;
}
#endif

int hal_backend_throttle_us(double throttle_pct) {
    if (!isfinite(throttle_pct)) throttle_pct = 0.0;
    const double p = throttle_pct < 0.0 ? 0.0 : (throttle_pct > 100.0 ? 100.0 : throttle_pct);
    return 1000 + (int)lround(p * 10.0);
}

int hal_backend_servo_us(double deg, double max_deg) {
    if (!isfinite(deg) || !(max_deg > 0.0)) deg = 0.0;
    double c = deg < -max_deg ? -max_deg : (deg > max_deg ? max_deg : deg);
    return 1500 + (int)lround((c / max_deg) * 500.0);
}

int hal_backend_encode_frame(uint64_t seq, const hal_actuator_cmd_t *c,
                             char *buf, size_t cap) {
    if (!c || !buf || cap < 16) return -1;
    const int thr_x10 = (int)lround(c->throttle_pct * 10.0);
    const int pitch_x100 = (int)lround(c->tvc_pitch_deg * 100.0);
    const int yaw_x100 = (int)lround(c->tvc_yaw_deg * 100.0);
    const int fin_x100 = (int)lround(c->fin_roll_deg * 100.0);
    const int chute_x10 = (int)lround(c->parachute_pct * 10.0);
    const int n = snprintf(buf, cap,
                           "VG1,%llu,%u,%u,%d,%d,%d,%d,%d",
                           (unsigned long long)seq,
                           c->armed ? 1u : 0u, c->abort ? 1u : 0u,
                           thr_x10, pitch_x100, yaw_x100, fin_x100, chute_x10);
    if (n < 0 || (size_t)n + 12 >= cap) return -1;
    const uint32_t crc = hal_crc32(buf, (size_t)n);
    const int m = snprintf(buf + n, cap - (size_t)n, ",%08x\r\n", crc);
    if (m < 0) return -1;
    return n + m;
}

int hal_backend_parse_vg1(const char *frame) {
    if (!frame) return 0;
    const char *comma = strrchr(frame, ',');
    if (!comma || comma == frame) return 0;
    if (strncmp(frame, "VG1,", 4) != 0) return 0;
    char *end = NULL;
    unsigned long got = strtoul(comma + 1, &end, 16);
    if (end == comma + 1) return 0;
    const size_t prefix_len = (size_t)(comma - frame);
    const uint32_t recomputed = hal_crc32(frame, prefix_len);
    return recomputed == (uint32_t)got ? 1 : 0;
}

/* ---------------- NULL ---------------- */

static void null_write(hal_backend_t *b) { b->frames++; }

#if VINOGRAD_HARDWARE

/* ---------------- SERIAL ---------------- */

static speed_t baud_to_termios(int baud) {
    switch (baud) {
        case 9600: return B9600;
        case 19200: return B19200;
        case 38400: return B38400;
        case 57600: return B57600;
        case 115200: return B115200;
        case 230400: return B230400;
        case 460800: return B460800;
        case 921600: return B921600;
        default: return 0;
    }
}

static int serial_open(hal_backend_t *b, char *err, size_t err_len) {
    const speed_t speed = baud_to_termios(b->cfg.baud);
    if (speed == 0) {
        snprintf(err, err_len, "unsupported baud %d", b->cfg.baud);
        return -1;
    }
    if (b->cfg.serial_device[0] == '\0') {
        snprintf(err, err_len, "serial backend needs a device (config/hardware.json: device)");
        return -1;
    }
    int fd = open(b->cfg.serial_device, O_RDWR | O_NOCTTY | O_NONBLOCK);
    if (fd < 0) {
        snprintf(err, err_len, "cannot open %s (missing device or permission)",
                 b->cfg.serial_device);
        return -1;
    }
    struct termios tio;
    memset(&tio, 0, sizeof(tio));
    /* Read current settings FIRST, then apply speed/flags. Setting the
     * speed before tcgetattr would be overwritten by the read. */
    if (tcgetattr(fd, &tio) != 0 ||
        cfsetospeed(&tio, speed) != 0 || cfsetispeed(&tio, speed) != 0) {
        snprintf(err, err_len, "cannot configure termios on %s", b->cfg.serial_device);
        close(fd);
        return -1;
    }
    tio.c_cflag = (tio.c_cflag & ~CSIZE) | CS8;   /* 8 data bits */
    tio.c_cflag &= ~(PARENB | CSTOPB);            /* no parity, 1 stop */
    tio.c_cflag |= (CLOCAL | CREAD);              /* ignore modem lines */
    tio.c_iflag = 0;                              /* raw */
    tio.c_oflag = 0;                              /* raw */
    tio.c_lflag = 0;                              /* raw */
    tio.c_cc[VMIN] = 0;
    tio.c_cc[VTIME] = 0;
    if (tcsetattr(fd, TCSANOW, &tio) != 0) {
        snprintf(err, err_len, "cannot apply termios settings");
        close(fd);
        return -1;
    }
    b->fd = fd;
    return 0;
}

static void serial_send(hal_backend_t *b, uint64_t seq, const hal_actuator_cmd_t *c) {
    char line[96];
    const int n = hal_backend_encode_frame(seq, c, line, sizeof(line));
    if (n <= 0 || b->fd < 0) return;
    size_t sent = 0;
    while (sent < (size_t)n) {
        ssize_t w = write(b->fd, line + sent, (size_t)n - sent);
        if (w <= 0) break; /* node absent/slow: next tick retries, safe state rules */
        sent += (size_t)w;
    }
    b->frames++;
}

/* ---------------- LINUX sysfs PWM/GPIO ---------------- */

/* VINOGRAD_SYSFS_ROOT redirects "/sys/..." to a directory tree. It exists so
 * the backend can be tested against a fake sysfs; unset, the real /sys is used. */
static int sysfs_write(const char *path, const char *value) {
    char mapped[512];
    const char *root = getenv("VINOGRAD_SYSFS_ROOT");
    if (root && root[0] && strncmp(path, "/sys/", 5) == 0) {
        snprintf(mapped, sizeof(mapped), "%s/%s", root, path + 5);
        path = mapped;
    }
    int fd = open(path, O_WRONLY);
    if (fd < 0) return -1;
    const size_t len = strlen(value);
    ssize_t w = write(fd, value, len);
    close(fd);
    return w == (ssize_t)len ? 0 : -1;
}

static int pwm_export(int chip, int channel, char *err, size_t err_len) {
    char path[128], value[32];
    snprintf(path, sizeof(path), "/sys/class/pwm/pwmchip%d/export", chip);
    snprintf(value, sizeof(value), "%d", channel);
    /* EBUSY when already exported is normal on restart; sysfs_write
     * failure here is not fatal by itself, the writes below verify. */
    (void)sysfs_write(path, value);
    snprintf(path, sizeof(path), "/sys/class/pwm/pwmchip%d/pwm%d/period", chip, channel);
    if (sysfs_write(path, "20000000") != 0) {
        snprintf(err, err_len, "pwmchip%d/pwm%d: cannot set 20 ms period", chip, channel);
        return -1;
    }
    return 0;
}

static void pwm_duty(hal_backend_t *b, int channel, int pulse_us) {
    if (channel < 0) return;
    char path[128], value[32];
    snprintf(path, sizeof(path), "/sys/class/pwm/pwmchip%d/pwm%d/duty_cycle",
             b->cfg.pwm_chip, channel);
    snprintf(value, sizeof(value), "%d", clamp_int(pulse_us, 0, 20000) * 1000);
    (void)sysfs_write(path, value);
    snprintf(path, sizeof(path), "/sys/class/pwm/pwmchip%d/pwm%d/enable",
             b->cfg.pwm_chip, channel);
    (void)sysfs_write(path, "1");
}

static void pwm_disable(hal_backend_t *b, int channel) {
    if (channel < 0) return;
    char path[128];
    snprintf(path, sizeof(path), "/sys/class/pwm/pwmchip%d/pwm%d/enable",
             b->cfg.pwm_chip, channel);
    (void)sysfs_write(path, "0");
}

static int gpio_export_out(int pin, char *err, size_t err_len) {
    if (pin < 0) return 0;
    char path[128], value[32];
    snprintf(path, sizeof(path), "/sys/class/gpio/export");
    snprintf(value, sizeof(value), "%d", pin);
    (void)sysfs_write(path, value); /* EBUSY == already exported */
    snprintf(path, sizeof(path), "/sys/class/gpio/gpio%d/direction", pin);
    if (sysfs_write(path, "out") != 0) {
        snprintf(err, err_len, "gpio%d: cannot set direction out (root or /sys mounted ro?)", pin);
        return -1;
    }
    return 0;
}

static void gpio_value(hal_backend_t *b, int pin, int high) {
    (void)b;
    if (pin < 0) return;
    char path[128];
    snprintf(path, sizeof(path), "/sys/class/gpio/gpio%d/value", pin);
    (void)sysfs_write(path, high ? "1" : "0");
}

static int linux_open(hal_backend_t *b, char *err, size_t err_len) {
    const int pins[] = {b->cfg.throttle_pin, b->cfg.pitch_pin, b->cfg.yaw_pin,
                        b->cfg.fin_pin, b->cfg.parachute_pin};
    const char *names[] = {"throttle", "pitch", "yaw", "fin", "parachute"};
    for (int i = 0; i < 5; i++) {
        if (pins[i] >= 0 && pwm_export(b->cfg.pwm_chip, pins[i], err, err_len) != 0) {
            char detail[192];
            snprintf(detail, sizeof(detail), "%s", err);
            snprintf(err, err_len, "%s channel: %s", names[i], detail);
            return -1;
        }
    }
    if (gpio_export_out(b->cfg.igniter_pin, err, err_len) != 0) return -1;
    if (gpio_export_out(b->cfg.arm_pin, err, err_len) != 0) return -1;
    /* Prove the safe state before accepting any command. */
    hal_backend_safe(b);
    return 0;
}

static void linux_apply(hal_backend_t *b, const hal_actuator_cmd_t *c) {
    pwm_duty(b, b->cfg.throttle_pin, hal_backend_throttle_us(c->throttle_pct));
    pwm_duty(b, b->cfg.pitch_pin, hal_backend_servo_us(c->tvc_pitch_deg, 15.0));
    pwm_duty(b, b->cfg.yaw_pin, hal_backend_servo_us(c->tvc_yaw_deg, 15.0));
    pwm_duty(b, b->cfg.fin_pin, hal_backend_servo_us(c->fin_roll_deg, 45.0));
    pwm_duty(b, b->cfg.parachute_pin, hal_backend_throttle_us(c->parachute_pct));
    const int igniter = c->armed && !c->abort && c->throttle_pct > 0.0;
    gpio_value(b, b->cfg.igniter_pin, igniter);
    b->igniter_on = igniter;
    gpio_value(b, b->cfg.arm_pin, c->armed && !c->abort);
}

#endif /* VINOGRAD_HARDWARE */

/* ---------------- public API ---------------- */

hal_backend_t *hal_backend_open(const hal_backend_config_t *cfg, char *err, size_t err_len) {
    if (err && err_len > 0) err[0] = '\0';
    hal_backend_t *b = (hal_backend_t *)calloc(1, sizeof(*b));
    if (!b) {
        if (err) snprintf(err, err_len, "out of memory");
        return NULL;
    }
    if (cfg) {
        b->cfg = *cfg;
    } else {
        hal_backend_config_defaults(&b->cfg);
    }
    b->fd = -1;
#if VINOGRAD_HARDWARE
    if (b->cfg.kind == HAL_BACKEND_SERIAL) {
        if (serial_open(b, err, err_len) != 0) {
            free(b);
            return NULL;
        }
    } else if (b->cfg.kind == HAL_BACKEND_LINUX) {
        if (linux_open(b, err, err_len) != 0) {
            free(b);
            return NULL;
        }
    }
#else
    if (b->cfg.kind != HAL_BACKEND_NULL) {
        if (err) snprintf(err, err_len,
                          "no hardware backend compiled; build with --features hardware "
                          "(make VINOGRAD_HARDWARE=1). See docs/safety.md");
        free(b);
        return NULL;
    }
#endif
    return b;
}

void hal_backend_write(hal_backend_t *b, uint64_t seq, const hal_actuator_cmd_t *applied) {
    if (!b || !applied) return;
    (void)seq; /* used by the serial frame in the hardware build */
    switch (b->cfg.kind) {
#if VINOGRAD_HARDWARE
        case HAL_BACKEND_SERIAL: serial_send(b, seq, applied); break;
        case HAL_BACKEND_LINUX: linux_apply(b, applied); b->frames++; break;
#endif
        case HAL_BACKEND_NULL: default: null_write(b); break;
    }
}

void hal_backend_safe(hal_backend_t *b) {
    if (!b) return;
    (void)sizeof(hal_actuator_cmd_t);
#if VINOGRAD_HARDWARE
    hal_actuator_cmd_t safe;
    memset(&safe, 0, sizeof(safe));
    safe.armed = 0;
    safe.abort = 1;
    safe.parachute_pct = 100.0;
#endif
    switch (b->cfg.kind) {
#if VINOGRAD_HARDWARE
        case HAL_BACKEND_SERIAL: serial_send(b, 0xFFFFFFFFull, &safe); break;
        case HAL_BACKEND_LINUX: {
            pwm_duty(b, b->cfg.throttle_pin, 1000);
            pwm_duty(b, b->cfg.pitch_pin, 1500);
            pwm_duty(b, b->cfg.yaw_pin, 1500);
            pwm_duty(b, b->cfg.fin_pin, 1500);
            pwm_duty(b, b->cfg.parachute_pin, 2000);
            gpio_value(b, b->cfg.igniter_pin, 0);
            gpio_value(b, b->cfg.arm_pin, 0);
            b->igniter_on = 0;
            break;
        }
#endif
        case HAL_BACKEND_NULL: default: break;
    }
}

void hal_backend_close(hal_backend_t *b) {
    if (!b) return;
    hal_backend_safe(b);
#if VINOGRAD_HARDWARE
    if (b->cfg.kind == HAL_BACKEND_LINUX) {
        const int pins[] = {b->cfg.throttle_pin, b->cfg.pitch_pin, b->cfg.yaw_pin,
                            b->cfg.fin_pin, b->cfg.parachute_pin};
        for (int i = 0; i < 5; i++) pwm_disable(b, pins[i]);
    }
#endif
    if (b->fd >= 0) close(b->fd);
    free(b);
}

const char *hal_backend_name(const hal_backend_t *b) {
    if (!b) return "none";
    switch (b->cfg.kind) {
        case HAL_BACKEND_SERIAL: return "serial";
        case HAL_BACKEND_LINUX: return "linux";
        default: return "null";
    }
}

uint64_t hal_backend_frames(const hal_backend_t *b) {
    return b ? b->frames : 0;
}

static int json_get_double(const char *json, const char *key, double *out) {
    char pat[64];
    const int plen = snprintf(pat, sizeof(pat), "\"%s\"", key);
    if (plen <= 2 || (size_t)plen >= sizeof(pat)) return 0;
    const char *p = json;
    while ((p = strstr(p, pat)) != NULL) {
        p += plen;
        while (*p == ' ' || *p == '\t') p++;
        if (*p != ':') continue;
        p++;
        while (*p == ' ' || *p == '\t') p++;
        char *end = NULL;
        const double val = strtod(p, &end);
        if (end == p || !isfinite(val)) return 0;
        *out = val;
        return 1;
    }
    return 0;
}

static int json_get_int(const char *json, const char *key, int *out) {
    char pat[64];
    const int plen = snprintf(pat, sizeof(pat), "\"%s\"", key);
    if (plen <= 2 || (size_t)plen >= sizeof(pat)) return 0;
    const char *p = json;
    while ((p = strstr(p, pat)) != NULL) {
        p += plen;
        while (*p == ' ' || *p == '\t') p++;
        if (*p != ':') continue;
        p++;
        while (*p == ' ' || *p == '\t') p++;
        if (strncmp(p, "true", 4) == 0) {
            *out = 1;
            return 1;
        }
        if (strncmp(p, "false", 5) == 0) {
            *out = 0;
            return 1;
        }
        char *end = NULL;
        const long val = strtol(p, &end, 10);
        if (end == p) return 0;
        *out = (int)val;
        return 1;
    }
    return 0;
}

static int parse_node_json_line(const char *line, hal_node_reading_t *node) {
    const char *lbrace = strchr(line, '{');
    const char *rbrace = strrchr(line, '}');
    if (!lbrace || !rbrace || rbrace <= lbrace) return 0;

    int fields = 0;
    double dval = 0.0;
    int ival = 0;

    if (json_get_double(lbrace, "sonar_m", &dval)) { node->sonar_m = dval; fields++; }
    if (json_get_double(lbrace, "lidar_m", &dval)) { node->lidar_m = dval; fields++; }
    if (json_get_double(lbrace, "radar_m", &dval)) { node->radar_m = dval; fields++; }
    if (json_get_double(lbrace, "radar_vel", &dval)) {
        node->radar_vel_mps = dval;
        fields++;
    } else if (json_get_double(lbrace, "radar_vel_mps", &dval)) {
        node->radar_vel_mps = dval;
        fields++;
    }
    if (json_get_double(lbrace, "temp_c", &dval)) { node->temp_c = dval; fields++; }
    if (json_get_double(lbrace, "pressure_hpa", &dval)) { node->pressure_hpa = dval; fields++; }
    if (json_get_double(lbrace, "imu_g", &dval)) { node->imu_g = dval; fields++; }
    if (json_get_int(lbrace, "btn_arm", &ival)) { node->btn_arm = ival; fields++; }
    if (json_get_int(lbrace, "btn_abort", &ival)) { node->btn_abort = ival; fields++; }
    if (json_get_int(lbrace, "crc_errors", &ival)) { node->crc_errors = ival; fields++; }

    if (fields == 0) return 0;
    node->valid = 1;
    node->rx_frames++;
    return 1;
}

int hal_backend_fuzz_node_json(const char *line) {
    if (!line) return 0;
    hal_node_reading_t node;
    memset(&node, 0, sizeof(node));
    return parse_node_json_line(line, &node);
}

int hal_backend_poll_node(hal_backend_t *b, hal_node_reading_t *out) {
    if (!b || b->cfg.kind != HAL_BACKEND_SERIAL || b->fd < 0) {
        if (out) memset(out, 0, sizeof(*out));
        return 0;
    }

    int parsed = 0;
    char tmp[256];
    for (;;) {
        const ssize_t r = read(b->fd, tmp, sizeof(tmp));
        if (r < 0) {
            if (errno == EINTR) continue;
            if (errno == EAGAIN || errno == EWOULDBLOCK) break;
            break;
        }
        if (r == 0) break;
        for (ssize_t i = 0; i < r; i++) {
            const char ch = tmp[i];
            if (ch == '\n') {
                if (b->rx_len < sizeof(b->rx_buf)) {
                    b->rx_buf[b->rx_len] = '\0';
                    if (parse_node_json_line(b->rx_buf, &b->last_node)) {
                        parsed++;
                    }
                }
                b->rx_len = 0;
            } else if (ch != '\r') {
                if (b->rx_len + 1 < sizeof(b->rx_buf)) {
                    b->rx_buf[b->rx_len++] = ch;
                } else {
                    /* Line overflow: discard remainder of line until '\n' to resync cleanly. */
                    b->rx_len = sizeof(b->rx_buf);
                }
            }
        }
    }

    if (out) *out = b->last_node;
    return parsed;
}
