/*
 * actuator_backend.h - real output backends for applied actuator commands.
 *
 * VINOGRAD ships three backends:
 *   HAL_BACKEND_NULL    no output (default; host simulation, CI, docs)
 *   HAL_BACKEND_SERIAL  framed serial to an ESP32/Arduino node, which owns
 *                       the servos/ignition hardware (firmware/)
 *   HAL_BACKEND_LINUX   direct Linux sysfs PWM + GPIO on a custom board
 *                       (Raspberry-Pi-class SBC, Single-Board Computer),
 *                       driven from config/hardware.json pin mapping
 *
 * The backend only ever receives the *applied* command: the output of
 * hal_actuator_apply(). Guidance can ask for anything; only interlocked,
 * slew-limited values reach hardware. hal_backend_safe() is called on
 * abort and at shutdown: throttle off, servos centred, igniter and arm
 * relay de-energised, recovery channel deployed.
 *
 * EXPERIMENTAL HARDWARE WARNING: these drivers energise real pins. Read
 * LICENSE (NOTICE FOR AEROSPACE USE) and docs/hardware.md before
 * connecting anything that can burn, spin or deploy.
 */
#ifndef HAL_ACTUATOR_BACKEND_H
#define HAL_ACTUATOR_BACKEND_H

#include "actuators.h"

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    HAL_BACKEND_NULL = 0,
    HAL_BACKEND_SERIAL = 1,
    HAL_BACKEND_LINUX = 2
} hal_backend_kind_t;

/* Fail closed at compile time. The default build compiles only the NULL
 * backend (HAL_BACKEND_HARDWARE_COMPILED == 0). Serial and Linux outputs
 * need -DVINOGRAD_HARDWARE=1 (Makefile: VINOGRAD_HARDWARE=1). */
#ifndef VINOGRAD_HARDWARE
#define VINOGRAD_HARDWARE 0
#endif
#define HAL_BACKEND_HARDWARE_COMPILED (VINOGRAD_HARDWARE ? 1 : 0)

typedef struct {
    hal_backend_kind_t kind;
    const char *name;
} hal_backend_entry_t;

/* The compile-time backend table. Count is 1 (null only) in the default
 * build and 3 in the hardware build; a unit test asserts the count. */
size_t hal_backend_count(void);
const hal_backend_entry_t *hal_backend_table(void);

/* Flat board-support configuration. Mirrors config/hardware.json. */
typedef struct {
    hal_backend_kind_t kind;
    char serial_device[128];   /* SERIAL only, e.g. "/dev/ttyUSB0" */
    int baud;                  /* SERIAL only */
    int pwm_chip;              /* LINUX: /sys/class/pwm/pwmchip<N> */
    int throttle_pin;          /* PWM channel numbers; -1 = unused */
    int pitch_pin;
    int yaw_pin;
    int fin_pin;
    int parachute_pin;
    int igniter_pin;           /* GPIO, -1 = unused */
    int arm_pin;               /* GPIO arm/interlock relay, -1 = unused */
} hal_backend_config_t;

typedef struct hal_backend hal_backend_t;

/* Defaults for a NULL backend; start from this and override. */
void hal_backend_config_defaults(hal_backend_config_t *cfg);

/* Open a backend. Returns NULL and writes a human-readable reason into
 * `err` on failure (missing device, no permission, bad config). A NULL
 * backend never fails. */
hal_backend_t *hal_backend_open(const hal_backend_config_t *cfg,
                                char *err, size_t err_len);

/* Send one applied command. `seq` is the telemetry sequence number, used
 * by the serial protocol for gap detection on the node. */
void hal_backend_write(hal_backend_t *b, uint64_t seq,
                       const hal_actuator_cmd_t *applied);

/* Force the safe state: throttle off, servos centred, igniter/arm low,
 * parachute channel fully deployed. Safe to call repeatedly. */
void hal_backend_safe(hal_backend_t *b);

/* Safe + release. NULL-safe. */
void hal_backend_close(hal_backend_t *b);

const char *hal_backend_name(const hal_backend_t *b);
uint64_t hal_backend_frames(const hal_backend_t *b);

typedef struct {
    int valid;           /* 1 if at least one JSON report was parsed */
    uint64_t rx_frames;  /* total JSON reports parsed */
    double sonar_m;
    double lidar_m;
    double radar_m;
    double radar_vel_mps;
    double temp_c;
    double pressure_hpa;
    double imu_g;
    int btn_arm;
    int btn_abort;
    int crc_errors;
} hal_node_reading_t;

/* Non-blocking drain of serial RX; returns number of newly parsed node frames. */
int hal_backend_poll_node(hal_backend_t *b, hal_node_reading_t *out);
int hal_backend_fuzz_node_json(const char *line);

/* ---- frame encoding (public so host tools and tests can verify) ---- */

/* Serial frame, one ASCII line:
 *   VG1,<seq>,<armed>,<abort>,<thr_x10>,<pitch_x100>,<yaw_x100>,
 *       <fin_x100>,<chute_x10>,<crc32-8hex>\n
 * CRC-32 covers the text before the final comma. CR/LF terminated. */
int hal_backend_encode_frame(uint64_t seq, const hal_actuator_cmd_t *c,
                             char *buf, size_t cap);
int hal_backend_parse_vg1(const char *frame);

/* Standard hobby PWM: 1000..2000 us pulse. */
int hal_backend_throttle_us(double throttle_pct);          /* 0..100 */
int hal_backend_servo_us(double deg, double max_deg);      /* 1500 centre */

#ifdef __cplusplus
}
#endif
#endif /* HAL_ACTUATOR_BACKEND_H */
