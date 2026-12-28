/*
 * actuators.h - simulated actuator interface (TVC, fins, throttle,
 * parachute) with rate limiting and safety interlocks.
 *
 * Why a separate layer: guidance is allowed to *request* anything; the
 * actuator layer is where physics and safety constraints are enforced.
 * A disarmed state refuses all motion. Slew limits are enforced here,
 * not trusted from upstream.
 *
 * This is a simulated actuator model. There is no GPIO/PWM/SBUS output
 * in this repository: a board support package may implement
 * hal_actuator_apply() over real hardware only after its own safety
 * review. See LICENSE (NOTICE FOR AEROSPACE USE).
 */
#ifndef HAL_ACTUATORS_H
#define HAL_ACTUATORS_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Applied-command fault bits (why a request was modified/refused). */
#define HAL_ACT_FAULT_DISARMED    (1u << 0)
#define HAL_ACT_FAULT_SLEW_LIMIT  (1u << 1)
#define HAL_ACT_FAULT_RANGE_LIMIT (1u << 2)
#define HAL_ACT_FAULT_ABORT_LATCH (1u << 3)
#define HAL_ACT_FAULT_WATCHDOG    (1u << 4)
#define HAL_ACT_FAULT_MAX_ON_TIME (1u << 5)

/* Hard clamps. These are constants, not configuration: a test asserts each
 * value and docs/safety.md quotes the same numbers. Changing one is a safety
 * review, not a tuning change. */
#define HAL_ACT_MAX_THROTTLE_PCT     100.0
#define HAL_ACT_MAX_TVC_DEG          15.0
#define HAL_ACT_MAX_FIN_DEG          45.0
#define HAL_ACT_MAX_THROTTLE_RATE_PCT_S 150.0
#define HAL_ACT_MAX_SERVO_RATE_DEG_S 90.0
#define HAL_ACT_MAX_ON_TIME_S        60.0   /* throttled time per run */
#define HAL_ACT_MAX_RUN_DURATION_S   600.0  /* longest supported hardware-output run */
#define HAL_ACT_WATCHDOG_TIMEOUT_S   0.25  /* dead-man timeout */

typedef struct {
    double throttle_pct;    /* 0..100 */
    double tvc_pitch_deg;   /* -15..15 */
    double tvc_yaw_deg;     /* -15..15 */
    double fin_roll_deg;    /* -45..45 */
    double parachute_pct;   /* 0..100, latched once deployed */
    uint32_t armed;
    uint32_t abort;
} hal_actuator_cmd_t;

typedef struct {
    hal_actuator_cmd_t applied;
    double throttle_rate_pct_s; /* actuator capability, e.g. 150 %/s */
    double servo_rate_deg_s;    /* e.g. 90 deg/s */
    uint32_t last_faults;
    double throttle_on_time_s;  /* accumulated throttled time in this run */
    double runtime_s;           /* accumulated simulated time */
    uint32_t watchdog_armed;    /* a control loop has kicked the watchdog */
    double watchdog_last_s;     /* time of the last kick */
} hal_actuator_state_t;

void hal_actuator_init(hal_actuator_state_t *state);

/* Apply a requested command for dt_s. Returns the applied-command fault
 * bitmask (0 = applied exactly as requested). Never trusts `want`:
 *   - disarmed => all motion zero, HAL_ACT_FAULT_DISARMED if non-zero asked
 *   - abort    => throttle 0, parachute 100, latched
 *   - every channel is clamped to its physical range and slew rate
 */
uint32_t hal_actuator_apply(hal_actuator_state_t *state,
                            const hal_actuator_cmd_t *want, double dt_s);

/* Reset the parachute latch (ground maintenance only). */
void hal_actuator_reset_latch(hal_actuator_state_t *state);

/* Dead-man watchdog. The control loop kicks it every period; if more than
 * HAL_ACT_WATCHDOG_TIMEOUT_S passes without a kick, the check forces throttle
 * to 0 and centres the servos and reports HAL_ACT_FAULT_WATCHDOG. The parachute
 * latch is left as it is (deployment is safety-positive). */
void hal_actuator_watchdog_kick(hal_actuator_state_t *state, double now_s);
uint32_t hal_actuator_watchdog_check(hal_actuator_state_t *state, double now_s);

#ifdef __cplusplus
}
#endif
#endif /* HAL_ACTUATORS_H */
