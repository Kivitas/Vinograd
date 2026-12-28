/* engine.cpp - simulated time, events, lifecycle, twin and orchestration.
 *
 * Design notes:
 *  - SimClock owns time. Nothing else increments a timestamp, so
 *    monotonicity is a property of one 20-line class and can be tested.
 *  - EventEngine owns *fault scheduling*; the sensor layer owns the
 *    physical effect. This keeps "why did this record look odd?"
 *    answerable from data alone (fault window + bitmask).
 *  - ComponentRegistry maps faults onto subsystem lifecycle states, so
 *    a debrief can say which subsystem degraded, not just "telemetry
 *    was weird at record 412".
 *  - Simulation owns boot order: calibration -> boot diagnostics ->
 *    nominal. A failed boot still produces records marked FAULT, which
 *    is the honest behaviour for a demonstrator.
 */
#include "sim_engine.hpp"

#include "actuators.h"

#include <algorithm>
#include <cmath>
#include <cstring>
#include <sstream>

namespace {
constexpr double kPi = 3.14159265358979323846;

double wrap_degrees(double deg) {
    while (deg >= 180.0) deg -= 360.0;
    while (deg < -180.0) deg += 360.0;
    return deg;
}
}  // namespace

/* ---------------- clock ---------------- */
SimClock::SimClock(uint64_t base_us, uint64_t step_us, uint64_t accelerate)
    : now_us_(base_us), last_us_(base_us - 1), step_us_(step_us ? step_us : 1),
      accelerate_(accelerate ? accelerate : 1) {}

double SimClock::dt_s() const {
    return static_cast<double>(step_us_) * static_cast<double>(accelerate_) / 1e6;
}

void SimClock::tick() {
    last_us_ = now_us_;
    now_us_ += step_us_ * accelerate_;
    seq_++;
}

/* ---------------- events ---------------- */
const char *lifecycle_name(Lifecycle s) {
    switch (s) {
        case Lifecycle::kBoot: return "boot";
        case Lifecycle::kActive: return "active";
        case Lifecycle::kWarning: return "warning";
        case Lifecycle::kFailed: return "failed";
        case Lifecycle::kRecovered: return "recovered";
    }
    return "unknown";
}

const char *state_name(uint32_t hal_state) {
    switch (hal_state) {
        case HAL_STATE_BOOT: return "BOOT";
        case HAL_STATE_NOMINAL: return "NOMINAL";
        case HAL_STATE_DEGRADED: return "DEGRADED";
        case HAL_STATE_SAFE: return "SAFE";
        case HAL_STATE_FAULT: return "FAULT";
        case HAL_STATE_RECOVERY: return "RECOVERY";
        default: return "UNKNOWN";
    }
}

void EventEngine::add_window(const FaultWindow &w) { windows_.push_back(w); }

uint32_t EventEngine::active_mask(uint64_t seq) const {
    uint32_t mask = 0;
    for (const auto &w : windows_) {
        if (seq < w.start_seq) continue;
        if (!w.open_ended && seq >= w.end_seq) continue;
        mask |= w.mask;
    }
    return mask;
}

bool EventEngine::starts_at(uint64_t seq) const {
    for (const auto &w : windows_)
        if (w.start_seq == seq) return true;
    return false;
}

void EventEngine::note(uint64_t seq, const std::string &kind,
                       const std::string &detail) {
    log_.push_back(Event{seq, kind, detail});
}

/* ---------------- components ---------------- */
ComponentRegistry::ComponentRegistry() {
    for (const char *name : {"gnss", "imu", "magnetometer", "environment",
                             "power", "memory", "watchdog", "comms"}) {
        items_.push_back(Component{name, Lifecycle::kBoot, 0});
    }
}

ComponentRegistry::Component *ComponentRegistry::find(const std::string &n) {
    for (auto &c : items_)
        if (c.name == n) return &c;
    return nullptr;
}

void ComponentRegistry::set(const std::string &name, Lifecycle s, uint64_t seq) {
    (void)seq;
    Component *c = find(name);
    if (!c) return;
    if (c->state != s) { c->state = s; c->transitions++; }
}

Lifecycle ComponentRegistry::get(const std::string &name) const {
    for (const auto &c : items_)
        if (c.name == name) return c.state;
    return Lifecycle::kFailed;
}

std::string ComponentRegistry::to_json() const {
    std::ostringstream ss;
    ss << "{";
    bool first = true;
    for (const auto &c : items_) {
        if (!first) ss << ",";
        first = false;
        ss << "\"" << c.name << "\":{\"state\":\"" << lifecycle_name(c.state)
           << "\",\"transitions\":" << c.transitions << "}";
    }
    ss << "}";
    return ss.str();
}

/* ---------------- twin ---------------- */
DigitalTwin::DigitalTwin(const Scenario &s)
    : s_(s), lat_(s.start_lat_deg), lon_(s.start_lon_deg),
      alt_(s.start_altitude_m), heading_(s.heading_deg) {}

hal_truth_t DigitalTwin::step(double dt_s, uint64_t timestamp_us) {
    const double hdg_rad = heading_ * (kPi / 180.0);
    const double dist = s_.speed_mps * dt_s;
    const double dlat = (dist * std::cos(hdg_rad)) / 111320.0;
    const double coslat = std::cos(lat_ * (kPi / 180.0));
    const double dlon = (dist * std::sin(hdg_rad)) / (111320.0 * std::max(coslat, 1e-6));
    lat_ += dlat;
    lon_ = wrap_degrees(lon_ + dlon);
    if (lat_ > 89.9) lat_ = 89.9;
    if (lat_ < -89.9) lat_ = -89.9;
    alt_ += s_.vertical_speed_mps * dt_s;
    if (alt_ < 0.0) alt_ = 0.0;
    heading_ = wrap_degrees(heading_ + s_.turn_rate_deg_s * dt_s);

    hal_truth_t t{};
    t.lat_deg = lat_;
    t.lon_deg = lon_;
    t.altitude_m = alt_;
    t.heading_deg = heading_;
    t.speed_mps = s_.speed_mps;
    t.vertical_speed_mps = s_.vertical_speed_mps;
    t.turn_rate_deg_s = s_.turn_rate_deg_s;
    t.ambient_temp_c = s_.ambient_temp_c;
    t.humidity_pct = s_.humidity_pct;
    t.timestamp_us = timestamp_us;
    t.satellites = s_.satellites;
    t.load_pct = s_.load_pct;
    /* HDOP breathes slowly so position uncertainty is visible and
     * testable rather than a constant column. */
    t.gnss_hdop = s_.gnss_hdop *
                  (1.0 + 0.05 * std::sin(static_cast<double>(timestamp_us % 6283185) / 1e6));
    return t;
}

/* ---------------- simulation ---------------- */
Simulation::Simulation(const Scenario &s, bool arm_switch)
    : s_(s),
      clock_(s.timestamp_base_us, s.step_us, s.accelerate),
      twin_(s),
      total_steps_(s.duration_us / s.step_us) {
    hal_default_calibration(&cal_);
    hal_init(s.seed);

    const int boot_failures = hal_boot_diagnostics(&cal_, &health_, s.ambient_temp_c);
    health_.recharge_watts = s.recharge_watts;

    /* The guidance experiment is opt-in per scenario. Constructing it is
     * not arming: the full interlock policy is the only profile, so arming
     * still needs the simulated ARM switch and nominal health. */
    hal_actuator_init(&actuator_state_);
    if (s.guidance_enabled) {
        GuidanceConfig gc;
        gc.enabled = true;
        gc.interlocks = InterlockPolicy::full();
        gc.dry_mass_kg = s.dry_mass_kg;
        gc.prop_mass_kg = s.prop_mass_kg;
        gc.thrust_n = s.thrust_n;
        gc.burn_time_s = s.burn_time_s;
        gc.drag_area = s.drag_area;
        gc.target_apogee_m = s.target_apogee_m;
        gc.geofence_radius_m = s.geofence_radius_m;
        gc.max_g = s.max_g;
        gc.max_pitch_deg = s.max_pitch_deg;
        gc.start_lat_deg = s.start_lat_deg;
        gc.start_lon_deg = s.start_lon_deg;
        gc.ground_elevation_m = s.ground_elevation_m;
        gc.heading_deg = s.heading_deg;
        gc.wind_speed_mps = s.wind_speed_mps;
        gc.wind_dir_deg = s.wind_dir_deg;
        gc.ambient_temp_c = s.ambient_temp_c;
        gc.seed = s.seed;
        flight_computer_.emplace(gc, arm_switch);
    }
    boot_done_ = true;
    events_.note(0, "boot", boot_failures == 0 ? "boot_ok" : "boot_failed");
    for (const char *n : {"gnss", "imu", "magnetometer", "environment", "power",
                          "memory", "watchdog", "comms"}) {
        components_.set(n, boot_failures == 0 ? Lifecycle::kActive : Lifecycle::kFailed, 0);
    }
    if (boot_failures != 0) {
        // A failed self-test is visible, never smoothed over.
        health_.state = HAL_STATE_FAULT;
    }
    if (s.fault_mask != 0) {
        FaultWindow w;
        w.start_seq = static_cast<uint64_t>(s.fault_start_seq);
        w.end_seq = static_cast<uint64_t>(s.fault_end_seq);
        w.open_ended = false;
        w.mask = s.fault_mask;
        events_.add_window(w);
        events_.note(w.start_seq, "fault_window",
                     "mask=" + std::to_string(s.fault_mask) + " end=" +
                         std::to_string(w.end_seq));
    }
}

void Simulation::set_arm_switch(bool on) {
    if (flight_computer_) {
        flight_computer_->set_arm_switch(on);
    }
}

bool Simulation::step(hal_reading_t &out) {
    const uint64_t seq = clock_.seq();
    if (seq >= total_steps_) return false;

    const uint32_t mask = events_.active_mask(seq);
    hal_health_step(&health_, clock_.dt_s(), s_.load_pct, mask);
    hal_watchdog_kick(&health_);

    hal_truth_t truth{};
    if (flight_computer_) {
        truth.lat_deg = flight_computer_->lat_deg();
        truth.lon_deg = flight_computer_->lon_deg();
        truth.altitude_m = flight_computer_->altitude_m();
        truth.heading_deg = flight_computer_->heading_deg();
        truth.speed_mps = flight_computer_->horizontal_speed_mps();
        truth.vertical_speed_mps = flight_computer_->vertical_speed_mps();
        truth.turn_rate_deg_s = flight_computer_->turn_rate_deg_s();
        truth.pitch_deg = flight_computer_->attitude_pitch_deg();
        truth.roll_deg = flight_computer_->attitude_roll_deg();
        truth.thrust_n = flight_computer_->thrust_n();
        truth.mass_kg = flight_computer_->mass_kg();
        truth.ambient_temp_c = s_.ambient_temp_c;
        truth.humidity_pct = s_.humidity_pct;
        truth.timestamp_us = clock_.now_us();
        truth.satellites = s_.satellites;
        truth.load_pct = s_.load_pct;
        truth.gnss_hdop =
            s_.gnss_hdop *
            (1.0 + 0.05 * std::sin(static_cast<double>(clock_.now_us() % 6283185) / 1e6));
        truth.ground_elevation_m = s_.ground_elevation_m;
        truth.wind_speed_mps = s_.wind_speed_mps;

        const ActuatorCommand want = flight_computer_->compute_command(
            truth, health_, clock_.dt_s(), abort_requested_);

        hal_actuator_cmd_t req{};
        req.throttle_pct = want.throttle_pct;
        req.tvc_pitch_deg = want.tvc_pitch_deg;
        req.tvc_yaw_deg = want.tvc_yaw_deg;
        req.fin_roll_deg = want.fin_roll_deg;
        req.parachute_pct = want.parachute_pct;
        req.armed = want.armed;
        req.abort = want.abort;
        /* Dead-man watchdog: the control loop checks and kicks every period.
         * If a period overran HAL_ACT_WATCHDOG_TIMEOUT_S, this step stays safe
         * and reports HAL_ACT_FAULT_WATCHDOG before the next kick re-arms it. */
        const double now_s = flight_computer_->time_s();
        const uint32_t watchdog_fault =
            hal_actuator_watchdog_check(&actuator_state_, now_s);
        hal_actuator_watchdog_kick(&actuator_state_, now_s);
        if (watchdog_fault & HAL_ACT_FAULT_WATCHDOG) {
            req.throttle_pct = 0.0;
            req.tvc_pitch_deg = 0.0;
            req.tvc_yaw_deg = 0.0;
            req.fin_roll_deg = 0.0;
        }
        uint32_t act_faults =
            watchdog_fault | hal_actuator_apply(&actuator_state_, &req, clock_.dt_s());

        flight_computer_->step_plant(actuator_state_.applied, clock_.dt_s());

        if (flight_computer_->phase() == FlightPhase::Abort &&
            actuator_state_.applied.abort == 0) {
            hal_actuator_cmd_t abort_req{};
            abort_req.abort = 1;
            abort_req.armed = 0;
            abort_req.parachute_pct = 100.0;
            act_faults |= hal_actuator_apply(&actuator_state_, &abort_req, clock_.dt_s());
        }

        /* Log the APPLIED command: what the vehicle actually did after
         * interlocks, slew limits and clamping. `act_faults` explains any
         * difference from the request. */
        actuator_out_ = want;
        actuator_out_.timestamp_us = truth.timestamp_us;
        actuator_out_.flight_phase = static_cast<uint32_t>(flight_computer_->phase());
        actuator_out_.guidance_mode = static_cast<uint32_t>(flight_computer_->mode());
        actuator_out_.throttle_pct = actuator_state_.applied.throttle_pct;
        actuator_out_.tvc_pitch_deg = actuator_state_.applied.tvc_pitch_deg;
        actuator_out_.tvc_yaw_deg = actuator_state_.applied.tvc_yaw_deg;
        actuator_out_.fin_roll_deg = actuator_state_.applied.fin_roll_deg;
        actuator_out_.parachute_pct = actuator_state_.applied.parachute_pct;
        actuator_out_.armed = actuator_state_.applied.armed;
        actuator_out_.abort = actuator_state_.applied.abort;
        actuator_out_.commanded_accel_mps2 = flight_computer_->last_commanded_accel_mps2();
        actuator_out_.g_load = flight_computer_->last_g_load();

        if (act_faults != 0 && act_faults != HAL_ACT_FAULT_SLEW_LIMIT) {
            events_.note(seq, "actuator", "faults=" + std::to_string(act_faults));
        }
        if (flight_computer_->phase() != last_phase_) {
            events_.note(seq, "flight_phase",
                         flight_phase_name(flight_computer_->phase()));
            last_phase_ = flight_computer_->phase();
        }
        if (!abort_logged_ && !flight_computer_->abort_reason().empty()) {
            events_.note(seq, "abort", flight_computer_->abort_reason());
            abort_logged_ = true;
        }

        /* Close the loop: post-step plant state becomes the simulated truth. */
        truth.lat_deg = flight_computer_->lat_deg();
        truth.lon_deg = flight_computer_->lon_deg();
        truth.altitude_m = flight_computer_->altitude_m();
        truth.heading_deg = flight_computer_->heading_deg();
        truth.speed_mps = flight_computer_->horizontal_speed_mps();
        truth.vertical_speed_mps = flight_computer_->vertical_speed_mps();
        truth.turn_rate_deg_s = flight_computer_->turn_rate_deg_s();
        truth.pitch_deg = flight_computer_->attitude_pitch_deg();
        truth.roll_deg = flight_computer_->attitude_roll_deg();
        truth.thrust_n = flight_computer_->thrust_n();
        truth.mass_kg = flight_computer_->mass_kg();
        truth.has_body_dynamics = 1;
        const auto &ba = flight_computer_->body_accel_mps2();
        const auto &br = flight_computer_->body_rates_deg_s();
        for (int i = 0; i < 3; i++) {
            truth.body_accel_mps2[i] = ba[i];
            truth.body_rates_deg_s[i] = br[i];
        }
    } else {
        truth = twin_.step(clock_.dt_s(), clock_.now_us());
        truth.ground_elevation_m = s_.ground_elevation_m;
        truth.wind_speed_mps = s_.wind_speed_mps;
    }

    hal_read(&truth, &cal_, &health_, mask, &out);

    /* Lifecycle bookkeeping: one transition per window entry/exit. */
    if (mask != 0 && events_.starts_at(seq)) {
        components_.set("gnss", (mask & (HAL_FAULT_GNSS_OUTAGE | HAL_FAULT_GNSS_JUMP))
                                    ? Lifecycle::kFailed : Lifecycle::kActive, seq);
        components_.set("imu", (mask & (HAL_FAULT_ACCEL_BIAS | HAL_FAULT_GYRO_STUCK |
                                        HAL_FAULT_CORRUPT_NAN))
                                   ? Lifecycle::kFailed : Lifecycle::kActive, seq);
        components_.set("environment", (mask & (HAL_FAULT_TEMP_SPIKE |
                                                HAL_FAULT_VIBRATION_HIGH))
                                           ? Lifecycle::kWarning : Lifecycle::kActive, seq);
        components_.set("power", (mask & HAL_FAULT_BUS_UNDERVOLT) ? Lifecycle::kFailed
                                                                  : Lifecycle::kActive, seq);
        events_.note(seq, "lifecycle", "fault_window_entered");
    }
    if (mask == 0 && events_.starts_at(seq) == false && seq > 0 &&
        events_.active_mask(seq - 1) != 0 && out.sys_state != HAL_STATE_FAULT) {
        components_.set("gnss", Lifecycle::kRecovered, seq);
        components_.set("imu", Lifecycle::kRecovered, seq);
        components_.set("environment", Lifecycle::kRecovered, seq);
        components_.set("power", Lifecycle::kRecovered, seq);
        events_.note(seq, "recovery", "fault_window_exited");
    }

    clock_.tick();
    return true;
}
