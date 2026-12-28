/*
 * actuators.c - deterministic actuator model.
 *
 * Slew limiting is a first-class behaviour, not a detail: a fin that
 * snaps to 45 degrees in one control period is a structural failure in
 * the real world, and a simulator that allows it teaches the wrong
 * lesson. Every channel is rate-limited by capability * dt.
 */
#include "actuators.h"

#include <math.h>
#include <string.h>

static double clamp(double v, double lo, double hi) {
    if (!isfinite(v)) return 0.0; /* NaN request becomes safe zero */
    if (v < lo) return lo;
    if (v > hi) return hi;
    return v;
}

/* Move `current` toward `target` by at most max_step. Reports whether the
 * target was reached exactly. */
static int slew(double *current, double target, double max_step) {
    const double delta = target - *current;
    if (fabs(delta) <= max_step) {
        *current = target;
        return 1;
    }
    *current += (delta > 0 ? max_step : -max_step);
    return 0;
}

void hal_actuator_init(hal_actuator_state_t *state) {
    memset(state, 0, sizeof(*state));
    state->throttle_rate_pct_s = HAL_ACT_MAX_THROTTLE_RATE_PCT_S;
    state->servo_rate_deg_s = HAL_ACT_MAX_SERVO_RATE_DEG_S;
}

void hal_actuator_watchdog_kick(hal_actuator_state_t *state, double now_s) {
    if (!state || !isfinite(now_s)) return;
    state->watchdog_armed = 1;
    state->watchdog_last_s = now_s;
}

uint32_t hal_actuator_watchdog_check(hal_actuator_state_t *state, double now_s) {
    if (!state || !state->watchdog_armed || !isfinite(now_s)) return 0;
    if (now_s - state->watchdog_last_s <= HAL_ACT_WATCHDOG_TIMEOUT_S) return 0;
    /* Dead-man: cut throttle, centre every control surface. */
    state->applied.throttle_pct = 0.0;
    state->applied.tvc_pitch_deg = 0.0;
    state->applied.tvc_yaw_deg = 0.0;
    state->applied.fin_roll_deg = 0.0;
    state->last_faults |= HAL_ACT_FAULT_WATCHDOG;
    return HAL_ACT_FAULT_WATCHDOG;
}

void hal_actuator_reset_latch(hal_actuator_state_t *state) {
    state->applied.parachute_pct = 0.0;
}

uint32_t hal_actuator_apply(hal_actuator_state_t *state,
                            const hal_actuator_cmd_t *want, double dt_s) {
    if (!state || !want || dt_s <= 0.0) return 0;
    uint32_t faults = 0;

    /* Interlock 1: abort is latched and outranks arming. Recovery is
     * safety-positive, so it must still work when the vehicle is not
     * armed (regression found by a geofence-abort test: guidance drops
     * armed to 0 on abort, so the old order swallowed the chute). */
    if (want->abort || state->applied.abort) {
        state->applied.abort = 1;
        state->applied.armed = want->armed ? 1u : state->applied.armed;
        state->applied.throttle_pct = 0.0;
        state->applied.parachute_pct = 100.0;
        state->applied.tvc_pitch_deg = 0.0;
        state->applied.tvc_yaw_deg = 0.0;
        state->applied.fin_roll_deg = 0.0;
        faults |= HAL_ACT_FAULT_ABORT_LATCH;
        if (!want->armed) faults |= HAL_ACT_FAULT_DISARMED;
        state->last_faults = faults;
        return faults;
    }

    /* Interlock 2: disarmed means the vehicle does not move. A request
     * that asks for motion while disarmed is recorded, not honoured. */
    if (!want->armed) {
        const int asked_for_motion =
            want->throttle_pct > 0.0 || want->tvc_pitch_deg != 0.0 ||
            want->tvc_yaw_deg != 0.0 || want->fin_roll_deg != 0.0 ||
            want->parachute_pct > 0.0;
        state->applied.armed = 0;
        state->applied.abort = 0;
        state->applied.throttle_pct = 0.0;
        state->applied.tvc_pitch_deg = 0.0;
        state->applied.tvc_yaw_deg = 0.0;
        state->applied.fin_roll_deg = 0.0;
        state->applied.parachute_pct = 0.0;
        state->last_faults = asked_for_motion ? HAL_ACT_FAULT_DISARMED : 0;
        return state->last_faults;
    }

    state->applied.armed = 1;

    /* Range clamps: a request outside the physical envelope is limited
     * and reported, never silently accepted. */
    double t_pitch = clamp(want->tvc_pitch_deg, -HAL_ACT_MAX_TVC_DEG, HAL_ACT_MAX_TVC_DEG);
    double t_yaw = clamp(want->tvc_yaw_deg, -HAL_ACT_MAX_TVC_DEG, HAL_ACT_MAX_TVC_DEG);
    double t_fin = clamp(want->fin_roll_deg, -HAL_ACT_MAX_FIN_DEG, HAL_ACT_MAX_FIN_DEG);
    double t_thr = clamp(want->throttle_pct, 0.0, HAL_ACT_MAX_THROTTLE_PCT);
    double t_chute = clamp(want->parachute_pct, 0.0, 100.0);
    if (t_pitch != want->tvc_pitch_deg || t_yaw != want->tvc_yaw_deg ||
        t_fin != want->fin_roll_deg || t_thr != want->throttle_pct ||
        t_chute != want->parachute_pct) {
        faults |= HAL_ACT_FAULT_RANGE_LIMIT;
    }

    /* Slew limits: throttle and servos have finite rates. */
    const double servo_step = state->servo_rate_deg_s * dt_s;
    const double thr_step = state->throttle_rate_pct_s * dt_s;
    int reached = 1;
    reached &= slew(&state->applied.tvc_pitch_deg, t_pitch, servo_step);
    reached &= slew(&state->applied.tvc_yaw_deg, t_yaw, servo_step);
    reached &= slew(&state->applied.fin_roll_deg, t_fin, servo_step);
    reached &= slew(&state->applied.throttle_pct, t_thr, thr_step);

    /* Parachute is a one-way latch: once out, it stays out. */
    if (t_chute > state->applied.parachute_pct) {
        state->applied.parachute_pct = t_chute;
    }
    if (!reached) faults |= HAL_ACT_FAULT_SLEW_LIMIT;

    /* Hard total on-time clamp: once the motor has been driven for
     * HAL_ACT_MAX_ON_TIME_S in a run, throttle is refused until reset. */
    state->runtime_s += dt_s;
    if (state->applied.throttle_pct > 0.0) {
        state->throttle_on_time_s += dt_s;
    }
    if (state->throttle_on_time_s >= HAL_ACT_MAX_ON_TIME_S) {
        state->applied.throttle_pct = 0.0;
        faults |= HAL_ACT_FAULT_MAX_ON_TIME;
    }

    state->last_faults = faults;
    return faults;
}
