/* sim_engine.hpp - C++ simulation engine / digital twin interfaces.
 *
 * Module split:
 *   SimClock        - deterministic simulated time, no wall clock
 *   DigitalTwin     - kinematic state of the simulated platform
 *   EventEngine     - scheduled fault windows + lifecycle event log
 *   ComponentRegistry - per-subsystem lifecycle state derived from faults
 *   Simulation      - binds clock + twin + sensors + health + events
 *   Recorder        - binary replay snapshots (write/read)
 *
 * No actuator, guidance or control-command type exists in this header.
 */
#pragma once

#include "guidance.hpp"
#include "actuators.h"
#include "hal.h"
#include "actuator_fields.h"
#include "telemetry_fields.h"

#include <array>
#include <cstdint>
#include <optional>
#include <string>
#include <vector>

/* ---------------- scenario ---------------- */
struct Scenario {
    std::string name = "unnamed";
    std::string region = "unclassified";
    uint64_t seed = 1;
    double start_lat_deg = 0.0;
    double start_lon_deg = 0.0;
    double start_altitude_m = 100.0;
    double heading_deg = 0.0;
    double speed_mps = 10.0;
    double vertical_speed_mps = 0.0;
    double turn_rate_deg_s = 0.0;
    double ambient_temp_c = 15.0;
    double humidity_pct = 50.0;
    uint32_t satellites = 10;
    double gnss_hdop = 1.0;
    double load_pct = 45.0;
    double recharge_watts = 10.0;  /* simulated power source */
    uint64_t duration_us = 60000000ull;
    uint64_t step_us = 100000ull;                  /* 100 ms -> 10 Hz */
    uint64_t timestamp_base_us = 1767225600000000ull; /* 2026-01-01Z */
    uint64_t accelerate = 1;   /* simulated seconds advanced per step_us */

    /* Guidance / actuator simulation. Disabled by default: the platform
     * is a telemetry demonstrator unless a scenario explicitly asks for
     * the flight-computer experiment. */
    bool guidance_enabled = false;
    /* Interlock policy (see guidance.hpp). All default to on; a scenario
     * may switch any of them off. There is no separate arming permission. */
    bool interlock_arm_switch = true;
    bool interlock_health = true;
    bool interlock_abort_on_unsafe = true;
    bool interlock_geofence = true;
    bool interlock_over_g = true;
    double dry_mass_kg = 18.0;
    double prop_mass_kg = 6.0;
    double thrust_n = 900.0;
    double burn_time_s = 6.0;
    double drag_area = 0.009;
    double target_apogee_m = 3000.0;
    double geofence_radius_m = 2000.0;
    double max_g = 12.0;
    double max_pitch_deg = 20.0;
    double ground_elevation_m = 0.0;
    double wind_speed_mps = 0.0;
    double wind_dir_deg = 270.0;
    double max_terrain_ele_m = 0.0;
    double nearest_obstacle_dist_m = 0.0;
    double nearest_obstacle_height_m = 0.0;

    uint32_t fault_mask = 0;
    int64_t fault_start_seq = -1;
    int64_t fault_end_seq = -1;
};

bool load_scenario(const std::string &path, Scenario &out, std::string &error);

/* ---------------- clock ---------------- */
class SimClock {
  public:
    SimClock(uint64_t base_us, uint64_t step_us, uint64_t accelerate);
    uint64_t now_us() const { return now_us_; }
    uint64_t seq() const { return seq_; }
    double dt_s() const;          /* simulated seconds per record */
    uint64_t step_us() const { return step_us_; }
    void tick();                  /* advance one record */
    bool monotonic() const { return now_us_ > last_us_; }

  private:
    uint64_t now_us_;
    uint64_t last_us_;
    uint64_t step_us_;
    uint64_t accelerate_;
    uint64_t seq_ = 0;
};

/* ---------------- events ---------------- */
enum class Lifecycle { kBoot, kActive, kWarning, kFailed, kRecovered };

const char *lifecycle_name(Lifecycle s);
const char *state_name(uint32_t hal_state);

struct Event {
    uint64_t seq;
    std::string kind;    /* fault_window, lifecycle, watchdog, recovery */
    std::string detail;
};

struct FaultWindow {
    uint64_t start_seq = 0;
    bool open_ended = false;
    uint64_t end_seq = 0;
    uint32_t mask = 0;
};

class EventEngine {
  public:
    void add_window(const FaultWindow &w);
    /* Fault mask active at seq. Windows are half-open [start, end). */
    uint32_t active_mask(uint64_t seq) const;
    void note(uint64_t seq, const std::string &kind, const std::string &detail);
    const std::vector<Event> &log() const { return log_; }
    /* True when a fault window starts exactly at seq. */
    bool starts_at(uint64_t seq) const;

  private:
    std::vector<FaultWindow> windows_;
    std::vector<Event> log_;
};

class ComponentRegistry {
  public:
    ComponentRegistry();
    void set(const std::string &name, Lifecycle s, uint64_t seq);
    Lifecycle get(const std::string &name) const;
    std::string to_json() const;

  private:
    struct Component {
        std::string name;
        Lifecycle state;
        uint64_t transitions;
    };
    std::vector<Component> items_;
    Component *find(const std::string &name);
};

/* ---------------- twin ---------------- */
class DigitalTwin {
  public:
    explicit DigitalTwin(const Scenario &s);
    hal_truth_t step(double dt_s, uint64_t timestamp_us);

  private:
    Scenario s_;
    double lat_, lon_, alt_, heading_;
};

/* ---------------- recorder (binary replay) ---------------- */
class Recorder {
  public:
    /* Header: magic TSR1, u32 version, u32 header_len, header text. */
    bool open_write(const std::string &path, const std::string &csv_header);
    bool open_read(const std::string &path, std::string &csv_header);
    bool write(uint64_t seq, const hal_reading_t &r);
    bool read(uint64_t &seq, hal_reading_t &r);
    void close();
    ~Recorder();

  private:
    FILE *f_ = nullptr;
    bool writing_ = false;
};

/* ---------------- simulation ---------------- */
class Simulation {
  public:
    /* arm_switch models the physical ARM button. Whether it is required
     * is part of the scenario's interlock policy. */
    explicit Simulation(const Scenario &s, bool arm_switch = false);
    bool step(hal_reading_t &out);      /* false once duration elapsed */
    void set_arm_switch(bool on);
    void request_abort() { abort_requested_ = true; }
    uint64_t total_steps() const { return total_steps_; }
    uint64_t seq() const { return clock_.seq(); }
    const EventEngine &events() const { return events_; }
    const ComponentRegistry &components() const { return components_; }
    const hal_health_t &health() const { return health_; }
    /* Last applied actuator command (post-interlock). Zeroed when the
     * guidance experiment is disabled. */
    const ActuatorCommand &actuator() const { return actuator_out_; }
    bool guidance_active() const { return s_.guidance_enabled; }

  private:
    Scenario s_;
    SimClock clock_;
    DigitalTwin twin_;
    EventEngine events_;
    ComponentRegistry components_;
    hal_calibration_t cal_;
    hal_health_t health_;
    uint64_t total_steps_;
    bool boot_done_ = false;
    bool abort_requested_ = false;
    bool abort_logged_ = false;
    ActuatorCommand actuator_out_{};
    hal_actuator_state_t actuator_state_{};
    std::optional<FlightComputer> flight_computer_;
    FlightPhase last_phase_ = FlightPhase::Pad;
};

/* ---------------- formatting ---------------- */
std::string csv_header();
std::string format_csv_row(uint64_t seq, const hal_reading_t &r);
std::string format_json_row(uint64_t seq, const hal_reading_t &r);
std::string actuator_header();
std::string format_actuator_row(uint64_t seq, const ActuatorCommand &c);

/* Built-in self test: clock, fault windows, formatting, recorder roundtrip. */
int run_selftest();
