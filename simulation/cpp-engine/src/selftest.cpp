/* selftest.cpp - in-binary invariant checks.
 *
 * These run on the target board too (no filesystem assumptions beyond
 * one temp file for the recorder roundtrip, which the caller can skip
 * by compiling without it). Purpose: prove the parts that are easy to
 * get subtly wrong - clock monotonicity, fault-window half-open
 * semantics, column completeness and binary roundtrip - without
 * needing an external test harness on the device.
 */
#include "sim_engine.hpp"

#include <cmath>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

namespace {

int g_failures = 0;
int g_checks = 0;

void check(bool cond, const char *what) {
    g_checks++;
    if (!cond) {
        std::fprintf(stderr, "SELFTEST FAIL: %s\n", what);
        g_failures++;
    }
}

}  // namespace

int run_selftest() {
    /* 1. CRC-32 known vector: CRC("123456789") == 0xCBF43926. */
    check(hal_crc32("123456789", 9) == 0xCBF43926u, "crc32_check_value");

    /* 2. Clock: strictly increasing timestamps, correct dt scaling. */
    {
        SimClock clock(1000, 100000, 2);
        const uint64_t first = clock.now_us();
        clock.tick();
        check(clock.now_us() == first + 200000, "clock_step_and_acceleration");
        check(clock.monotonic(), "clock_monotonic");
        check(std::fabs(clock.dt_s() - 0.2) < 1e-12, "clock_dt");
    }

    /* 3. Fault windows: half-open [start, end). */
    {
        EventEngine e;
        FaultWindow w;
        w.start_seq = 10;
        w.end_seq = 20;
        w.mask = HAL_FAULT_TEMP_SPIKE;
        e.add_window(w);
        check(e.active_mask(9) == 0, "window_before");
        check(e.active_mask(10) == w.mask, "window_start_inclusive");
        check(e.active_mask(19) == w.mask, "window_end_exclusive");
        check(e.active_mask(20) == 0, "window_after");
        check(e.starts_at(10) && !e.starts_at(11), "window_starts_at");
    }

    /* 4. Formatting: every generated column is filled and non-empty. */
    {
        hal_reading_t r{};
        r.timestamp_us = 123456789;
        r.lat_deg = 37.5;
        r.lon_deg = -122.25;
        r.altitude_m = 120.0;
        r.gnss_hdop = 0.9;
        r.satellites = 10;
        for (int i = 0; i < 3; i++) { r.accel_mps2[i] = 0.1; r.gyro_deg_s[i] = 0.2; r.mag[i] = 0.3; }
        r.temp_c = 19.0; r.pressure_hpa = 1005.0; r.humidity_pct = 44.0;
        r.vibration_mm_s = 1.2; r.battery_pct = 92.0; r.bus_voltage_v = 27.8;
        r.cpu_temp_c = 46.0; r.ram_used_pct = 31.0; r.sys_state = HAL_STATE_NOMINAL;
        r.vertical_speed_mps = 12.5; r.pitch_deg = 4.0; r.roll_deg = -1.0;
        r.thrust_n = 900.0; r.mass_kg = 22.0; r.mach = 0.07; r.dynamic_pressure_pa = 140.0;
        r.faults = 0;
        const std::string row = format_csv_row(0, r);
        size_t commas = 0;
        for (char c : row) if (c == ',') commas++;
        check((int)commas + 1 == TLM_FIELD_COUNT, "csv_column_count");
        check(row.find(",,") == std::string::npos, "csv_no_empty_column");
        const std::string json = format_json_row(0, r);
        check(json.front() == '{' && json.back() == '}', "json_shape");
    }

    /* 5. Recorder roundtrip: field-exact binary replay. */
    {
        const std::string path = "/tmp/sim_engine_selftest.tsr";
        hal_reading_t in{};
        in.timestamp_us = 1767225600000000ull;
        in.lat_deg = 51.5; in.lon_deg = -0.12; in.altitude_m = 90.5;
        in.gnss_hdop = 0.8; in.satellites = 12;
        in.accel_mps2[0] = 0.01; in.accel_mps2[1] = 0.02; in.accel_mps2[2] = 9.81;
        in.gyro_deg_s[2] = 3.0; in.mag[0] = 0.4;
        in.temp_c = 18.2; in.pressure_hpa = 1009.1; in.humidity_pct = 55.0;
        in.vibration_mm_s = 1.9; in.battery_pct = 88.0; in.bus_voltage_v = 27.5;
        in.cpu_temp_c = 52.0; in.ram_used_pct = 40.0;
        in.vertical_speed_mps = -3.25; in.pitch_deg = 7.5; in.roll_deg = 2.0;
        in.thrust_n = 450.0; in.mass_kg = 21.0; in.mach = 0.04; in.dynamic_pressure_pa = 90.0;
        in.sys_state = HAL_STATE_DEGRADED; in.faults = 4; in.valid = 1;

        Recorder wr;
        check(wr.open_write(path, csv_header()), "recorder_open_write");
        check(wr.write(7, in), "recorder_write");
        wr.close();

        Recorder rd;
        std::string hdr;
        check(rd.open_read(path, hdr), "recorder_open_read");
        check(hdr == csv_header(), "recorder_header_roundtrip");
        uint64_t seq = 0;
        hal_reading_t out{};
        check(rd.read(seq, out), "recorder_read");
        check(seq == 7, "recorder_seq");
        check(std::memcmp(&in, &out, sizeof(in)) == 0, "recorder_field_exact");
        std::remove(path.c_str());
    }

    /* 6. Boot diagnostics catch a corrupt calibration instead of using it. */
    {
        hal_calibration_t cal;
        hal_default_calibration(&cal);
        hal_health_t h;
        check(hal_boot_diagnostics(&cal, &h, 15.0) == 0, "boot_ok_default");
        check(h.boot_tests == HAL_BOOT_ALL, "boot_all_passed");
        cal.accel_scale[0] = 9.0;  /* absurd */
        hal_health_t bad;
        check(hal_boot_diagnostics(&cal, &bad, 15.0) > 0, "boot_rejects_bad_calibration");
        check(bad.state == HAL_STATE_FAULT, "boot_state_fault");
    }

    /* ---- actuator interlocks (requested != applied) ---- */
    {
        hal_actuator_state_t st;
        hal_actuator_init(&st);
        hal_actuator_cmd_t want{};
        want.throttle_pct = 100.0;
        want.tvc_pitch_deg = 5.0;
        want.armed = 0;
        const uint32_t f = hal_actuator_apply(&st, &want, 0.1);
        check(st.applied.throttle_pct == 0.0, "actuator_disarmed_refuses_throttle");
        check(st.applied.tvc_pitch_deg == 0.0, "actuator_disarmed_refuses_tvc");
        check((f & HAL_ACT_FAULT_DISARMED) != 0, "actuator_reports_disarmed_fault");

        want.armed = 1;
        hal_actuator_apply(&st, &want, 0.1);
        check(st.applied.throttle_pct < 100.0, "actuator_slew_limits_throttle");
        check(st.applied.throttle_pct > 0.0, "actuator_allows_armed_motion");

        want.abort = 1;
        want.parachute_pct = 0.0;
        hal_actuator_apply(&st, &want, 0.1);
        check(st.applied.abort == 1, "actuator_abort_latched");
        check(st.applied.throttle_pct == 0.0, "actuator_abort_cuts_throttle");
        check(st.applied.parachute_pct == 100.0, "actuator_abort_deploys_chute");
        want.abort = 0;
        hal_actuator_apply(&st, &want, 0.1);
        check(st.applied.abort == 1, "actuator_abort_cannot_be_cleared");
    }

    /* ---- guidance safety gates ---- */
    {
        hal_truth_t truth{};
        hal_health_t health{};
        health.state = HAL_STATE_NOMINAL;
        GuidanceConfig gc;
        gc.enabled = true;
        gc.interlocks = InterlockPolicy::full();

        FlightComputer no_switch(gc, false);
        ActuatorCommand c1{};
        for (int i = 0; i < 100; i++) c1 = no_switch.update(truth, health, 0.1, false);
        check(c1.armed == 0 && c1.throttle_pct == 0.0, "guidance_needs_physical_switch");
        check(no_switch.phase() == FlightPhase::Pad, "guidance_stays_on_pad_disarmed");

        const InterlockPolicy full_policy = InterlockPolicy::full();
        check(full_policy.arm_switch_required && full_policy.require_nominal_health &&
              full_policy.abort_on_unsafe_health && full_policy.geofence_enabled &&
              full_policy.over_g_enabled, "guidance_full_policy_enables_every_rule");

        hal_health_t unsafe{};
        unsafe.state = HAL_STATE_SAFE;
        FlightComputer unhealthy(gc, true);
        ActuatorCommand c_bad{};
        for (int i = 0; i < 10; i++) c_bad = unhealthy.update(truth, unsafe, 0.1, false);
        check(c_bad.armed == 0, "guidance_full_policy_refuses_unsafe_health");

        FlightComputer armed(gc, true);
        ActuatorCommand c3{};
        for (int i = 0; i < 10; i++) c3 = armed.update(truth, health, 0.1, false);
        check(c3.armed == 1, "guidance_arms_with_switch_under_full_policy");
        for (int i = 0; i < 100; i++) c3 = armed.update(truth, health, 0.1, false);
        check(armed.altitude_m() > 1.0, "guidance_plant_climbs");

        FlightComputer geofenced(gc, true);
        hal_truth_t origin{};
        hal_truth_t outside{};
        outside.lat_deg = 0.1;  /* ~11 km from the 0,0 start */
        ActuatorCommand c4 = geofenced.update(origin, health, 0.1, false);
        for (int i = 0; i < 20; i++) c4 = geofenced.update(outside, health, 0.1, false);
        check(geofenced.abort_reason() == "geofence_breach", "guidance_geofence_aborts");
        check(c4.abort == 1 && c4.throttle_pct == 0.0, "guidance_abort_cuts_throttle");
    }

    /* ---- closed-loop 3-DOF+3-axis flight & single-shot abort ---- */
    {
        Scenario s;
        s.name = "selftest_3dof";
        s.seed = 42;
        s.start_lat_deg = 37.7749;
        s.start_lon_deg = -122.4194;
        s.ground_elevation_m = 100.0;
        s.start_altitude_m = 100.0;
        s.heading_deg = 90.0;
        s.wind_speed_mps = 8.0;
        s.wind_dir_deg = 180.0;
        s.ambient_temp_c = 15.0;
        s.humidity_pct = 50.0;
        s.duration_us = 200000000ull; /* 200 s */
        s.step_us = 100000ull;        /* 10 Hz */
        s.guidance_enabled = true;
        s.dry_mass_kg = 18.0;
        s.prop_mass_kg = 8.0;
        s.thrust_n = 1600.0;
        s.burn_time_s = 8.0;
        s.drag_area = 0.009;
        s.target_apogee_m = 1800.0;
        s.geofence_radius_m = 5000.0;
        s.max_g = 12.0;
        s.max_pitch_deg = 20.0;

        Simulation sim(s, false);
        hal_reading_t r{};
        check(sim.step(r), "flight_pad_step");
        check(sim.actuator().armed == 0, "flight_starts_disarmed_on_pad");
        check(std::fabs(r.accel_mps2[2] - 9.80665) < 0.3, "flight_pad_plus_1g");

        /* One-way arm latch: set true, then false must keep armed. */
        sim.set_arm_switch(true);
        sim.set_arm_switch(false);

        double max_alt_m = s.ground_elevation_m;
        double max_horiz_m = 0.0;
        double max_g_load = 0.0;
        double max_abs_roll = 0.0;
        double last_descent_vspeed = 0.0;
        double landing_speed_mps = 0.0;
        bool saw_fin_roll = false;
        bool saw_throttle_mod = false;
        bool saw_coast = false;
        bool saw_apogee = false;
        bool saw_descent = false;
        bool saw_landed = false;
        uint32_t armed_at_landed = 0;
        double chute_at_landed = 0.0;
        int abort_seen = 0;
        bool left_burn_full = false;

        const double cos_start = std::cos(s.start_lat_deg * 3.14159265358979323846 / 180.0);
        while (sim.step(r)) {
            const ActuatorCommand &ac = sim.actuator();
            if (ac.abort != 0) abort_seen++;
            if (r.altitude_m > max_alt_m) max_alt_m = r.altitude_m;
            if (ac.g_load > max_g_load) max_g_load = ac.g_load;

            const double dlat = (r.lat_deg - s.start_lat_deg) * 111320.0;
            const double dlon = (r.lon_deg - s.start_lon_deg) * 111320.0 * cos_start;
            const double horiz = std::hypot(dlat, dlon);
            if (horiz > max_horiz_m) max_horiz_m = horiz;

            if (std::fabs(r.roll_deg) > max_abs_roll) max_abs_roll = std::fabs(r.roll_deg);
            if (ac.flight_phase >= static_cast<uint32_t>(FlightPhase::Ascent) &&
                ac.flight_phase <= static_cast<uint32_t>(FlightPhase::Descent) &&
                std::fabs(ac.fin_roll_deg) > 1e-4) {
                saw_fin_roll = true;
            }
            if (ac.flight_phase == static_cast<uint32_t>(FlightPhase::Ascent) ||
                ac.flight_phase == static_cast<uint32_t>(FlightPhase::GravityTurn)) {
                if (ac.throttle_pct > 99.0) left_burn_full = true;
                if (left_burn_full && ac.throttle_pct > 25.0 && ac.throttle_pct < 99.0) {
                    saw_throttle_mod = true;
                }
            }
            if (ac.flight_phase == static_cast<uint32_t>(FlightPhase::Coast)) saw_coast = true;
            if (ac.flight_phase == static_cast<uint32_t>(FlightPhase::Apogee)) saw_apogee = true;
            if (ac.flight_phase == static_cast<uint32_t>(FlightPhase::Descent)) {
                saw_descent = true;
                last_descent_vspeed = -r.vertical_speed_mps;
            }
            if (ac.flight_phase == static_cast<uint32_t>(FlightPhase::Landed) && !saw_landed) {
                saw_landed = true;
                landing_speed_mps = last_descent_vspeed;
                armed_at_landed = ac.armed;
                chute_at_landed = ac.parachute_pct;
            }
        }

        check(abort_seen == 0, "flight_nominal_no_abort");
        check(max_horiz_m > 20.0, "flight_3dof_horizontal_travel");
        check(saw_fin_roll && max_abs_roll < 10.0, "flight_fin_roll_damping");
        check(saw_coast && saw_throttle_mod &&
                  std::fabs(max_alt_m - s.target_apogee_m) < 120.0,
              "flight_apogee_targeted_meco");
        check(saw_apogee && saw_descent && saw_landed, "flight_full_phase_sequence");
        check(landing_speed_mps > 1.0 && landing_speed_mps < 12.0,
              "flight_reefed_soft_landing_speed");
        check(max_g_load < 12.0, "flight_reefed_opening_under_12g");
        check(armed_at_landed == 1 && chute_at_landed == 100.0,
              "flight_landed_keeps_armed_and_chute");

        /* Single-shot abort event + high-Q abort reefed g-load check. */
        s.duration_us = 12000000ull; /* 12 s */
        Simulation sim_abort(s, true);
        double abort_max_g = 0.0;
        for (int i = 0; i < 120 && sim_abort.step(r); i++) {
            if (i == 40) sim_abort.request_abort();
            if (sim_abort.actuator().g_load > abort_max_g) {
                abort_max_g = sim_abort.actuator().g_load;
            }
        }
        int abort_events = 0;
        for (const auto &ev : sim_abort.events().log()) {
            if (ev.kind == "abort") abort_events++;
        }
        check(abort_events == 1, "flight_single_shot_abort_event");
        check(sim_abort.actuator().abort == 1 &&
                  sim_abort.actuator().throttle_pct == 0.0 &&
                  sim_abort.actuator().parachute_pct == 100.0,
              "flight_abort_safe_state");
        check(abort_max_g < 12.0, "flight_abort_reefed_under_12g");
    }

    if (g_failures == 0) {
        std::printf("{\"selftest\":\"passed\",\"checks\":%d}\n", g_checks);
        return 0;
    }
    std::fprintf(stderr, "{\"selftest\":\"failed\",\"failures\":%d}\n", g_failures);
    return 1;
}
