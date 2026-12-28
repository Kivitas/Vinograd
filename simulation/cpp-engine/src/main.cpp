/* main.cpp - simulation engine CLI.
 *
 * Subcommands:
 *   run       scenario -> CSV/JSONL (+ optional binary replay, GeoJSON)
 *   replay    binary replay -> CSV (state reconstruction, no re-simulation)
 *   compare   two CSV files -> structural difference report
 *   bench     measure records/second for a given step count
 *   selftest  in-binary assertions (clock, formats, recorder roundtrip)
 *
 * Exit codes: 0 ok, 2 usage/scenario/IO error, 3 invariant failure.
 * All errors are one JSON object on stderr for machine parsing.
 */
#include "sim_engine.hpp"

#include "actuator_backend.h"

#include <algorithm>
#include <chrono>
#include <cinttypes>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <thread>
#include <unistd.h>
#include <vector>

namespace {

void fail_json(int code, const std::string &reason) {
    std::fprintf(stderr, "{\"error\":\"%s\"}\n", reason.c_str());
    std::exit(code);
}

std::string arg_value(int argc, char **argv, const char *flag) {
    for (int i = 1; i + 1 < argc; i++)
        if (std::string(argv[i]) == flag) return argv[i + 1];
    return "";
}

/* ---- flat-JSON hardware/BSP config (config/hardware.json) ----
 * Same deliberately narrow grammar as scenario.cpp: flat keys only. */
bool cfg_value(const std::string &text, const char *key, std::string &raw) {
    const std::string needle = std::string("\"") + key + "\"";
    const size_t k = text.find(needle);
    if (k == std::string::npos) return false;
    size_t colon = text.find(':', k + needle.size());
    if (colon == std::string::npos) return false;
    size_t begin = colon + 1;
    while (begin < text.size() && std::isspace(static_cast<unsigned char>(text[begin]))) begin++;
    size_t end = begin;
    if (begin < text.size() && text[begin] == '"') {
        end = text.find('"', begin + 1);
        if (end == std::string::npos) return false;
        end++;
    } else {
        while (end < text.size() && text[end] != ',' && text[end] != '}' &&
               text[end] != '\n' && text[end] != '\r') end++;
    }
    raw = text.substr(begin, end - begin);
    return true;
}

bool load_backend_config(const std::string &path, hal_backend_config_t &cfg,
                         std::string &error) {
    std::ifstream in(path);
    if (!in) { error = "cannot_read_hardware_config:" + path; return false; }
    std::ostringstream ss;
    ss << in.rdbuf();
    const std::string text = ss.str();
    std::string raw;
    auto get_str = [&](const char *key, std::string &v) -> bool {
        if (!cfg_value(text, key, raw)) return false;
        if (raw.size() >= 2 && raw.front() == '"' && raw.back() == '"')
            v = raw.substr(1, raw.size() - 2);
        else
            v = raw;
        return true;
    };
    auto get_int = [&](const char *key, int &v) -> bool {
        std::string s;
        if (!get_str(key, s)) return false;
        try { v = std::stoi(s); return true; } catch (...) { return false; }
    };
    std::string backend;
    if (get_str("backend", backend)) {
        if (backend == "null") cfg.kind = HAL_BACKEND_NULL;
        else if (backend == "serial") cfg.kind = HAL_BACKEND_SERIAL;
        else if (backend == "linux") cfg.kind = HAL_BACKEND_LINUX;
        else { error = "unknown_backend:" + backend; return false; }
    }
    std::string device;
    if (get_str("serial_device", device) || get_str("device", device)) {
        std::snprintf(cfg.serial_device, sizeof(cfg.serial_device), "%s", device.c_str());
    }
    get_int("baud", cfg.baud);
    get_int("pwm_chip", cfg.pwm_chip);
    get_int("throttle_pin", cfg.throttle_pin);
    get_int("pitch_pin", cfg.pitch_pin);
    get_int("yaw_pin", cfg.yaw_pin);
    get_int("fin_pin", cfg.fin_pin);
    get_int("parachute_pin", cfg.parachute_pin);
    get_int("igniter_pin", cfg.igniter_pin);
    get_int("arm_pin", cfg.arm_pin);
    return true;
}

std::string json_escape(const std::string &s) {
    std::string out;
    for (char c : s) {
        if (c == '"' || c == '\\') { out += '\\'; out += c; }
        else if (c == '\n') out += "\\n";
        else out += c;
    }
    return out;
}

int cmd_run(int argc, char **argv) {
    const std::string scenario_path = arg_value(argc, argv, "--scenario");
    const std::string output_path = arg_value(argc, argv, "--output");
    const std::string format = arg_value(argc, argv, "--format").empty()
                                   ? "csv" : arg_value(argc, argv, "--format");
    const std::string geojson_path = arg_value(argc, argv, "--geojson");
    const std::string record_path = arg_value(argc, argv, "--record");
    const std::string events_path = arg_value(argc, argv, "--events");
    const std::string steps_arg = arg_value(argc, argv, "--steps");
    const std::string actuator_path = arg_value(argc, argv, "--actuator");
    /* Physical ARM switch. Whether it is required is the scenario's
     * interlock policy (full profile: yes; none: no). */
    bool arm_switch = false;
    bool realtime = false;
    bool hardware_flag = false;
    std::string ack;
    for (int i = 1; i < argc; i++) {
        const std::string a = argv[i];
        if (a == "--arm") arm_switch = true;
        else if (a == "--realtime") realtime = true;
        else if (a == "--hardware") hardware_flag = true;
        else if (a == "--ack" && i + 1 < argc) ack = argv[++i];
    }

    if (scenario_path.empty() || output_path.empty())
        fail_json(2, "usage:sim-engine run --scenario PATH --output PATH [--format csv|jsonl] "
                     "[--steps N] [--record BIN] [--geojson PATH] [--events JSON] "
                     "[--actuator CSV] [--arm] [--realtime] [--backend null|serial|linux] "
                     "[--hardware --ack \"I have read docs/safety.md\"] "
                     "[--hardware-config config/hardware.json] [--serial-device DEV] [--baud N]");
    if (format != "csv" && format != "jsonl") fail_json(2, "format_must_be_csv_or_jsonl");

    Scenario scenario;
    std::string error;
    if (!load_scenario(scenario_path, scenario, error)) fail_json(2, error);

    uint64_t total = scenario.duration_us / scenario.step_us;
    if (!steps_arg.empty()) {
        try { total = std::stoull(steps_arg); }
        catch (...) { fail_json(2, "steps_not_a_number"); }
        // --steps is authoritative: extend the simulated duration so the
        // requested record count is produced, never silently truncated.
        scenario.duration_us = total * scenario.step_us;
    }
    if (total == 0) fail_json(2, "zero_steps");
    Simulation sim(scenario, arm_switch);

    /* ---- optional hardware output ----
     * Default is the NULL backend (simulation only). --backend serial or
     * linux, or a hardware config with a real backend, sends the applied
     * commands to pins / a node. See docs/hardware.md. */
    hal_backend_config_t bcfg;
    hal_backend_config_defaults(&bcfg);
    const std::string hw_cfg_path = arg_value(argc, argv, "--hardware-config");
    if (!hw_cfg_path.empty()) {
        std::string berr;
        if (!load_backend_config(hw_cfg_path, bcfg, berr)) fail_json(2, berr);
    }
    const std::string backend_arg = arg_value(argc, argv, "--backend");
    bool backend_asked = false;
    if (!backend_arg.empty()) {
        backend_asked = true;
        if (backend_arg == "null") bcfg.kind = HAL_BACKEND_NULL;
        else if (backend_arg == "serial") bcfg.kind = HAL_BACKEND_SERIAL;
        else if (backend_arg == "linux") bcfg.kind = HAL_BACKEND_LINUX;
        else fail_json(2, "unknown_backend:" + backend_arg);
    }
    const std::string serial_arg = arg_value(argc, argv, "--serial-device");
    if (!serial_arg.empty()) {
        backend_asked = true;
        /* Naming a device implies the serial backend, even without
         * an explicit --backend or hardware config. */
        if (bcfg.kind == HAL_BACKEND_NULL) bcfg.kind = HAL_BACKEND_SERIAL;
        std::snprintf(bcfg.serial_device, sizeof(bcfg.serial_device), "%s", serial_arg.c_str());
    }
    const std::string baud_arg = arg_value(argc, argv, "--baud");
    if (!baud_arg.empty()) {
        try { bcfg.baud = std::stoi(baud_arg); } catch (...) { fail_json(2, "baud_not_a_number"); }
    }
    hal_backend_t *backend = nullptr;
    if (bcfg.kind != HAL_BACKEND_NULL || backend_asked) {
        if (bcfg.kind != HAL_BACKEND_NULL) {
            /* Fail closed. A real output needs all of: the hardware build
             * feature, the runtime --hardware opt-in, an operator ack typed at
             * a TTY, the full interlock policy, and a bounded run length.
             * --realtime is a timing mode and is independent of this gate. */
            if (!HAL_BACKEND_HARDWARE_COMPILED) {
                fail_json(78, "no hardware backend compiled; build with "
                              "VINOGRAD_HARDWARE=1 (see docs/safety.md)");
            }
            if (!hardware_flag) fail_json(2, "hardware_output_requires:--hardware");
            if (ack != "I have read docs/safety.md")
                fail_json(2, "hardware_output_requires:--ack \"I have read docs/safety.md\"");
            if (!isatty(STDIN_FILENO))
                fail_json(2, "hardware_output_requires:an_interactive_TTY_for_ack");
            if (!scenario.interlock_arm_switch || !scenario.interlock_health ||
                !scenario.interlock_abort_on_unsafe || !scenario.interlock_geofence ||
                !scenario.interlock_over_g)
                fail_json(2, "hardware_output_requires_full_interlocks");
            if (static_cast<double>(total) * static_cast<double>(scenario.step_us) >
                HAL_ACT_MAX_RUN_DURATION_S * 1e6)
                fail_json(2, "run_exceeds_HAL_ACT_MAX_RUN_DURATION_S");
        }
        char berr[256];
        backend = hal_backend_open(&bcfg, berr, sizeof(berr));
        if (!backend) {
            const int code = (bcfg.kind != HAL_BACKEND_NULL && !HAL_BACKEND_HARDWARE_COMPILED) ? 78 : 2;
            fail_json(code, std::string("backend_open_failed:") + berr);
        }
    }

    std::ofstream act;
    if (!actuator_path.empty()) {
        act.open(actuator_path);
        if (!act) fail_json(2, "cannot_open_actuator_output");
        act << actuator_header() << '\n';
    }

    std::ofstream out(output_path);
    if (!out) fail_json(2, "cannot_open_output");
    if (format == "csv") out << csv_header() << '\n';

    Recorder rec;
    if (!record_path.empty() && !rec.open_write(record_path, csv_header()))
        fail_json(2, "cannot_open_record");

    std::ofstream geo;
    if (!geojson_path.empty()) {
        geo.open(geojson_path);
        if (!geo) fail_json(2, "cannot_open_geojson");
        geo << "{\"type\":\"FeatureCollection\",\"features\":[{\"type\":\"Feature\","
               "\"properties\":{\"name\":\"" << json_escape(scenario.name)
            << "\"},\"geometry\":{\"type\":\"LineString\",\"coordinates\":[";
    }

    struct GeoMarker {
        std::string kind;
        uint64_t seq = 0;
        double lon = 0.0;
        double lat = 0.0;
        double alt = 0.0;
        double value = 0.0;
    };

    const uint64_t geo_stride = sim.guidance_active()
                                    ? std::max<uint64_t>(1ull, total / 2000ull)
                                    : 100ull;

    uint64_t emitted = 0;
    uint64_t node_rx_total = 0;
    bool first_geo = true;
    uint64_t last_geo_emitted_seq = 0;
    hal_reading_t last_r{};
    hal_reading_t r{};

    std::vector<GeoMarker> markers;
    markers.reserve(12);
    bool saw_pad = false;
    bool saw_liftoff = false;
    bool saw_meco = false;
    bool saw_apogee = false;
    bool saw_chute = false;
    bool saw_landed = false;
    bool saw_abort = false;
    bool max_alt_valid = false;
    double pad_alt_m = 0.0;
    double max_alt_m = -1e18;
    double max_q_pa = 0.0;
    GeoMarker max_alt_marker;
    GeoMarker max_q_marker;

    auto poll_node = [&]() {
        if (!backend) return;
        hal_node_reading_t node{};
        if (hal_backend_poll_node(backend, &node) > 0 || node.valid) {
            if (node.valid) {
                if (node.btn_abort) sim.request_abort();
                if (node.btn_arm) sim.set_arm_switch(true);
                if (node.rx_frames > node_rx_total) node_rx_total = node.rx_frames;
            }
        }
    };

    auto next_tick = std::chrono::steady_clock::now();
    while (emitted < total) {
        poll_node();
        if (!sim.step(r)) break;

        out << (format == "csv" ? format_csv_row(sim.seq() - 1, r)
                                : format_json_row(sim.seq() - 1, r)) << '\n';
        if (act) act << format_actuator_row(sim.seq() - 1, sim.actuator()) << '\n';
        if (backend && sim.guidance_active()) {
            const ActuatorCommand &ac = sim.actuator();
            hal_actuator_cmd_t applied{};
            applied.throttle_pct = ac.throttle_pct;
            applied.tvc_pitch_deg = ac.tvc_pitch_deg;
            applied.tvc_yaw_deg = ac.tvc_yaw_deg;
            applied.fin_roll_deg = ac.fin_roll_deg;
            applied.parachute_pct = ac.parachute_pct;
            applied.armed = ac.armed;
            applied.abort = ac.abort;
            if (applied.abort) {
                hal_backend_safe(backend);
            } else {
                hal_backend_write(backend, sim.seq() - 1, &applied);
            }
            poll_node();
        }
        if (!record_path.empty() && !rec.write(sim.seq() - 1, r))
            fail_json(3, "record_write_failed");
        if (geo) {
            last_r = r;
            if (emitted == 0 || emitted % geo_stride == 0) {
                if (!first_geo) geo << ',';
                first_geo = false;
                geo << '[' << r.lon_deg << ',' << r.lat_deg << ',' << r.altitude_m << ']';
                last_geo_emitted_seq = emitted + 1;
            }
            if (sim.guidance_active()) {
                const ActuatorCommand &ac = sim.actuator();
                const auto phase = static_cast<FlightPhase>(ac.flight_phase);
                if (!saw_pad) {
                    saw_pad = true;
                    pad_alt_m = r.altitude_m;
                    if (markers.size() < 12) {
                        markers.push_back(GeoMarker{
                            "PAD", emitted, r.lon_deg, r.lat_deg, r.altitude_m, r.altitude_m});
                    }
                }
                if (!saw_liftoff && phase == FlightPhase::Ascent) {
                    saw_liftoff = true;
                    if (markers.size() < 12) {
                        markers.push_back(GeoMarker{
                            "LIFTOFF", emitted, r.lon_deg, r.lat_deg, r.altitude_m, r.altitude_m});
                    }
                }
                if (std::isfinite(r.dynamic_pressure_pa) && r.dynamic_pressure_pa > max_q_pa) {
                    max_q_pa = r.dynamic_pressure_pa;
                    max_q_marker = GeoMarker{
                        "MAX_Q", emitted, r.lon_deg, r.lat_deg, r.altitude_m, r.dynamic_pressure_pa};
                }
                if (!saw_meco && phase == FlightPhase::Coast) {
                    saw_meco = true;
                    if (markers.size() < 12) {
                        markers.push_back(GeoMarker{
                            "MECO", emitted, r.lon_deg, r.lat_deg, r.altitude_m, r.altitude_m});
                    }
                }
                if (!saw_apogee && phase == FlightPhase::Apogee) {
                    saw_apogee = true;
                    if (markers.size() < 12) {
                        markers.push_back(GeoMarker{
                            "APOGEE", emitted, r.lon_deg, r.lat_deg, r.altitude_m, r.altitude_m});
                    }
                }
                if (std::isfinite(r.altitude_m) && (!max_alt_valid || r.altitude_m > max_alt_m)) {
                    max_alt_valid = true;
                    max_alt_m = r.altitude_m;
                    max_alt_marker = GeoMarker{
                        "APOGEE", emitted, r.lon_deg, r.lat_deg, r.altitude_m, r.altitude_m};
                }
                if (!saw_chute && ac.parachute_pct > 0.0) {
                    saw_chute = true;
                    if (markers.size() < 12) {
                        markers.push_back(GeoMarker{
                            "CHUTE_DEPLOY", emitted, r.lon_deg, r.lat_deg, r.altitude_m,
                            ac.parachute_pct});
                    }
                }
                if (!saw_landed && phase == FlightPhase::Landed) {
                    saw_landed = true;
                    if (markers.size() < 12) {
                        markers.push_back(GeoMarker{
                            "LANDED", emitted, r.lon_deg, r.lat_deg, r.altitude_m, r.altitude_m});
                    }
                }
                if (!saw_abort && phase == FlightPhase::Abort) {
                    saw_abort = true;
                    if (markers.size() < 12) {
                        markers.push_back(GeoMarker{
                            "ABORT", emitted, r.lon_deg, r.lat_deg, r.altitude_m, r.altitude_m});
                    }
                }
            }
        }
        emitted++;
        if (realtime) {
            next_tick += std::chrono::microseconds(scenario.step_us);
            std::this_thread::sleep_until(next_tick);
        }
    }
    if (geo) {
        if (last_geo_emitted_seq != emitted) {
            if (!first_geo) geo << ',';
            first_geo = false;
            geo << '[' << last_r.lon_deg << ',' << last_r.lat_deg << ',' << last_r.altitude_m << ']';
        }
        geo << "]}}";
        if (sim.guidance_active()) {
            if (!saw_apogee && max_alt_valid && (saw_liftoff || max_alt_m > pad_alt_m + 1.0)) {
                if (markers.size() < 12) markers.push_back(max_alt_marker);
            }
            if (max_q_pa > 0.0 && markers.size() < 12) {
                markers.push_back(max_q_marker);
            }
            std::stable_sort(markers.begin(), markers.end(),
                             [](const GeoMarker &a, const GeoMarker &b) {
                                 return a.seq < b.seq;
                             });
            for (const auto &m : markers) {
                geo << ",{\"type\":\"Feature\",\"properties\":{\"marker\":\""
                    << json_escape(m.kind) << "\",\"name\":\"" << json_escape(m.kind)
                    << "\",\"seq\":" << m.seq
                    << ",\"altitude_m\":" << m.alt;
                if (m.kind == "MAX_Q") {
                    geo << ",\"dynamic_pressure_pa\":" << m.value;
                }
                geo << "},\"geometry\":{\"type\":\"Point\",\"coordinates\":["
                    << m.lon << ',' << m.lat << ',' << m.alt << "]}}";
            }
        }
        geo << "]}\n";
    }

    const std::string backend_name = hal_backend_name(backend);
    const uint64_t backend_frames = hal_backend_frames(backend);
    if (backend) {
        hal_backend_safe(backend);
        hal_backend_close(backend);
        backend = nullptr;
    }

    if (!events_path.empty()) {
        std::ofstream ev(events_path);
        if (!ev) fail_json(2, "cannot_open_events");
        ev << "{\"records\":" << emitted << ",\"components\":" << sim.components().to_json()
           << ",\"events\":[";
        bool first = true;
        for (const auto &e : sim.events().log()) {
            if (!first) ev << ',';
            first = false;
            ev << "{\"seq\":" << e.seq << ",\"kind\":\"" << json_escape(e.kind)
               << "\",\"detail\":\"" << json_escape(e.detail) << "\"}";
        }
        ev << "]}\n";
    }

    std::printf("{\"records\":%" PRIu64 ",\"scenario\":\"%s\",\"format\":\"%s\","
                "\"state\":\"%s\",\"battery_pct\":%.3f,\"cpu_temp_c\":%.3f,"
                "\"backend\":\"%s\",\"backend_frames\":%" PRIu64,
                emitted, json_escape(scenario.name).c_str(), format.c_str(),
                state_name(sim.health().state), sim.health().battery_pct,
                sim.health().cpu_temp_c, backend_name.c_str(), backend_frames);
    if (node_rx_total > 0) {
        std::printf(",\"node_rx_frames\":%" PRIu64, node_rx_total);
    }
    std::printf("}\n");
    return 0;
}

int cmd_replay(int argc, char **argv) {
    const std::string record_path = arg_value(argc, argv, "--record");
    const std::string output_path = arg_value(argc, argv, "--output");
    if (record_path.empty() || output_path.empty())
        fail_json(2, "usage:sim-engine replay --record BIN --output CSV");
    Recorder rec;
    std::string header;
    if (!rec.open_read(record_path, header)) fail_json(2, "cannot_read_record");
    std::ofstream out(output_path);
    if (!out) fail_json(2, "cannot_open_output");
    out << header << '\n';
    uint64_t seq = 0, rows = 0;
    hal_reading_t r{};
    while (rec.read(seq, r)) {
        out << format_csv_row(seq, r) << '\n';
        rows++;
    }
    std::printf("{\"replayed\":%" PRIu64 ",\"header_columns\":%d}\n", rows, TLM_FIELD_COUNT);
    return 0;
}

int cmd_compare(int argc, char **argv) {
    const std::string a_path = arg_value(argc, argv, "--a");
    const std::string b_path = arg_value(argc, argv, "--b");
    if (a_path.empty() || b_path.empty())
        fail_json(2, "usage:sim-engine compare --a CSV --b CSV");
    std::ifstream a(a_path), b(b_path);
    if (!a || !b) fail_json(2, "cannot_open_inputs");
    std::string la, lb;
    uint64_t line = 0, diffs = 0;
    while (true) {
        const bool oka = static_cast<bool>(std::getline(a, la));
        const bool okb = static_cast<bool>(std::getline(b, lb));
        if (!oka && !okb) break;
        line++;
        if (!oka || !okb || la != lb) {
            if (diffs == 0)
                std::printf("{\"first_diff_line\":%" PRIu64 "}\n", line);
            diffs++;
            if (diffs > 10000) break;  /* bounded report */
        }
    }
    std::printf("{\"lines\":%" PRIu64 ",\"differences\":%" PRIu64 ",\"equal\":%s}\n",
                line, diffs, diffs == 0 ? "true" : "false");
    return diffs == 0 ? 0 : 1;
}

int cmd_bench(int argc, char **argv) {
    const std::string scenario_path = arg_value(argc, argv, "--scenario");
    const std::string steps_arg = arg_value(argc, argv, "--steps");
    if (scenario_path.empty()) fail_json(2, "usage:sim-engine bench --scenario PATH [--steps N]");
    Scenario scenario;
    std::string error;
    if (!load_scenario(scenario_path, scenario, error)) fail_json(2, error);
    uint64_t steps = 100000;
    if (!steps_arg.empty()) {
        try { steps = std::stoull(steps_arg); }
        catch (...) { fail_json(2, "steps_not_a_number"); }
    }
    scenario.duration_us = steps * scenario.step_us;
    const auto t0 = std::chrono::steady_clock::now();
    Simulation sim(scenario);
    hal_reading_t r{};
    uint64_t produced = 0;
    while (produced < steps && sim.step(r)) produced++;
    const auto t1 = std::chrono::steady_clock::now();
    const double seconds = std::chrono::duration<double>(t1 - t0).count();
    std::printf("{\"records\":%" PRIu64 ",\"seconds\":%.4f,\"records_per_second\":%.1f}\n",
                produced, seconds, produced / (seconds > 0 ? seconds : 1e-9));
    return 0;
}

}  // namespace

int main(int argc, char **argv) {
    if (argc < 2) fail_json(2, "usage:sim-engine run|replay|compare|bench|selftest");
    const std::string cmd = argv[1];
    if (cmd == "run") return cmd_run(argc, argv);
    if (cmd == "replay") return cmd_replay(argc, argv);
    if (cmd == "compare") return cmd_compare(argc, argv);
    if (cmd == "bench") return cmd_bench(argc, argv);
    if (cmd == "selftest") return run_selftest();
    fail_json(2, "unknown_subcommand:" + cmd);
}
