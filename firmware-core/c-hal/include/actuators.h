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

#ifdef __cplusplus
}
#endif
#endif /* HAL_ACTUATORS_H */
