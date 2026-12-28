/*
 * guidance.hpp - flight computer for the simulated research rocket.
 *
 * EXPERIMENTAL. NOT FLIGHT SOFTWARE. This computes commands against a
 * simulated plant only (one vertical axis plus an attitude state).
 *
 * Interlocks have one profile: `full` (physical ARM switch, nominal
 * health, geofence and over-g aborts). There is no unlatch path: the
 * scenario loader refuses a file that tries to turn a rule off, and
 * Simulation always builds the full policy.
 *
 * The commanded values are *requests*. firmware-core/c-hal/actuators.h
 * is where they are range- and slew-limited and where a disarmed state
 * refuses motion. Guidance never bypasses that layer.
 */
#pragma once

#include "actuators.h"
#include "hal.h"

#include <array>
#include <cstdint>
#include <string>

enum class FlightPhase : uint32_t {
    Pad = 0,
    Armed = 1,
    Ascent = 2,
    GravityTurn = 3,
    Coast = 4,
    Apogee = 5,
    Descent = 6,
    Landed = 7,
    Abort = 8
};

enum class GuidanceMode : uint32_t {
    Off = 0,
    Manual = 1,
    AttitudeHold = 2,
    GravityTurn = 3,
    AbortMode = 4
};

const char *flight_phase_name(FlightPhase p);
const char *guidance_mode_name(GuidanceMode m);

struct ActuatorCommand {
    uint64_t timestamp_us = 0;
    uint32_t flight_phase = 0;
    uint32_t guidance_mode = 0;
    uint32_t armed = 0;
    uint32_t abort = 0;
    double throttle_pct = 0.0;
    double tvc_pitch_deg = 0.0;
    double tvc_yaw_deg = 0.0;
    double fin_roll_deg = 0.0;
    double parachute_pct = 0.0;
    double commanded_accel_mps2 = 0.0;
    double g_load = 0.0;
};

/* The protective rules. One profile exists (`full`); every field is true.
 * The fields stay for the control loop's readability, but no CLI flag,
 * scenario field, panel setting or config file can set one to false. */
struct InterlockPolicy {
    bool arm_switch_required = true;    // require the ARM button/line
    bool require_nominal_health = true; // arm only in HAL_STATE_NOMINAL
    bool abort_on_unsafe_health = true; // SAFE/FAULT health latches abort
    bool geofence_enabled = true;       // breach latches abort
    bool over_g_enabled = true;         // exceeding max_g latches abort

    /* All protective rules on (the only profile). */
    static InterlockPolicy full() { return InterlockPolicy{}; }
};

/* Vehicle and flight parameters, all simulated. */
struct GuidanceConfig {
    bool enabled = false;
    InterlockPolicy interlocks{};
    double dry_mass_kg = 18.0;
    double prop_mass_kg = 6.0;
    double thrust_n = 900.0;
    double burn_time_s = 6.0;
    double drag_area = 0.02 * 0.45;  // Cd * A (m^2)
    double target_apogee_m = 3000.0;
    double geofence_radius_m = 2000.0;
    double max_g = 12.0;
    double max_pitch_deg = 20.0;
    /* TVC authority: how fast the airframe pitch follows a command. */
    double attitude_rate_deg_s_per_deg = 6.0;
    double pad_hold_s = 0.5;     // armed -> ignition delay
    double start_lat_deg = 0.0;
    double start_lon_deg = 0.0;
    double ground_elevation_m = 0.0;
    double heading_deg = 90.0;
    double wind_speed_mps = 0.0;
    double wind_dir_deg = 270.0;
    double ambient_temp_c = 15.0;
    uint64_t seed = 42;
};

class FlightComputer {
  public:
    /* `arm_switch` comes from the physical ARM button. Interlocks are
     * always full, so config.interlocks.arm_switch_required is true. */
    FlightComputer(const GuidanceConfig &config, bool arm_switch);

    /* One-way latch for the physical ARM switch. */
    void set_arm_switch(bool on);

    /* Split control-loop: compute requested command from current truth/health,
     * then step the 3-DOF+3-axis plant with the HAL-applied actuator state. */
    ActuatorCommand compute_command(const hal_truth_t &truth,
                                    const hal_health_t &health, double dt_s,
                                    bool abort_button);
    void step_plant(const hal_actuator_cmd_t &applied, double dt_s);

    /* Convenience wrapper: compute_command -> internal hal_actuator_apply -> step_plant. */
    ActuatorCommand update(const hal_truth_t &truth, const hal_health_t &health,
                           double dt_s, bool abort_button);

    /* Plant outputs used to drive the simulated truth state. */
    double lat_deg() const { return lat_deg_; }
    double lon_deg() const { return lon_deg_; }
    double altitude_m() const { return altitude_m_; }
    double horizontal_speed_mps() const { return horizontal_speed_mps_; }
    double vertical_speed_mps() const { return v_u_; }
    double heading_deg() const { return yaw_deg_; }
    double attitude_pitch_deg() const { return pitch_deg_; }
    double attitude_roll_deg() const { return roll_deg_; }
    double turn_rate_deg_s() const { return turn_rate_deg_s_; }
    const std::array<double, 3> &body_accel_mps2() const { return body_accel_mps2_; }
    const std::array<double, 3> &body_rates_deg_s() const { return body_rates_deg_s_; }
    double mass_kg() const;
    double thrust_n() const { return last_thrust_n_; }
    double last_g_load() const { return last_g_load_; }
    double last_commanded_accel_mps2() const { return last_commanded_accel_mps2_; }

    FlightPhase phase() const { return phase_; }
    GuidanceMode mode() const { return mode_; }
    double time_s() const { return time_s_; }
    const GuidanceConfig &config() const { return config_; }
    /* Reason for the last abort, empty when not aborted. */
    const std::string &abort_reason() const { return abort_reason_; }
    bool armed() const { return armed_; }

  private:
    void enter(FlightPhase p);
    void abort(const std::string &reason);
    bool geofence_exceeded(const hal_truth_t &truth) const;
    double predict_apogee_m() const;
    double next_gust_gauss();

    GuidanceConfig config_;
    FlightPhase phase_ = FlightPhase::Pad;
    GuidanceMode mode_ = GuidanceMode::Off;
    bool arm_switch_ = false;
    bool armed_ = false;
    bool abort_latched_ = false;
    std::string abort_reason_;
    hal_actuator_state_t actuator_state_{};

    double lat_deg_ = 0.0;
    double lon_deg_ = 0.0;
    double altitude_m_ = 0.0;
    double v_e_ = 0.0;
    double v_n_ = 0.0;
    double v_u_ = 0.0;
    double horizontal_speed_mps_ = 0.0;

    double pitch_deg_ = 0.0;
    double yaw_deg_ = 90.0;
    double roll_deg_ = 0.0;
    double pitch_rate_deg_s_ = 0.0;
    double yaw_rate_deg_s_ = 0.0;
    double roll_rate_deg_s_ = 0.0;
    double turn_rate_deg_s_ = 0.0;
    std::array<double, 3> body_accel_mps2_{0.0, 0.0, 9.80665};
    std::array<double, 3> body_rates_deg_s_{0.0, 0.0, 0.0};

    double prop_used_kg_ = 0.0;
    double burn_elapsed_s_ = 0.0;
    double armed_at_s_ = -1.0;
    double time_s_ = 0.0;
    double last_pitch_error_ = 0.0;
    double pitch_integral_ = 0.0;
    double roll_integral_ = 0.0;
    double last_thrust_n_ = 0.0;
    double last_g_load_ = 1.0;
    double last_commanded_accel_mps2_ = 0.0;
    double chute_deploy_ = 0.0;
    double main_frac_ = 0.0;
    double applied_throttle_pct_ = 0.0;

    uint64_t gust_rng_state_ = 1;
    double gust_e_ = 0.0;
    double gust_n_ = 0.0;

    bool origin_set_ = false;
    double start_lat_ = 0.0;
    double start_lon_ = 0.0;
};
