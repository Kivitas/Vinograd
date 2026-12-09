/* format.cpp - telemetry serialization.
 *
 * Columns are filled into a std::array sized by the GENERATED
 * TLM_FIELD_COUNT and indexed by the generated TLM_COL_* enum. This
 * makes a schema change a compile-time size change plus a visible
 * runtime check (run_selftest) if a column is left unfilled - the v1
 * hand-written stream of commas could silently shift every column.
 */
#include "sim_engine.hpp"

#include <cmath>
#include <iomanip>
#include <sstream>

namespace {

std::string num(double v) {
    if (!std::isfinite(v)) return "nan";  /* visible corruption, never hidden */
    std::ostringstream ss;
    ss << std::setprecision(10) << v;
    return ss.str();
}

std::string json_num(double v) {
    if (!std::isfinite(v)) return "null";  /* JSON has no NaN literal */
    std::ostringstream ss;
    ss << std::setprecision(10) << v;
    return ss.str();
}

/* Fill every column by generated index. Any schema addition makes the
 * array bigger and the unset entries empty -> selftest fails loudly. */
std::array<std::string, TLM_FIELD_COUNT> columns(uint64_t seq,
                                                const hal_reading_t &r) {
    std::array<std::string, TLM_FIELD_COUNT> c{};
    c[TLM_COL_timestamp_us] = std::to_string(r.timestamp_us);
    c[TLM_COL_seq] = std::to_string(seq);
    c[TLM_COL_lat_deg] = num(r.lat_deg);
    c[TLM_COL_lon_deg] = num(r.lon_deg);
    c[TLM_COL_altitude_m] = num(r.altitude_m);
    c[TLM_COL_gnss_hdop] = num(r.gnss_hdop);
    c[TLM_COL_satellites] = std::to_string(r.satellites);
    c[TLM_COL_accel_x] = num(r.accel_mps2[0]);
    c[TLM_COL_accel_y] = num(r.accel_mps2[1]);
    c[TLM_COL_accel_z] = num(r.accel_mps2[2]);
    c[TLM_COL_gyro_x] = num(r.gyro_deg_s[0]);
    c[TLM_COL_gyro_y] = num(r.gyro_deg_s[1]);
    c[TLM_COL_gyro_z] = num(r.gyro_deg_s[2]);
    c[TLM_COL_mag_x] = num(r.mag[0]);
    c[TLM_COL_mag_y] = num(r.mag[1]);
    c[TLM_COL_mag_z] = num(r.mag[2]);
    c[TLM_COL_temp_c] = num(r.temp_c);
    c[TLM_COL_pressure_hpa] = num(r.pressure_hpa);
    c[TLM_COL_humidity_pct] = num(r.humidity_pct);
    c[TLM_COL_vibration_mm_s] = num(r.vibration_mm_s);
    c[TLM_COL_battery_pct] = num(r.battery_pct);
    c[TLM_COL_bus_voltage_v] = num(r.bus_voltage_v);
    c[TLM_COL_cpu_temp_c] = num(r.cpu_temp_c);
    c[TLM_COL_ram_used_pct] = num(r.ram_used_pct);
    c[TLM_COL_lidar_m] = num(r.lidar_m);
    c[TLM_COL_sonar_m] = num(r.sonar_m);
    c[TLM_COL_radar_m] = num(r.radar_m);
    c[TLM_COL_vertical_speed_mps] = num(r.vertical_speed_mps);
    c[TLM_COL_pitch_deg] = num(r.pitch_deg);
    c[TLM_COL_roll_deg] = num(r.roll_deg);
    c[TLM_COL_thrust_n] = num(r.thrust_n);
    c[TLM_COL_mass_kg] = num(r.mass_kg);
    c[TLM_COL_mach] = num(r.mach);
    c[TLM_COL_dynamic_pressure_pa] = num(r.dynamic_pressure_pa);
    c[TLM_COL_sys_state] = std::to_string(r.sys_state);
    c[TLM_COL_faults] = std::to_string(r.faults);
    return c;
}

}  // namespace

std::string csv_header() { return TLM_HEADER; }

std::string format_csv_row(uint64_t seq, const hal_reading_t &r) {
    const auto c = columns(seq, r);
    std::ostringstream ss;
    for (size_t i = 0; i < c.size(); i++) {
        if (i) ss << ',';
        ss << c[i];
    }
    return ss.str();
}

std::string format_json_row(uint64_t seq, const hal_reading_t &r) {
    (void)seq;
    std::ostringstream ss;
    ss << "{\"timestamp_us\":" << r.timestamp_us
       << ",\"seq\":" << seq
       << ",\"lat_deg\":" << json_num(r.lat_deg)
       << ",\"lon_deg\":" << json_num(r.lon_deg)
       << ",\"altitude_m\":" << json_num(r.altitude_m)
       << ",\"gnss_hdop\":" << json_num(r.gnss_hdop)
       << ",\"satellites\":" << r.satellites
       << ",\"accel_x\":" << json_num(r.accel_mps2[0])
       << ",\"accel_y\":" << json_num(r.accel_mps2[1])
       << ",\"accel_z\":" << json_num(r.accel_mps2[2])
       << ",\"gyro_x\":" << json_num(r.gyro_deg_s[0])
       << ",\"gyro_y\":" << json_num(r.gyro_deg_s[1])
       << ",\"gyro_z\":" << json_num(r.gyro_deg_s[2])
       << ",\"mag_x\":" << json_num(r.mag[0])
       << ",\"mag_y\":" << json_num(r.mag[1])
       << ",\"mag_z\":" << json_num(r.mag[2])
       << ",\"temp_c\":" << json_num(r.temp_c)
       << ",\"pressure_hpa\":" << json_num(r.pressure_hpa)
       << ",\"humidity_pct\":" << json_num(r.humidity_pct)
       << ",\"vibration_mm_s\":" << json_num(r.vibration_mm_s)
       << ",\"battery_pct\":" << json_num(r.battery_pct)
       << ",\"bus_voltage_v\":" << json_num(r.bus_voltage_v)
       << ",\"cpu_temp_c\":" << json_num(r.cpu_temp_c)
       << ",\"ram_used_pct\":" << json_num(r.ram_used_pct)
       << ",\"lidar_m\":" << json_num(r.lidar_m)
       << ",\"sonar_m\":" << json_num(r.sonar_m)
       << ",\"radar_m\":" << json_num(r.radar_m)
       << ",\"vertical_speed_mps\":" << json_num(r.vertical_speed_mps)
       << ",\"pitch_deg\":" << json_num(r.pitch_deg)
       << ",\"roll_deg\":" << json_num(r.roll_deg)
       << ",\"thrust_n\":" << json_num(r.thrust_n)
       << ",\"mass_kg\":" << json_num(r.mass_kg)
       << ",\"mach\":" << json_num(r.mach)
       << ",\"dynamic_pressure_pa\":" << json_num(r.dynamic_pressure_pa)
       << ",\"sys_state\":" << r.sys_state
       << ",\"faults\":" << r.faults
       << ",\"schema_version\":\"" << TLM_SCHEMA_VERSION << "\""
       << "}";
    return ss.str();
}

std::string actuator_header() { return ACT_HEADER; }

std::string format_actuator_row(uint64_t seq, const ActuatorCommand &c) {
    std::array<std::string, ACT_FIELD_COUNT> col{};
    col[ACT_COL_timestamp_us] = std::to_string(c.timestamp_us);
    col[ACT_COL_seq] = std::to_string(seq);
    col[ACT_COL_flight_phase] = std::to_string(c.flight_phase);
    col[ACT_COL_guidance_mode] = std::to_string(c.guidance_mode);
    col[ACT_COL_armed] = std::to_string(c.armed);
    col[ACT_COL_abort] = std::to_string(c.abort);
    col[ACT_COL_throttle_pct] = num(c.throttle_pct);
    col[ACT_COL_tvc_pitch_deg] = num(c.tvc_pitch_deg);
    col[ACT_COL_tvc_yaw_deg] = num(c.tvc_yaw_deg);
    col[ACT_COL_fin_roll_deg] = num(c.fin_roll_deg);
    col[ACT_COL_parachute_pct] = num(c.parachute_pct);
    col[ACT_COL_commanded_accel_mps2] = num(c.commanded_accel_mps2);
    col[ACT_COL_g_load] = num(c.g_load);
    std::ostringstream ss;
    for (size_t i = 0; i < col.size(); i++) {
        if (i) ss << ',';
        ss << col[i];
    }
    return ss.str();
}
