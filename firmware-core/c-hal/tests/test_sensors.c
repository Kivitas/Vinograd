/*
 * Unit tests for the C HAL: sensor physics, determinism, calibration,
 * boot diagnostics, power/thermal model, watchdog and fault injection.
 * Exit 0 = pass. Compiled with -Wall -Wextra -Werror in the build.
 */
#include "hal.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

static int failures = 0;
#define CHECK(cond, msg)                                        \
    do {                                                        \
        if (!(cond)) { printf("FAIL: %s\n", msg); failures++; } \
    } while (0)

static hal_truth_t sample_truth(void) {
    hal_truth_t t;
    memset(&t, 0, sizeof(t));
    t.lat_deg = 37.7749; t.lon_deg = -122.4194; t.altitude_m = 120.0;
    t.heading_deg = 90.0; t.speed_mps = 15.0;
    t.ambient_temp_c = 20.0; t.humidity_pct = 45.0;
    t.timestamp_us = 1000000; t.satellites = 11; t.gnss_hdop = 0.8;
    t.load_pct = 50.0;
    return t;
}

static void test_calibration(void) {
    hal_calibration_t cal;
    hal_default_calibration(&cal);
    CHECK(hal_calibration_errors(&cal) == 0, "default calibration valid");

    hal_calibration_t bad = cal;
    bad.accel_scale[1] = 3.0;
    bad.gyro_bias[0] = NAN;
    CHECK(hal_calibration_errors(&bad) >= 2, "bad calibration rejected");
}

static void test_readings(void) {
    hal_calibration_t cal;
    hal_default_calibration(&cal);
    hal_truth_t truth = sample_truth();
    hal_health_t health;
    CHECK(hal_boot_diagnostics(&cal, &health, 20.0) == 0, "boot diagnostics pass");

    hal_reading_t r;
    hal_init(42);
    hal_read(&truth, &cal, &health, HAL_FAULT_NONE, &r);
    CHECK(r.valid == 1, "clean reading valid");
    CHECK(r.satellites == 11, "satellite count propagated");
    CHECK(fabs(r.accel_mps2[2] - 9.80665) < 0.3, "gravity on z axis");
    CHECK(r.pressure_hpa > 990.0 && r.pressure_hpa < 1020.0, "pressure sane at 120m");
    CHECK(r.temp_c > 17.0 && r.temp_c < 21.0, "temperature sane");
    CHECK(r.battery_pct > 99.0, "battery starts full");
    CHECK(r.sys_state == HAL_STATE_NOMINAL, "nominal state");
    CHECK(fabs(r.cpu_temp_c - health.cpu_temp_c) < 1.0, "cpu temp follows health model");

    hal_reading_t r2;
    hal_init(42);
    hal_read(&truth, &cal, &health, HAL_FAULT_NONE, &r2);
    CHECK(memcmp(&r, &r2, sizeof(r)) == 0, "seeded runs are deterministic");
}

static void test_faults(void) {
    hal_calibration_t cal;
    hal_default_calibration(&cal);
    hal_truth_t truth = sample_truth();
    hal_health_t health;
    hal_boot_diagnostics(&cal, &health, 20.0);
    hal_reading_t r;

    hal_init(7);
    hal_read(&truth, &cal, &health, HAL_FAULT_GNSS_OUTAGE | HAL_FAULT_TEMP_SPIKE, &r);
    CHECK(r.satellites == 0 && r.gnss_hdop > 100.0, "gnss outage observable");
    CHECK(r.temp_c > 50.0, "temp spike observable");

    hal_init(7);
    hal_read(&truth, &cal, &health, HAL_FAULT_CORRUPT_NAN, &r);
    CHECK(r.valid == 0 && !isfinite(r.accel_mps2[0]), "NaN corruption flagged");
    CHECK(strlen(r.error) > 0, "structured error text present");

    hal_init(7);
    hal_read(&truth, &cal, &health, HAL_FAULT_ACCEL_BIAS, &r);
    CHECK(r.accel_mps2[0] > 1.0, "accel bias observable");
}

static void test_health_model(void) {
    hal_calibration_t cal;
    hal_default_calibration(&cal);
    hal_health_t h;
    CHECK(hal_boot_diagnostics(&cal, &h, 20.0) == 0, "boot ok");
    const double start_battery = h.battery_pct;
    const double start_temp = h.cpu_temp_c;

    /* Ten simulated minutes at full load: battery must drop, CPU must
     * heat toward its target, and the state must not stay BOOT. */
    for (int i = 0; i < 600; i++) hal_health_step(&h, 1.0, 100.0, 0);
    CHECK(h.battery_pct < start_battery, "battery discharges under load");
    CHECK(h.cpu_temp_c > start_temp, "cpu heats under load");
    CHECK(h.state == HAL_STATE_NOMINAL, "still nominal after 10 min");
    CHECK(h.bus_voltage_v > 20.0 && h.bus_voltage_v < 30.0, "bus voltage plausible");

    /* Deep discharge must force SAFE, never silently NOMINAL. */
    h.battery_pct = 8.0;
    CHECK(hal_evaluate_state(&h, 0) == HAL_STATE_SAFE, "low battery -> SAFE");
    h.battery_pct = 60.0;
    h.cpu_temp_c = 99.0;
    CHECK(hal_evaluate_state(&h, 0) == HAL_STATE_SAFE, "overtemp -> SAFE");

    h.cpu_temp_c = 50.0;
    CHECK(hal_evaluate_state(&h, HAL_FAULT_VIBRATION_HIGH) == HAL_STATE_DEGRADED,
          "sensor fault -> DEGRADED");
    CHECK(hal_evaluate_state(&h, HAL_FAULT_BUS_UNDERVOLT) == HAL_STATE_SAFE,
          "undervoltage -> SAFE");

    h.memory_ok = 0;
    CHECK(hal_evaluate_state(&h, 0) == HAL_STATE_FAULT, "memory failure -> FAULT");
}

static void test_watchdog_and_crc(void) {
    hal_health_t h;
    memset(&h, 0, sizeof(h));
    const uint32_t before = h.watchdog_kicks;
    hal_watchdog_kick(&h);
    CHECK(h.watchdog_kicks == before + 1, "watchdog kick counts");
    CHECK(hal_watchdog_expired(&h, 0.5, 1.0) == 0, "watchdog not expired");
    CHECK(hal_watchdog_expired(&h, 1.5, 1.0) == 1, "watchdog expired");

    /* CRC-32 check value ("123456789"). */
    CHECK(hal_crc32("123456789", 9) == 0xCBF43926u, "crc32 check value");
}

static void test_isa_and_body_dynamics(void) {
    double tc = 0.0, p = 0.0, rho = 0.0, a = 0.0;
    hal_isa_atmosphere(0.0, 15.0, &tc, &p, &rho, &a);
    CHECK(fabs(tc - 15.0) < 1e-6, "isa sea level temp");
    CHECK(fabs(p - 1013.25) < 1e-3, "isa sea level pressure");
    CHECK(fabs(rho - 1.225) < 0.005, "isa sea level density");
    CHECK(fabs(a - 340.29) < 0.1, "isa sea level speed of sound");

    double tc15 = 0.0, p15 = 0.0, tc30 = 0.0, p30 = 0.0;
    hal_isa_atmosphere(15000.0, 15.0, &tc15, &p15, NULL, NULL);
    hal_isa_atmosphere(30000.0, 15.0, &tc30, &p30, NULL, NULL);
    CHECK(tc15 > -70.0 && tc15 < -50.0, "isa 15km stratosphere temp > -70 C");
    CHECK(p15 > 100.0 && p15 < 140.0, "isa 15km stratosphere pressure");
    CHECK(tc30 > -70.0 && tc30 > tc15, "isa 30km warming temp > -70 C");
    CHECK(p30 > 5.0 && p30 < 20.0 && p30 < p15, "isa 30km stratosphere pressure");

    /* Cold sea-level ambient must still stay > -70 C up to 50 km. */
    double tc_cold = 0.0, p50 = 0.0;
    hal_isa_atmosphere(50000.0, -30.0, &tc_cold, &p50, NULL, NULL);
    CHECK(tc_cold > -70.0, "isa 50km cold day > -70 C");

    hal_calibration_t cal;
    hal_default_calibration(&cal);
    hal_health_t health;
    hal_boot_diagnostics(&cal, &health, 15.0);

    hal_truth_t t = sample_truth();
    t.has_body_dynamics = 1;
    t.pitch_deg = 0.0;
    t.roll_deg = 0.0;
    t.body_accel_mps2[0] = 0.0;
    t.body_accel_mps2[1] = 0.0;
    t.body_accel_mps2[2] = 9.80665;
    t.body_rates_deg_s[0] = 0.0;
    t.body_rates_deg_s[1] = 0.0;
    t.body_rates_deg_s[2] = 0.0;

    hal_reading_t r;
    hal_init(101);
    hal_read(&t, &cal, &health, HAL_FAULT_NONE, &r);
    CHECK(fabs(r.accel_mps2[0]) < 0.25 && fabs(r.accel_mps2[1]) < 0.25,
          "body dynamics pad lateral accel ~0");
    CHECK(fabs(r.accel_mps2[2] - 9.80665) < 0.25, "body dynamics pad +1g");
    CHECK(fabs(r.gyro_deg_s[2]) < 0.3, "body dynamics pad gyro ~0");

    /* Non-zero body dynamics + tilted magnetometer preserves norm. */
    t.pitch_deg = 25.0;
    t.roll_deg = 15.0;
    t.body_accel_mps2[0] = 4.5;
    t.body_accel_mps2[1] = -2.0;
    t.body_accel_mps2[2] = 35.0;
    t.body_rates_deg_s[0] = 12.0;
    t.body_rates_deg_s[1] = -8.0;
    t.body_rates_deg_s[2] = 3.0;
    hal_init(101);
    hal_read(&t, &cal, &health, HAL_FAULT_NONE, &r);
    CHECK(fabs(r.accel_mps2[0] - 4.5) < 0.25 && fabs(r.accel_mps2[2] - 35.0) < 0.25,
          "body dynamics accel observed");
    CHECK(fabs(r.gyro_deg_s[0] - 12.0) < 0.3 && fabs(r.gyro_deg_s[1] + 8.0) < 0.3,
          "body dynamics gyro observed");
    const double mag_norm = sqrt(r.mag[0] * r.mag[0] + r.mag[1] * r.mag[1] +
                                 r.mag[2] * r.mag[2]);
    CHECK(fabs(mag_norm - sqrt(0.42 * 0.42 + 0.91 * 0.91)) < 0.02,
          "tilted mag norm preserved");
}

static void test_rangefinders(void) {
    hal_calibration_t cal;
    hal_default_calibration(&cal);
    hal_health_t health;
    hal_boot_diagnostics(&cal, &health, 15.0);
    hal_reading_t r;

    /* 30m AGL above 1000m terrain, upright, low Mach -> all 3 return ~30m. */
    hal_truth_t t = sample_truth();
    t.ground_elevation_m = 1000.0;
    t.altitude_m = 1030.0;
    t.speed_mps = 10.0;
    t.pitch_deg = 0.0;
    t.roll_deg = 0.0;
    hal_init(77);
    hal_read(&t, &cal, &health, HAL_FAULT_NONE, &r);
    CHECK(fabs(r.lidar_m - 30.0) < 1.0, "lidar returns AGL");
    CHECK(fabs(r.sonar_m - 30.0) < 1.0, "sonar returns AGL");
    CHECK(fabs(r.radar_m - 30.0) < 2.0, "radar returns AGL");

    /* Sonar cone cutoff (>22 deg) while lidar (<=35) and radar (<=45) stay active. */
    t.roll_deg = 25.0;
    hal_init(77);
    hal_read(&t, &cal, &health, HAL_FAULT_NONE, &r);
    CHECK(r.sonar_m == 0.0, "sonar cone cutoff >22 deg");
    CHECK(r.lidar_m > 30.0, "lidar slant active at 25 deg");
    CHECK(r.radar_m > 30.0, "radar slant active at 25 deg");

    /* Lidar cone cutoff (>35 deg) while radar stays active. */
    t.roll_deg = 0.0;
    t.pitch_deg = 40.0;
    hal_init(77);
    hal_read(&t, &cal, &health, HAL_FAULT_NONE, &r);
    CHECK(r.sonar_m == 0.0 && r.lidar_m == 0.0, "lidar+sonar cone cutoff at 40 deg");
    CHECK(r.radar_m > 35.0, "radar slant active at 40 deg");

    /* Radar cone cutoff (>45 deg). */
    t.pitch_deg = 50.0;
    hal_init(77);
    hal_read(&t, &cal, &health, HAL_FAULT_NONE, &r);
    CHECK(r.radar_m == 0.0 && r.lidar_m == 0.0 && r.sonar_m == 0.0,
          "all rangefinders cut off at 50 deg");

    /* Sonar Mach cutoff (>=0.25) at low altitude. */
    t.pitch_deg = 0.0;
    t.altitude_m = 1020.0;
    t.speed_mps = 120.0;
    hal_init(77);
    hal_read(&t, &cal, &health, HAL_FAULT_NONE, &r);
    CHECK(r.mach >= 0.25 && r.sonar_m == 0.0, "sonar Mach cutoff >= 0.25");
    CHECK(r.lidar_m > 10.0 && r.radar_m > 10.0, "lidar and radar active at Mach 0.35");

    /* Lidar fog cutoff (>96% humidity & >150m slant) and ceiling cutoffs. */
    t.speed_mps = 10.0;
    t.altitude_m = 1200.0; /* 200m AGL */
    t.humidity_pct = 98.0;
    hal_init(77);
    hal_read(&t, &cal, &health, HAL_FAULT_NONE, &r);
    CHECK(r.lidar_m == 0.0 && r.radar_m > 150.0, "lidar fog cutoff >96% humidity & >150m");

    t.humidity_pct = 45.0;
    t.altitude_m = 7000.0; /* 6000m AGL: > 4990m lidar ceiling */
    hal_init(77);
    hal_read(&t, &cal, &health, HAL_FAULT_NONE, &r);
    CHECK(r.lidar_m == 0.0 && r.radar_m > 5000.0, "lidar ceiling cutoff");

    t.altitude_m = 22000.0; /* 21000m AGL: > 19950m radar ceiling */
    hal_init(77);
    hal_read(&t, &cal, &health, HAL_FAULT_NONE, &r);
    CHECK(r.radar_m == 0.0, "radar ceiling cutoff");
}

int main(void) {
    test_calibration();
    test_readings();
    test_faults();
    test_health_model();
    test_watchdog_and_crc();
    test_isa_and_body_dynamics();
    test_rangefinders();
    if (failures) {
        printf("%d C HAL test(s) failed\n", failures);
        return 1;
    }
    printf("C HAL tests passed\n");
    return 0;
}
