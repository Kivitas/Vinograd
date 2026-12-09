/* recorder.cpp - binary replay snapshots.
 *
 * Format TSR1:
 *   magic "TSR1" | u32 version=1 | u32 header_len | header bytes
 *   then records:
 *     u64 seq | u64 timestamp_us | 28 x f64 | i32 satellites
 *     u32 sys_state | u32 faults | u8 valid | 64-byte error text
 *
 * Explicit little-endian encoding: written with byte shifts, not by
 * memcpy'ing structs, so a packed-RAM board port and a host still read
 * the same file. Replay exists so a run can be reconstructed without
 * regenerating noise: state reconstruction is file-driven, not rerun.
 */
#include "sim_engine.hpp"

#include <cstring>
#include <vector>

namespace {

/* Version 2 added lidar/sonar/radar; version 3 added the flight-dynamics
 * channels (vertical speed, attitude, thrust, mass, Mach, q). Readers
 * reject other versions rather than misinterpreting a layout. */
constexpr uint32_t kVersion = 3;

bool put_u32(FILE *f, uint32_t v) {
    unsigned char b[4] = {(unsigned char)(v & 0xff), (unsigned char)((v >> 8) & 0xff),
                          (unsigned char)((v >> 16) & 0xff), (unsigned char)((v >> 24) & 0xff)};
    return std::fwrite(b, 1, 4, f) == 4;
}

bool put_u64(FILE *f, uint64_t v) {
    unsigned char b[8];
    for (int i = 0; i < 8; i++) b[i] = (unsigned char)((v >> (8 * i)) & 0xff);
    return std::fwrite(b, 1, 8, f) == 8;
}

bool put_f64(FILE *f, double v) {
    uint64_t bits;
    std::memcpy(&bits, &v, sizeof(bits));
    return put_u64(f, bits);
}

bool get_u32(FILE *f, uint32_t &v) {
    unsigned char b[4];
    if (std::fread(b, 1, 4, f) != 4) return false;
    v = (uint32_t)b[0] | ((uint32_t)b[1] << 8) | ((uint32_t)b[2] << 16) | ((uint32_t)b[3] << 24);
    return true;
}

bool get_u64(FILE *f, uint64_t &v) {
    unsigned char b[8];
    if (std::fread(b, 1, 8, f) != 8) return false;
    v = 0;
    for (int i = 0; i < 8; i++) v |= (uint64_t)b[i] << (8 * i);
    return true;
}

bool get_f64(FILE *f, double &v) {
    uint64_t bits;
    if (!get_u64(f, bits)) return false;
    std::memcpy(&v, &bits, sizeof(v));
    return true;
}

}  // namespace

Recorder::~Recorder() { close(); }

void Recorder::close() {
    if (f_) {
        std::fclose(f_);
        f_ = nullptr;
    }
}

bool Recorder::open_write(const std::string &path, const std::string &header) {
    close();
    f_ = std::fopen(path.c_str(), "wb");
    if (!f_) return false;
    writing_ = true;
    if (std::fwrite("TSR1", 1, 4, f_) != 4 || !put_u32(f_, kVersion) ||
        !put_u32(f_, (uint32_t)header.size())) {
        close();
        return false;
    }
    if (std::fwrite(header.data(), 1, header.size(), f_) != header.size()) {
        close();
        return false;
    }
    return true;
}

bool Recorder::open_read(const std::string &path, std::string &header) {
    close();
    f_ = std::fopen(path.c_str(), "rb");
    if (!f_) return false;
    writing_ = false;
    char magic[4];
    uint32_t version = 0, len = 0;
    if (std::fread(magic, 1, 4, f_) != 4 || std::memcmp(magic, "TSR1", 4) != 0 ||
        !get_u32(f_, version) || version != kVersion || !get_u32(f_, len) || len > 65536) {
        close();
        return false;
    }
    std::vector<char> buf(len);
    if (std::fread(buf.data(), 1, len, f_) != len) {
        close();
        return false;
    }
    header.assign(buf.begin(), buf.end());
    return true;
}

bool Recorder::write(uint64_t seq, const hal_reading_t &r) {
    if (!f_ || !writing_) return false;
    auto w = [&](double v) { return put_f64(f_, v); };
    if (!put_u64(f_, seq) || !put_u64(f_, r.timestamp_us)) return false;
    for (int i = 0; i < 3; i++) if (!w(r.accel_mps2[i])) return false;
    for (int i = 0; i < 3; i++) if (!w(r.gyro_deg_s[i])) return false;
    for (int i = 0; i < 3; i++) if (!w(r.mag[i])) return false;
    if (!w(r.lat_deg) || !w(r.lon_deg) || !w(r.altitude_m) || !w(r.gnss_hdop) ||
        !w(r.temp_c) || !w(r.pressure_hpa) || !w(r.humidity_pct) ||
        !w(r.vibration_mm_s) || !w(r.battery_pct) || !w(r.bus_voltage_v) ||
        !w(r.cpu_temp_c) || !w(r.ram_used_pct) || !w(r.lidar_m) ||
        !w(r.sonar_m) || !w(r.radar_m) || !w(r.vertical_speed_mps) ||
        !w(r.pitch_deg) || !w(r.roll_deg) || !w(r.thrust_n) ||
        !w(r.mass_kg) || !w(r.mach) || !w(r.dynamic_pressure_pa))
        return false;
    if (!put_u32(f_, (uint32_t)r.satellites) || !put_u32(f_, r.sys_state) ||
        !put_u32(f_, r.faults))
        return false;
    unsigned char valid = (unsigned char)(r.valid ? 1 : 0);
    if (std::fwrite(&valid, 1, 1, f_) != 1) return false;
    char err[64];
    std::memset(err, 0, sizeof(err));
    // Bounded copy: never rely on the source being NUL-terminated.
    size_t n = 0;
    while (n < sizeof(r.error) && r.error[n] != '\0') n++;
    const size_t copy = n < sizeof(err) - 1 ? n : sizeof(err) - 1;
    std::memcpy(err, r.error, copy);
    return std::fwrite(err, 1, sizeof(err), f_) == sizeof(err);
}

bool Recorder::read(uint64_t &seq, hal_reading_t &r) {
    if (!f_ || writing_) return false;
    std::memset(&r, 0, sizeof(r));
    if (!get_u64(f_, seq) || !get_u64(f_, r.timestamp_us)) return false;
    auto rd = [&](double &v) { return get_f64(f_, v); };
    for (int i = 0; i < 3; i++) if (!rd(r.accel_mps2[i])) return false;
    for (int i = 0; i < 3; i++) if (!rd(r.gyro_deg_s[i])) return false;
    for (int i = 0; i < 3; i++) if (!rd(r.mag[i])) return false;
    if (!rd(r.lat_deg) || !rd(r.lon_deg) || !rd(r.altitude_m) || !rd(r.gnss_hdop) ||
        !rd(r.temp_c) || !rd(r.pressure_hpa) || !rd(r.humidity_pct) ||
        !rd(r.vibration_mm_s) || !rd(r.battery_pct) || !rd(r.bus_voltage_v) ||
        !rd(r.cpu_temp_c) || !rd(r.ram_used_pct) || !rd(r.lidar_m) ||
        !rd(r.sonar_m) || !rd(r.radar_m) || !rd(r.vertical_speed_mps) ||
        !rd(r.pitch_deg) || !rd(r.roll_deg) || !rd(r.thrust_n) ||
        !rd(r.mass_kg) || !rd(r.mach) || !rd(r.dynamic_pressure_pa))
        return false;
    uint32_t sat = 0, state = 0, faults = 0;
    if (!get_u32(f_, sat) || !get_u32(f_, state) || !get_u32(f_, faults)) return false;
    r.satellites = (int32_t)sat;
    r.sys_state = state;
    r.faults = faults;
    unsigned char valid = 0;
    if (std::fread(&valid, 1, 1, f_) != 1) return false;
    r.valid = valid ? 1 : 0;
    if (std::fread(r.error, 1, sizeof(r.error), f_) != sizeof(r.error)) return false;
    r.error[sizeof(r.error) - 1] = '\0';
    return true;
}
