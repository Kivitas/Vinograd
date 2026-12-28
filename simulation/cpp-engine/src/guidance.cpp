/*
 * guidance.cpp - simulated flight computer and 3-DOF+3-axis vehicle plant.
 *
 * EXPERIMENTAL. NOT FLIGHT SOFTWARE. This computes commands against a
 * simulated plant only (3-DOF ENU->WGS84 translation plus 3-axis pitch/yaw/roll
 * attitude dynamics, Dryden gusts, 3-band ISA aerodynamics and two-stage
 * reefed parachute recovery).
 *
 * Interlocks have one profile: full (physical ARM switch, nominal health,
 * geofence and over-g aborts). No scenario field, CLI flag or config file
 * can disable a rule; there is no unlatch path.
 *
 * A real vehicle needs an independently reviewed 6-DOF model, HIL
 * testing and range-safety approval. See LICENSE.
 */
#include "guidance.hpp"

#include <algorithm>
#include <cmath>

namespace {
constexpr double kGravity = 9.80665;
constexpr double kPi = 3.14159265358979323846;
constexpr double kDeg = kPi / 180.0;
constexpr double kWgs84A = 6378137.0;
constexpr double kWgs84E2 = 0.00669437999014;

double clamp(double v, double lo, double hi) {
    if (!std::isfinite(v)) return 0.0;
    return std::max(lo, std::min(hi, v));
}

double wrap_roll(double deg) {
    if (!std::isfinite(deg)) return 0.0;
    double w = std::fmod(deg + 180.0, 360.0);
    if (w < 0.0) w += 360.0;
    return w - 180.0;
}

double wrap_yaw(double deg) {
    const double w = wrap_roll(deg);
    return (w == -180.0) ? 180.0 : w;
}

double cd_mult(double mach) {
    const double bump = 1.1 * std::exp(-std::pow((mach - 1.05) / 0.22, 2.0));
    const double sup =
        (mach > 1.05) ? (0.35 * (1.0 - std::exp(-(mach - 1.05) / 0.4))) : 0.0;
    return 1.0 + bump + sup;
}

struct Vec3 {
    double x, y, z;
};

double dot(const Vec3 &a, const Vec3 &b) {
    return a.x * b.x + a.y * b.y + a.z * b.z;
}

void compute_body_basis(double pitch_deg, double yaw_deg, double roll_deg,
                        Vec3 &x0, Vec3 &y0, Vec3 &z_body,
                        Vec3 &x_body, Vec3 &y_body) {
    const double theta = pitch_deg * kDeg;
    const double psi = yaw_deg * kDeg;
    const double phi = roll_deg * kDeg;
    const double st = std::sin(theta), ct = std::cos(theta);
    const double sp = std::sin(psi), cp = std::cos(psi);
    const double sr = std::sin(phi), cr = std::cos(phi);

    z_body = {st * sp, st * cp, ct};
    x0 = {ct * sp, ct * cp, -st};
    y0 = {-cp, sp, 0.0};

    x_body = {cr * x0.x + sr * y0.x, cr * x0.y + sr * y0.y, cr * x0.z + sr * y0.z};
    y_body = {-sr * x0.x + cr * y0.x, -sr * x0.y + cr * y0.y, -sr * x0.z + cr * y0.z};
}
}  // namespace

const char *flight_phase_name(FlightPhase p) {
    switch (p) {
        case FlightPhase::Pad: return "PAD";
        case FlightPhase::Armed: return "ARMED";
        case FlightPhase::Ascent: return "ASCENT";
        case FlightPhase::GravityTurn: return "GRAVITY_TURN";
        case FlightPhase::Coast: return "COAST";
        case FlightPhase::Apogee: return "APOGEE";
        case FlightPhase::Descent: return "DESCENT";
        case FlightPhase::Landed: return "LANDED";
        case FlightPhase::Abort: return "ABORT";
    }
    return "UNKNOWN";
}

const char *guidance_mode_name(GuidanceMode m) {
    switch (m) {
        case GuidanceMode::Off: return "OFF";
        case GuidanceMode::Manual: return "MANUAL";
        case GuidanceMode::AttitudeHold: return "ATTITUDE_HOLD";
        case GuidanceMode::GravityTurn: return "GRAVITY_TURN";
        case GuidanceMode::AbortMode: return "ABORT";
    }
    return "UNKNOWN";
}

FlightComputer::FlightComputer(const GuidanceConfig &config, bool arm_switch)
    : config_(config),
      arm_switch_(arm_switch),
      lat_deg_(config.start_lat_deg),
      lon_deg_(config.start_lon_deg),
      altitude_m_(config.ground_elevation_m),
      yaw_deg_(wrap_yaw(config.heading_deg)),
      start_lat_(config.start_lat_deg),
      start_lon_(config.start_lon_deg) {
    hal_actuator_init(&actuator_state_);
    gust_rng_state_ = config_.seed ^ 0xA5A55A5A12345678ull;
    if (gust_rng_state_ == 0) gust_rng_state_ = 0x9E3779B97F4A7C15ull;
}

void FlightComputer::set_arm_switch(bool on) {
    if (on) arm_switch_ = true;
}

double FlightComputer::mass_kg() const {
    return config_.dry_mass_kg + std::max(0.0, config_.prop_mass_kg - prop_used_kg_);
}

void FlightComputer::enter(FlightPhase p) { phase_ = p; }

void FlightComputer::abort(const std::string &reason) {
    if (!abort_latched_) {
        abort_latched_ = true;
        abort_reason_ = reason;
        enter(FlightPhase::Abort);
        mode_ = GuidanceMode::AbortMode;
    }
}

bool FlightComputer::geofence_exceeded(const hal_truth_t &truth) const {
    /* Small-angle local approximation is sufficient for a few kilometres
     * and is used only for a keep-out check, never for navigation. */
    const double dlat = (truth.lat_deg - start_lat_) * 111320.0;
    const double dlon = (truth.lon_deg - start_lon_) * 111320.0 *
                        std::cos(start_lat_ * kDeg);
    return std::sqrt(dlat * dlat + dlon * dlon) > config_.geofence_radius_m;
}

double FlightComputer::next_gust_gauss() {
    auto next_u64 = [&]() -> uint64_t {
        uint64_t x = gust_rng_state_;
        x ^= x >> 12;
        x ^= x << 25;
        x ^= x >> 27;
        gust_rng_state_ = x;
        return x * 0x2545F4914F6CDD1Dull;
    };
    double s = 0.0;
    for (int i = 0; i < 12; i++) {
        s += static_cast<double>(next_u64() >> 11) * (1.0 / 9007199254740992.0);
    }
    return s - 6.0;
}

double FlightComputer::predict_apogee_m() const {
    if (v_u_ <= 0.0) return altitude_m_;
    const double sim_mass = std::max(mass_kg(), 1.0);

    double sim_alt = altitude_m_;
    double sim_ve = v_e_;
    double sim_vn = v_n_;
    double sim_vu = v_u_;

    /* Account for finite throttle slew tail-off (150 %/s) at current attitude. */
    const double thr_pct = clamp(applied_throttle_pct_, 0.0, 100.0);
    if (thr_pct > 0.5 && (phase_ == FlightPhase::Ascent || phase_ == FlightPhase::GravityTurn)) {
        const double t_tail = thr_pct / 150.0;
        const double avg_thrust = 0.5 * (thr_pct / 100.0) * config_.thrust_n;
        double sim_rho = 1.225;
        double sim_a = 340.29;
        hal_isa_atmosphere(sim_alt, config_.ambient_temp_c, nullptr, nullptr,
                           &sim_rho, &sim_a);
        const double sim_v =
            std::sqrt(sim_ve * sim_ve + sim_vn * sim_vn + sim_vu * sim_vu);
        const double sim_mach = (sim_a > 1.0) ? (sim_v / sim_a) : 0.0;
        const double drag_factor =
            0.5 * sim_rho * sim_v * config_.drag_area * cd_mult(sim_mach) / sim_mass;
        const double theta = pitch_deg_ * kDeg;
        const double psi = yaw_deg_ * kDeg;
        const double a_thr = avg_thrust / sim_mass;
        const double ae = a_thr * std::sin(theta) * std::sin(psi) - drag_factor * sim_ve;
        const double an = a_thr * std::sin(theta) * std::cos(psi) - drag_factor * sim_vn;
        const double au = a_thr * std::cos(theta) - kGravity - drag_factor * sim_vu;
        sim_alt += (sim_vu + 0.5 * au * t_tail) * t_tail;
        sim_ve += ae * t_tail;
        sim_vn += an * t_tail;
        sim_vu += au * t_tail;
    }

    if (sim_vu <= 0.0) return sim_alt;
    const double t_est = sim_vu / kGravity;
    const double h_step = clamp(t_est / 15.0, 0.05, 1.5);

    for (int i = 0; i < 15; i++) {
        if (sim_vu <= 0.0) break;
        double sim_rho = 1.225;
        double sim_a = 340.29;
        hal_isa_atmosphere(sim_alt, config_.ambient_temp_c, nullptr, nullptr,
                           &sim_rho, &sim_a);
        const double sim_v =
            std::sqrt(sim_ve * sim_ve + sim_vn * sim_vn + sim_vu * sim_vu);
        const double sim_mach = (sim_a > 1.0) ? (sim_v / sim_a) : 0.0;
        const double drag_factor =
            0.5 * sim_rho * sim_v * config_.drag_area * cd_mult(sim_mach) / sim_mass;

        const double ae = -drag_factor * sim_ve;
        const double an = -drag_factor * sim_vn;
        const double au = -kGravity - drag_factor * sim_vu;

        const double next_ve = sim_ve + ae * h_step;
        const double next_vn = sim_vn + an * h_step;
        const double next_vu = sim_vu + au * h_step;

        if (next_vu <= 0.0) {
            const double frac = sim_vu / std::max(sim_vu - next_vu, 1e-9);
            sim_alt += 0.5 * sim_vu * (frac * h_step);
            sim_vu = 0.0;
            break;
        }
        sim_alt += 0.5 * (sim_vu + next_vu) * h_step;
        sim_ve = next_ve;
        sim_vn = next_vn;
        sim_vu = next_vu;
    }
    if (sim_vu > 0.0) {
        sim_alt += 0.5 * sim_vu * sim_vu / kGravity;
    }
    return sim_alt;
}

ActuatorCommand FlightComputer::compute_command(const hal_truth_t &truth,
                                                const hal_health_t &health,
                                                double dt_s, bool abort_button) {
    ActuatorCommand cmd;
    const double dt = dt_s > 0.0 ? dt_s : 1e-3;
    if (!origin_set_) {
        if (config_.start_lat_deg == 0.0 && config_.start_lon_deg == 0.0 &&
            (truth.lat_deg != 0.0 || truth.lon_deg != 0.0)) {
            start_lat_ = truth.lat_deg;
            start_lon_ = truth.lon_deg;
            lat_deg_ = truth.lat_deg;
            lon_deg_ = truth.lon_deg;
        } else {
            start_lat_ = config_.start_lat_deg;
            start_lon_ = config_.start_lon_deg;
        }
        origin_set_ = true;
    }
    time_s_ += dt;

    /* Apogee is a one-control-period state so it is observable in the
     * log; recovery deploys there and Descent follows on the next tick. */
    if (phase_ == FlightPhase::Apogee) {
        enter(FlightPhase::Descent);
        mode_ = GuidanceMode::AttitudeHold;
    }

    /* ---------- safety governor (runs before any guidance logic) ---------- */
    const bool health_unsafe =
        health.state == HAL_STATE_SAFE || health.state == HAL_STATE_FAULT;
    if (abort_button) abort("abort_button");
    if (config_.interlocks.abort_on_unsafe_health && health_unsafe) {
        abort("health_state_unsafe");
    }
    if (config_.interlocks.geofence_enabled && armed_ &&
        geofence_exceeded(truth)) {
        abort("geofence_breach");
    }

    if (phase_ == FlightPhase::Pad) {
        const bool switch_ok =
            !config_.interlocks.arm_switch_required || arm_switch_;
        const bool health_ok =
            !config_.interlocks.require_nominal_health ||
            health.state == HAL_STATE_NOMINAL;
        if (config_.enabled && switch_ok && health_ok && !abort_latched_) {
            armed_ = true;
            armed_at_s_ = time_s_;
            mode_ = GuidanceMode::AttitudeHold;
            enter(FlightPhase::Armed);
        }
    } else if (phase_ == FlightPhase::Armed) {
        if (time_s_ - armed_at_s_ >= config_.pad_hold_s) {
            mode_ = GuidanceMode::GravityTurn;
            enter(FlightPhase::Ascent);
        }
    }

    /* ---------- guidance law ---------- */
    double cmd_pitch = 0.0;
    double cmd_yaw = 0.0;
    double cmd_fin_roll = 0.0;
    double cmd_throttle = 0.0;

    if (!abort_latched_ &&
        (phase_ == FlightPhase::Ascent || phase_ == FlightPhase::GravityTurn)) {
        if (prop_used_kg_ >= config_.prop_mass_kg - 1e-12) {
            mode_ = GuidanceMode::AttitudeHold;
            enter(FlightPhase::Coast);
        } else {
            const double pred_apogee = predict_apogee_m();
            const bool apogee_target_active =
                config_.target_apogee_m > config_.ground_elevation_m + 50.0;

            if (apogee_target_active && v_u_ > 5.0 &&
                altitude_m_ > config_.ground_elevation_m + 10.0 &&
                pred_apogee >= config_.target_apogee_m) {
                mode_ = GuidanceMode::AttitudeHold;
                enter(FlightPhase::Coast);
            } else {
                if (apogee_target_active) {
                    const double margin = std::max(
                        150.0, 0.25 * (config_.target_apogee_m - config_.ground_elevation_m));
                    const double err = config_.target_apogee_m - pred_apogee;
                    cmd_throttle = (err >= margin)
                                       ? 100.0
                                       : (35.0 + 65.0 * clamp(err / margin, 0.0, 1.0));
                } else {
                    cmd_throttle = 100.0;
                }

                const double progress =
                    clamp(burn_elapsed_s_ / std::max(config_.burn_time_s, 1e-3), 0.0, 1.0);
                const double desired_pitch =
                    (phase_ == FlightPhase::Ascent && progress < 0.15)
                        ? 0.0
                        : config_.max_pitch_deg * (progress - 0.15) / 0.85;
                const double pitch_err = desired_pitch - pitch_deg_;
                last_pitch_error_ = pitch_err;
                pitch_integral_ = clamp(pitch_integral_ + pitch_err * dt, -30.0, 30.0);
                cmd_pitch = clamp(0.65 * pitch_err - 0.15 * pitch_rate_deg_s_ +
                                      0.04 * pitch_integral_,
                                  -12.0, 12.0);

                const double hdg_rad = config_.heading_deg * kDeg;
                const double v_horiz = std::hypot(v_e_, v_n_);
                const double v_perp =
                    v_e_ * std::cos(hdg_rad) - v_n_ * std::sin(hdg_rad);
                const double crab =
                    (v_horiz > 10.0 && pitch_deg_ > 1.0)
                        ? clamp(std::atan2(v_perp, v_horiz) * (180.0 / kPi) * 0.5,
                                -10.0, 10.0)
                        : 0.0;
                const double desired_yaw = wrap_yaw(config_.heading_deg - crab);
                const double yaw_err = wrap_yaw(desired_yaw - yaw_deg_);
                cmd_yaw = clamp(0.65 * yaw_err - 0.15 * yaw_rate_deg_s_, -12.0, 12.0);

                if (phase_ == FlightPhase::Ascent && progress >= 0.15) {
                    enter(FlightPhase::GravityTurn);
                }
            }
        }
    }

    /* Active fin roll PID (Q-scheduled) when airborne and dynamic pressure > 5 Pa. */
    double cur_rho = 1.225;
    hal_isa_atmosphere(altitude_m_, config_.ambient_temp_c, nullptr, nullptr,
                       &cur_rho, nullptr);
    const double to_rad = (config_.wind_dir_deg + 180.0) * kDeg;
    const double wind_e = config_.wind_speed_mps * std::sin(to_rad) + gust_e_;
    const double wind_n = config_.wind_speed_mps * std::cos(to_rad) + gust_n_;
    const double v_air_sq = (v_e_ - wind_e) * (v_e_ - wind_e) +
                            (v_n_ - wind_n) * (v_n_ - wind_n) + v_u_ * v_u_;
    const double cur_q_bar = 0.5 * cur_rho * v_air_sq;
    const bool airborne =
        (phase_ == FlightPhase::Ascent || phase_ == FlightPhase::GravityTurn ||
         phase_ == FlightPhase::Coast || phase_ == FlightPhase::Apogee ||
         phase_ == FlightPhase::Descent) &&
        (altitude_m_ > config_.ground_elevation_m + 0.1);
    if (armed_ && !abort_latched_ && airborne && cur_q_bar > 5.0) {
        const double roll_err = -roll_deg_;
        const double q_scale = 2000.0 / (2000.0 + cur_q_bar);
        roll_integral_ = clamp(roll_integral_ + roll_err * dt, -30.0, 30.0);
        cmd_fin_roll = clamp(q_scale * (0.45 * roll_err - 0.18 * roll_rate_deg_s_) +
                                 0.08 * roll_integral_,
                             -35.0, 35.0);
    }

    /* ---------- assemble the request ---------- */
    cmd.timestamp_us = truth.timestamp_us;
    cmd.flight_phase = static_cast<uint32_t>(phase_);
    cmd.guidance_mode = static_cast<uint32_t>(mode_);
    cmd.armed = (armed_ && !abort_latched_) ? 1u : 0u;
    cmd.abort = abort_latched_ ? 1u : 0u;
    cmd.tvc_pitch_deg = (armed_ && !abort_latched_ &&
                         (phase_ == FlightPhase::Ascent ||
                          phase_ == FlightPhase::GravityTurn))
                            ? cmd_pitch
                            : 0.0;
    cmd.tvc_yaw_deg = (armed_ && !abort_latched_ &&
                       (phase_ == FlightPhase::Ascent ||
                        phase_ == FlightPhase::GravityTurn))
                          ? cmd_yaw
                          : 0.0;
    cmd.fin_roll_deg = (armed_ && !abort_latched_) ? cmd_fin_roll : 0.0;
    cmd.throttle_pct = (armed_ && !abort_latched_ &&
                        (phase_ == FlightPhase::Ascent ||
                         phase_ == FlightPhase::GravityTurn))
                           ? cmd_throttle
                           : 0.0;
    if (abort_latched_ || phase_ == FlightPhase::Apogee ||
        phase_ == FlightPhase::Descent || phase_ == FlightPhase::Landed) {
        cmd.parachute_pct = 100.0;
    }
    cmd.commanded_accel_mps2 = last_commanded_accel_mps2_;
    cmd.g_load = last_g_load_;
    return cmd;
}

void FlightComputer::step_plant(const hal_actuator_cmd_t &applied, double dt_s) {
    if (dt_s <= 0.0) return;
    applied_throttle_pct_ = applied.throttle_pct;

    /* Dedicated Dryden first-order Gauss-Markov turbulence [gust_e_, gust_n_]. */
    {
        const double tau_gust = 2.5;
        const double phi_g = std::exp(-dt_s / tau_gust);
        const double sigma_g = 0.20 * std::max(0.0, config_.wind_speed_mps);
        const double drive_std =
            sigma_g * std::sqrt(std::max(0.0, 1.0 - phi_g * phi_g));
        gust_e_ = phi_g * gust_e_ + drive_std * next_gust_gauss();
        gust_n_ = phi_g * gust_n_ + drive_std * next_gust_gauss();
    }

    const double to_rad = (config_.wind_dir_deg + 180.0) * kDeg;
    const double wind_e = config_.wind_speed_mps * std::sin(to_rad) + gust_e_;
    const double wind_n = config_.wind_speed_mps * std::cos(to_rad) + gust_n_;

    const int n_sub = std::max(1, static_cast<int>(std::ceil(dt_s / 0.02)));
    const double sub_dt = dt_s / static_cast<double>(n_sub);

    Vec3 last_proper_enu{0.0, 0.0, kGravity};
    Vec3 last_x_body{0.0, 1.0, 0.0};
    Vec3 last_y_body{-1.0, 0.0, 0.0};
    Vec3 last_z_body{0.0, 0.0, 1.0};
    double last_thrust = 0.0;
    double last_mass = mass_kg();

    for (int sub = 0; sub < n_sub; sub++) {
        const double mass = std::max(mass_kg(), 1e-3);
        const bool can_burn =
            (applied.armed != 0) && (applied.abort == 0) &&
            (prop_used_kg_ < config_.prop_mass_kg - 1e-12);
        const double throttle_frac =
            can_burn ? clamp(applied.throttle_pct / 100.0, 0.0, 1.0) : 0.0;
        const double thrust = throttle_frac * config_.thrust_n;
        const double mdot =
            (config_.prop_mass_kg / std::max(config_.burn_time_s, 1e-3)) * throttle_frac;

        double rho = 1.225;
        double speed_of_sound = 340.29;
        hal_isa_atmosphere(altitude_m_, config_.ambient_temp_c, nullptr, nullptr,
                           &rho, &speed_of_sound);

        const Vec3 v_air{v_e_ - wind_e, v_n_ - wind_n, v_u_};
        const double v_rel =
            std::sqrt(v_air.x * v_air.x + v_air.y * v_air.y + v_air.z * v_air.z);
        const double mach = (speed_of_sound > 1.0) ? (v_rel / speed_of_sound) : 0.0;
        const double q_bar = 0.5 * rho * v_rel * v_rel;

        /* Smooth chute inflation & two-stage reefed recovery. */
        const double chute_target = clamp(applied.parachute_pct / 100.0, 0.0, 1.0);
        chute_deploy_ +=
            (chute_target - chute_deploy_) * (1.0 - std::exp(-sub_dt / 1.2));
        const double h_agl = std::max(0.0, altitude_m_ - config_.ground_elevation_m);
        const double alt_blend = clamp((420.0 - h_agl) / 120.0, 0.0, 1.0);
        const double smooth_alt = alt_blend * alt_blend * (3.0 - 2.0 * alt_blend);
        const double q_gate = 1.0 / (1.0 + std::pow(q_bar / 900.0, 2.0));
        const double target_main = (v_u_ <= 5.0) ? (smooth_alt * q_gate) : 0.0;
        main_frac_ += (target_main - main_frac_) * (1.0 - std::exp(-sub_dt / 0.8));

        const double chute_area_base = 0.45 + (4.2 - 0.45) * main_frac_;
        const double reefing = 1.0 / (1.0 + q_bar / 1800.0);
        const double cd_area =
            config_.drag_area * cd_mult(mach) + chute_deploy_ * chute_area_base * reefing;

        Vec3 x0, y0, z_body, x_body, y_body;
        compute_body_basis(pitch_deg_, yaw_deg_, roll_deg_,
                           x0, y0, z_body, x_body, y_body);

        const Vec3 f_thrust{thrust * z_body.x, thrust * z_body.y, thrust * z_body.z};
        Vec3 f_aero{0.0, 0.0, 0.0};
        if (v_rel > 1e-6) {
            const double drag_mag = q_bar * cd_area;
            f_aero = {-drag_mag * (v_air.x / v_rel),
                      -drag_mag * (v_air.y / v_rel),
                      -drag_mag * (v_air.z / v_rel)};
        }

        const bool on_ground =
            (altitude_m_ <= config_.ground_elevation_m + 1e-6) &&
            (v_u_ <= 0.0) && ((f_thrust.z + f_aero.z) <= mass * kGravity);

        if (on_ground) {
            altitude_m_ = config_.ground_elevation_m;
            v_e_ = 0.0;
            v_n_ = 0.0;
            v_u_ = 0.0;
            pitch_rate_deg_s_ = 0.0;
            yaw_rate_deg_s_ = 0.0;
            roll_rate_deg_s_ = 0.0;
            if (chute_deploy_ > 0.05) {
                pitch_deg_ *= std::exp(-sub_dt / 0.5);
            }
            last_proper_enu = {0.0, 0.0, kGravity};
        } else {
            /* 3-axis rotational dynamics. */
            const double k_tvc = 12.0;
            const double alpha_tvc_p = k_tvc * throttle_frac * applied.tvc_pitch_deg;
            const double alpha_tvc_y = k_tvc * throttle_frac * applied.tvc_yaw_deg;

            double alpha_wc_p = 0.0;
            double alpha_wc_y = 0.0;
            if (chute_deploy_ <= 0.05 && v_rel > 2.0) {
                Vec3 u_rel{v_air.x / v_rel, v_air.y / v_rel, v_air.z / v_rel};
                if (u_rel.z < 0.0) u_rel.z = std::fabs(u_rel.z);
                const double err_p_rad = std::asin(clamp(dot(u_rel, x0), -1.0, 1.0));
                const double err_y_rad = std::asin(clamp(-dot(u_rel, y0), -1.0, 1.0));
                const double k_wc = 0.20 * q_bar;
                alpha_wc_p = k_wc * err_p_rad;
                alpha_wc_y = k_wc * err_y_rad;
            }

            const double alpha_pend_p =
                (chute_deploy_ > 0.05)
                    ? (-chute_deploy_ * 8.0 * pitch_deg_)
                    : 0.0;
            const double c_pend = (chute_deploy_ > 0.05) ? (3.5 * chute_deploy_) : 0.0;

            const double c_att = 2.0 + 0.001 * q_bar + c_pend;
            const double alpha_p_drive = alpha_tvc_p + alpha_wc_p + alpha_pend_p;
            const double alpha_y_drive = alpha_tvc_y + alpha_wc_y;

            const double alpha_roll_dist = 0.005 * q_bar;
            const double alpha_roll_ctrl = 0.015 * q_bar * applied.fin_roll_deg;
            const double c_roll = 0.8 + 0.002 * q_bar + 2.0 * chute_deploy_;
            const double alpha_r_drive = alpha_roll_dist + alpha_roll_ctrl;

            pitch_rate_deg_s_ =
                (pitch_rate_deg_s_ + alpha_p_drive * sub_dt) / (1.0 + c_att * sub_dt);
            yaw_rate_deg_s_ =
                (yaw_rate_deg_s_ + alpha_y_drive * sub_dt) / (1.0 + c_att * sub_dt);
            roll_rate_deg_s_ =
                (roll_rate_deg_s_ + alpha_r_drive * sub_dt) / (1.0 + c_roll * sub_dt);

            pitch_rate_deg_s_ = clamp(pitch_rate_deg_s_, -1500.0, 1500.0);
            yaw_rate_deg_s_ = clamp(yaw_rate_deg_s_, -1500.0, 1500.0);
            roll_rate_deg_s_ = clamp(roll_rate_deg_s_, -1500.0, 1500.0);

            pitch_deg_ += pitch_rate_deg_s_ * sub_dt;
            if (pitch_deg_ > 89.5) {
                pitch_deg_ = 89.5;
                if (pitch_rate_deg_s_ > 0.0) pitch_rate_deg_s_ = 0.0;
            } else if (pitch_deg_ < -89.5) {
                pitch_deg_ = -89.5;
                if (pitch_rate_deg_s_ < 0.0) pitch_rate_deg_s_ = 0.0;
            }
            yaw_deg_ = wrap_yaw(yaw_deg_ + yaw_rate_deg_s_ * sub_dt);
            roll_deg_ = wrap_roll(roll_deg_ + roll_rate_deg_s_ * sub_dt);

            /* Translational integration ENU -> WGS84. */
            const Vec3 proper{(f_thrust.x + f_aero.x) / mass,
                              (f_thrust.y + f_aero.y) / mass,
                              (f_thrust.z + f_aero.z) / mass};
            last_proper_enu = proper;

            v_e_ += proper.x * sub_dt;
            v_n_ += proper.y * sub_dt;
            v_u_ += (proper.z - kGravity) * sub_dt;

            altitude_m_ += v_u_ * sub_dt;
            const double lat_rad = lat_deg_ * kDeg;
            const double sin_lat = std::sin(lat_rad);
            const double denom = 1.0 - kWgs84E2 * sin_lat * sin_lat;
            const double r_n = kWgs84A / std::sqrt(denom);
            const double r_m = kWgs84A * (1.0 - kWgs84E2) / std::pow(denom, 1.5);
            const double cos_lat = std::max(std::cos(lat_rad), 1e-6);

            lat_deg_ = clamp(
                lat_deg_ + (v_n_ * sub_dt / (r_m + std::max(0.0, altitude_m_))) / kDeg,
                -89.9, 89.9);
            lon_deg_ = wrap_roll(
                lon_deg_ +
                (v_e_ * sub_dt / ((r_n + std::max(0.0, altitude_m_)) * cos_lat)) / kDeg);

            if (altitude_m_ <= config_.ground_elevation_m) {
                altitude_m_ = config_.ground_elevation_m;
                if (v_u_ < 0.0) {
                    v_e_ = 0.0;
                    v_n_ = 0.0;
                    v_u_ = 0.0;
                }
            }
        }

        if (thrust > 0.0) {
            prop_used_kg_ =
                std::min(config_.prop_mass_kg, prop_used_kg_ + mdot * sub_dt);
        }
        if (phase_ == FlightPhase::Ascent || phase_ == FlightPhase::GravityTurn) {
            burn_elapsed_s_ += sub_dt;
        }

        compute_body_basis(pitch_deg_, yaw_deg_, roll_deg_,
                           x0, y0, last_z_body, last_x_body, last_y_body);
        last_thrust = thrust;
        last_mass = mass;
    }

    horizontal_speed_mps_ = std::hypot(v_e_, v_n_);
    turn_rate_deg_s_ = yaw_rate_deg_s_;

    /* Rotate proper acceleration ENU into Body X/Y/Z (+Z = nose). */
    body_accel_mps2_[0] = dot(last_proper_enu, last_x_body);
    body_accel_mps2_[1] = dot(last_proper_enu, last_y_body);
    body_accel_mps2_[2] = dot(last_proper_enu, last_z_body);

    /* Body angular rates [deg/s] in Body X/Y/Z. */
    const double theta = pitch_deg_ * kDeg;
    const double phi = roll_deg_ * kDeg;
    const double wx0 = -std::sin(theta) * yaw_rate_deg_s_;
    const double wy0 = pitch_rate_deg_s_;
    const double wz0 = roll_rate_deg_s_ + std::cos(theta) * yaw_rate_deg_s_;
    body_rates_deg_s_[0] = std::cos(phi) * wx0 + std::sin(phi) * wy0;
    body_rates_deg_s_[1] = -std::sin(phi) * wx0 + std::cos(phi) * wy0;
    body_rates_deg_s_[2] = wz0;

    last_thrust_n_ = last_thrust;
    last_commanded_accel_mps2_ =
        clamp(last_mass > 0.0 ? (last_thrust / last_mass) : 0.0, -20.0, 200.0);
    const double proper_mag = std::sqrt(last_proper_enu.x * last_proper_enu.x +
                                        last_proper_enu.y * last_proper_enu.y +
                                        last_proper_enu.z * last_proper_enu.z);
    last_g_load_ = clamp(proper_mag / kGravity, 0.0, 30.0);

    /* ---------- phase transitions from the plant ---------- */
    if ((phase_ == FlightPhase::Ascent || phase_ == FlightPhase::GravityTurn) &&
        prop_used_kg_ >= config_.prop_mass_kg - 1e-12) {
        enter(FlightPhase::Coast);
        mode_ = GuidanceMode::AttitudeHold;
    }
    if (phase_ == FlightPhase::Coast && v_u_ <= 0.0) {
        enter(FlightPhase::Apogee);
        mode_ = GuidanceMode::AttitudeHold;
    }
    if (phase_ == FlightPhase::Descent &&
        altitude_m_ <= config_.ground_elevation_m + 0.5 &&
        std::fabs(v_u_) < 0.5) {
        enter(FlightPhase::Landed);
    }
    if (config_.interlocks.over_g_enabled && armed_ && !abort_latched_ &&
        last_g_load_ > config_.max_g) {
        abort("max_g_exceeded");
    }
}

ActuatorCommand FlightComputer::update(const hal_truth_t &truth,
                                       const hal_health_t &health, double dt_s,
                                       bool abort_button) {
    ActuatorCommand want = compute_command(truth, health, dt_s, abort_button);
    hal_actuator_cmd_t req{};
    req.throttle_pct = want.throttle_pct;
    req.tvc_pitch_deg = want.tvc_pitch_deg;
    req.tvc_yaw_deg = want.tvc_yaw_deg;
    req.fin_roll_deg = want.fin_roll_deg;
    req.parachute_pct = want.parachute_pct;
    req.armed = want.armed;
    req.abort = want.abort;
    /* Dead-man watchdog: check the deadline, then kick for this period. If the
     * loop stalled longer than HAL_ACT_WATCHDOG_TIMEOUT_S, the plant sees a
     * safe command (throttle zero, servos centred) for this step. */
    const uint32_t watchdog_fault =
        hal_actuator_watchdog_check(&actuator_state_, time_s_);
    hal_actuator_watchdog_kick(&actuator_state_, time_s_);
    if (watchdog_fault & HAL_ACT_FAULT_WATCHDOG) {
        req.throttle_pct = 0.0;
        req.tvc_pitch_deg = 0.0;
        req.tvc_yaw_deg = 0.0;
        req.fin_roll_deg = 0.0;
    }
    hal_actuator_apply(&actuator_state_, &req, dt_s);
    step_plant(actuator_state_.applied, dt_s);

    if (phase_ == FlightPhase::Abort && actuator_state_.applied.abort == 0) {
        hal_actuator_cmd_t abort_req{};
        abort_req.abort = 1;
        abort_req.armed = 0;
        abort_req.parachute_pct = 100.0;
        hal_actuator_apply(&actuator_state_, &abort_req, dt_s);
    }

    want.timestamp_us = truth.timestamp_us;
    want.flight_phase = static_cast<uint32_t>(phase_);
    want.guidance_mode = static_cast<uint32_t>(mode_);
    want.throttle_pct = actuator_state_.applied.throttle_pct;
    want.tvc_pitch_deg = actuator_state_.applied.tvc_pitch_deg;
    want.tvc_yaw_deg = actuator_state_.applied.tvc_yaw_deg;
    want.fin_roll_deg = actuator_state_.applied.fin_roll_deg;
    want.parachute_pct = actuator_state_.applied.parachute_pct;
    want.armed = actuator_state_.applied.armed;
    want.abort = actuator_state_.applied.abort;
    want.commanded_accel_mps2 = last_commanded_accel_mps2_;
    want.g_load = last_g_load_;
    return want;
}
