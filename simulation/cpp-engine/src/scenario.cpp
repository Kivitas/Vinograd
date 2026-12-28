/* scenario.cpp - flat-JSON scenario loading with strict validation.
 *
 * A hand-written parser is used deliberately: scenarios are generated
 * by our own Python tool, the grammar is flat, and avoiding a fetch
 * keeps the build reproducible offline. Anything malformed or out of
 * range is rejected with a machine-readable reason - never clamped
 * silently, because silent clamping hides operator error.
 */
#include "sim_engine.hpp"

#include <cctype>
#include <cmath>
#include <cstdlib>
#include <fstream>
#include <sstream>

namespace {

std::string read_all(const std::string &path) {
    std::ifstream in(path);
    if (!in) return "";
    std::ostringstream ss;
    ss << in.rdbuf();
    return ss.str();
}

bool find_value(const std::string &text, const char *key, std::string &raw) {
    const std::string needle = std::string("\"") + key + "\"";
    size_t k = text.find(needle);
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
               text[end] != '\n' && text[end] != '\r')
            end++;
    }
    raw = text.substr(begin, end - begin);
    return true;
}

bool get_double(const std::string &text, const char *key, double &value) {
    std::string raw;
    if (!find_value(text, key, raw)) return false;
    if (raw.size() >= 2 && raw.front() == '"' && raw.back() == '"')
        raw = raw.substr(1, raw.size() - 2);
    try {
        size_t used = 0;
        value = std::stod(raw, &used);
        return used > 0;
    } catch (...) {
        return false;
    }
}

bool get_uint64(const std::string &text, const char *key, uint64_t &value) {
    double d = 0.0;
    if (!get_double(text, key, d)) return false;
    if (d < 0.0) return false;
    value = static_cast<uint64_t>(d);
    return true;
}

bool get_int64(const std::string &text, const char *key, int64_t &value) {
    double d = 0.0;
    if (!get_double(text, key, d)) return false;
    value = static_cast<int64_t>(d);
    return true;
}

std::string get_string(const std::string &text, const char *key,
                       const std::string &fallback) {
    std::string raw;
    if (!find_value(text, key, raw)) return fallback;
    if (raw.size() >= 2 && raw.front() == '"' && raw.back() == '"')
        return raw.substr(1, raw.size() - 2);
    return fallback;
}

}  // namespace

bool load_scenario(const std::string &path, Scenario &out, std::string &error) {
    const std::string text = read_all(path);
    if (text.empty()) { error = "cannot_read_scenario:" + path; return false; }

    out.name = get_string(text, "name", "unnamed");
    out.region = get_string(text, "region", "unclassified");

    for (const char *key : {"seed", "start_lat_deg", "start_lon_deg"}) {
        double probe = 0.0;
        if (!get_double(text, key, probe)) {
            error = std::string("missing_required_key:") + key;
            return false;
        }
    }
    get_uint64(text, "seed", out.seed);
    get_double(text, "start_lat_deg", out.start_lat_deg);
    get_double(text, "start_lon_deg", out.start_lon_deg);
    get_double(text, "start_altitude_m", out.start_altitude_m);
    get_double(text, "heading_deg", out.heading_deg);
    get_double(text, "speed_mps", out.speed_mps);
    get_double(text, "vertical_speed_mps", out.vertical_speed_mps);
    get_double(text, "turn_rate_deg_s", out.turn_rate_deg_s);
    get_double(text, "ambient_temp_c", out.ambient_temp_c);
    get_double(text, "humidity_pct", out.humidity_pct);
    get_double(text, "gnss_hdop", out.gnss_hdop);
    get_double(text, "load_pct", out.load_pct);
    get_double(text, "recharge_watts", out.recharge_watts);

    /* Guidance experiment parameters (simulated flight computer). */
    std::string raw_bool;
    if (find_value(text, "guidance_enabled", raw_bool))
        out.guidance_enabled = raw_bool == "true";
    /* Legacy scenarios may still carry allow_arming; it is deliberately
     * ignored because permission is no longer a gate. Interlocks have one
     * profile (`full`): a scenario may confirm an interlock is on, but it
     * cannot turn one off. Refusing the file is fail-closed and explains why. */
    for (const char *key : {"interlock_arm_switch", "interlock_health",
                            "interlock_abort_on_unsafe", "interlock_geofence",
                            "interlock_over_g"}) {
        std::string raw;
        if (!find_value(text, key, raw)) continue;
        while (!raw.empty() && std::isspace(static_cast<unsigned char>(raw.back())))
            raw.pop_back();
        if (raw != "true") {
            error = std::string("interlocks_always_full:") + key;
            return false;
        }
    }
    get_double(text, "dry_mass_kg", out.dry_mass_kg);
    get_double(text, "prop_mass_kg", out.prop_mass_kg);
    get_double(text, "thrust_n", out.thrust_n);
    get_double(text, "burn_time_s", out.burn_time_s);
    get_double(text, "drag_area", out.drag_area);
    get_double(text, "target_apogee_m", out.target_apogee_m);
    get_double(text, "geofence_radius_m", out.geofence_radius_m);
    get_double(text, "max_g", out.max_g);
    get_double(text, "max_pitch_deg", out.max_pitch_deg);
    get_double(text, "ground_elevation_m", out.ground_elevation_m);
    get_double(text, "wind_speed_mps", out.wind_speed_mps);
    get_double(text, "wind_dir_deg", out.wind_dir_deg);
    get_double(text, "max_terrain_ele_m", out.max_terrain_ele_m);
    get_double(text, "nearest_obstacle_dist_m", out.nearest_obstacle_dist_m);
    get_double(text, "nearest_obstacle_height_m", out.nearest_obstacle_height_m);

    uint64_t sat = out.satellites;
    if (get_uint64(text, "satellites", sat)) out.satellites = static_cast<uint32_t>(sat);

    double duration_s = 60.0;
    if (get_double(text, "duration_s", duration_s)) {
        if (duration_s <= 0.0) { error = "duration_s_must_be_positive"; return false; }
        out.duration_us = static_cast<uint64_t>(duration_s * 1e6);
    }
    get_uint64(text, "step_us", out.step_us);
    get_uint64(text, "timestamp_base_us", out.timestamp_base_us);
    get_uint64(text, "accelerate", out.accelerate);
    if (out.accelerate == 0) { error = "accelerate_must_be_positive"; return false; }

    uint64_t fm = 0;
    if (get_uint64(text, "fault_mask", fm)) out.fault_mask = static_cast<uint32_t>(fm);
    get_int64(text, "fault_start_seq", out.fault_start_seq);
    get_int64(text, "fault_end_seq", out.fault_end_seq);

    /* Range checks. Ranges mirror schemas/telemetry.fields.json bounds so
     * the engine cannot emit a record its own validators must reject. */
    if (std::fabs(out.start_lat_deg) > 90.0) { error = "lat_out_of_range"; return false; }
    if (std::fabs(out.start_lon_deg) > 180.0) { error = "lon_out_of_range"; return false; }
    if (out.start_altitude_m < -500.0 || out.start_altitude_m > 20000.0) {
        error = "altitude_out_of_range"; return false;
    }
    if (out.speed_mps < 0.0 || out.speed_mps > 340.0) { error = "speed_out_of_range"; return false; }
    if (out.step_us == 0 || out.step_us > 5000000ull) { error = "step_us_out_of_range"; return false; }
    if (out.satellites > 64) { error = "satellites_out_of_range"; return false; }
    if (out.gnss_hdop < 0.0 || out.gnss_hdop > 999.0) { error = "hdop_out_of_range"; return false; }
    if (out.load_pct < 0.0 || out.load_pct > 100.0) { error = "load_out_of_range"; return false; }
    if (out.recharge_watts < 0.0 || out.recharge_watts > 200.0) {
        error = "recharge_watts_out_of_range"; return false;
    }
    if (out.dry_mass_kg <= 0.0 || out.dry_mass_kg > 500.0) {
        error = "dry_mass_out_of_range"; return false;
    }
    if (out.prop_mass_kg < 0.0 || out.prop_mass_kg > 500.0) {
        error = "prop_mass_out_of_range"; return false;
    }
    if (out.thrust_n < 0.0 || out.thrust_n > 50000.0) {
        error = "thrust_out_of_range"; return false;
    }
    if (out.burn_time_s <= 0.0 || out.burn_time_s > 300.0) {
        error = "burn_time_out_of_range"; return false;
    }
    if (out.geofence_radius_m < 50.0 || out.geofence_radius_m > 100000.0) {
        error = "geofence_out_of_range"; return false;
    }
    if (out.max_g < 1.0 || out.max_g > 30.0) { error = "max_g_out_of_range"; return false; }
    if (out.target_apogee_m < 0.0 || out.target_apogee_m > 50000.0) {
        error = "target_apogee_out_of_range"; return false;
    }
    if (out.humidity_pct < 0.0 || out.humidity_pct > 100.0) {
        error = "humidity_out_of_range"; return false;
    }
    if (out.ambient_temp_c < -80.0 || out.ambient_temp_c > 60.0) {
        error = "ambient_temp_out_of_range"; return false;
    }
    if (!std::isfinite(out.ground_elevation_m) ||
        out.ground_elevation_m < -500.0 || out.ground_elevation_m > 9000.0) {
        error = "ground_elevation_out_of_range"; return false;
    }
    if (!std::isfinite(out.wind_speed_mps) ||
        out.wind_speed_mps < 0.0 || out.wind_speed_mps > 100.0) {
        error = "wind_speed_out_of_range"; return false;
    }
    if (!std::isfinite(out.wind_dir_deg)) {
        error = "wind_dir_out_of_range"; return false;
    }
    if (!std::isfinite(out.max_terrain_ele_m) ||
        out.max_terrain_ele_m < -500.0 || out.max_terrain_ele_m > 9000.0) {
        error = "max_terrain_ele_out_of_range"; return false;
    }
    if (!std::isfinite(out.nearest_obstacle_dist_m) || out.nearest_obstacle_dist_m < 0.0) {
        error = "nearest_obstacle_dist_out_of_range"; return false;
    }
    if (!std::isfinite(out.nearest_obstacle_height_m) || out.nearest_obstacle_height_m < 0.0) {
        error = "nearest_obstacle_height_out_of_range"; return false;
    }
    if ((out.fault_mask & ~HAL_FAULT_KNOWN_MASK) != 0) {
        error = "unknown_fault_bits"; return false;
    }
    if (out.fault_mask != 0 &&
        (out.fault_start_seq < 0 || out.fault_end_seq < out.fault_start_seq)) {
        error = "invalid_fault_window"; return false;
    }
    return true;
}
