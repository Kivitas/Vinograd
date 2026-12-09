/*
 * hal.h - Simulated hardware-abstraction layer (HAL) contract.
 *
 * This header is the porting boundary for a custom motherboard. The
 * host build implements it with simulated sensors; a board support
 * package implements the same functions over real drivers without any
 * change to the C++ twin, Rust validator or host tools.
 *
 * Safety: this layer only *produces measurements and health state*.
 * There is no actuator, motor or control-command interface anywhere,
 * by design: this is a ground-based demonstrator, not flight software
 * for a real vehicle.
 *
 * Field layout and ranges come from telemetry_fields.h (generated from
 * schemas/telemetry.fields.json). Do not duplicate column numbers.
 */
#ifndef HAL_H
#define HAL_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* --- fault injection: bit i is a documented, data-visible condition --- */
#define HAL_FAULT_NONE           0u
#define HAL_FAULT_ACCEL_BIAS     (1u << 0)
#define HAL_FAULT_GYRO_STUCK     (1u << 1)
#define HAL_FAULT_GNSS_OUTAGE    (1u << 2)
#define HAL_FAULT_GNSS_JUMP      (1u << 3)
#define HAL_FAULT_TEMP_SPIKE     (1u << 4)
#define HAL_FAULT_VIBRATION_HIGH (1u << 5)
#define HAL_FAULT_CORRUPT_NAN    (1u << 6)
#define HAL_FAULT_BUS_UNDERVOLT  (1u << 7)
#define HAL_FAULT_KNOWN_MASK     0xffu

/* --- system states (mirrored by telemetry column sys_state) --- */
#define HAL_STATE_BOOT     0u
#define HAL_STATE_NOMINAL  1u
#define HAL_STATE_DEGRADED 2u
#define HAL_STATE_SAFE     3u
#define HAL_STATE_FAULT    4u
#define HAL_STATE_RECOVERY 5u

/* Boot self-test results, one bit per subsystem. */
#define HAL_BOOT_CALIBRATION  (1u << 0)
#define HAL_BOOT_MEMORY       (1u << 1)
#define HAL_BOOT_WATCHDOG     (1u << 2)
#define HAL_BOOT_SENSORS      (1u << 3)
#define HAL_BOOT_CLOCK        (1u << 4)
#define HAL_BOOT_POWER        (1u << 5)
#define HAL_BOOT_ALL          0x3fu

/* Calibration record. Scales are multipliers, biases additive. */
typedef struct {
    double accel_scale[3];
    double accel_bias[3];   /* m/s^2 */
    double gyro_scale[3];
    double gyro_bias[3];    /* deg/s */
} hal_calibration_t;

/* Derated power/thermal state of the simulated board. */
typedef struct {
    double battery_pct;
    double bus_voltage_v;
    double cpu_temp_c;
    double ram_used_pct;
    double ambient_temp_c;
    double recharge_watts;   /* simulated power source (solar/alternator) */
    uint32_t boot_tests;     /* HAL_BOOT_* bitmask of PASSED tests */
    uint32_t watchdog_kicks;
    uint32_t state;          /* HAL_STATE_* */
    uint32_t memory_crc;     /* CRC32 of calibration shadow copy */
    int memory_ok;           /* 0 = integrity failure detected */
} hal_health_t;

/* Ground-truth state from the digital twin. Sensors observe only this. */
typedef struct {
    double lat_deg;
    double lon_deg;
    double altitude_m;
    double heading_deg;
    double speed_mps;
    double vertical_speed_mps;
    double turn_rate_deg_s;
    double pitch_deg;        /* body pitch from vertical (guidance plant) */
    double roll_deg;
    double thrust_n;         /* simulated thrust actually produced */
    double mass_kg;          /* dry + remaining propellant */
    double ambient_temp_c;
    double humidity_pct;
    uint64_t timestamp_us;
    uint32_t satellites;
    double gnss_hdop;
    double load_pct;         /* 0..100 simulated compute load */
    double ground_elevation_m;
    double wind_speed_mps;
    double body_accel_mps2[3];
    double body_rates_deg_s[3];
    uint8_t has_body_dynamics;
} hal_truth_t;

/* One simulated telemetry sample. IMU arrays are body-frame x/y/z. */
typedef struct {
    uint64_t timestamp_us;
    double lat_deg;
    double lon_deg;
    double altitude_m;
    double gnss_hdop;
    int32_t satellites;
    double accel_mps2[3];
    double gyro_deg_s[3];
    double mag[3];
    double temp_c;
    double pressure_hpa;
    double humidity_pct;
    double vibration_mm_s;
    double battery_pct;
    double bus_voltage_v;
    double cpu_temp_c;
    double ram_used_pct;
    double lidar_m;          /* simulated range sensor returns, 0 = no return */
    double sonar_m;
    double radar_m;
    /* Flight-dynamics channels: derived from the simulated plant, logged
     * next to the sensors so a debrief can correlate guidance to physics. */
    double vertical_speed_mps;
    double pitch_deg;
    double roll_deg;
    double thrust_n;
    double mass_kg;
    double mach;
    double dynamic_pressure_pa;
    uint32_t sys_state;
    uint32_t faults;
    int valid;               /* 0 when the sample is known-corrupt */
    char error[64];          /* structured reason when valid == 0 */
} hal_reading_t;

/* Deterministic RNG (xorshift64*): same seed => same stream everywhere. */
void hal_init(uint64_t seed);

void hal_default_calibration(hal_calibration_t *cal);

/* Count invalid calibration entries (0 == sane). Rejects NaN/inf,
 * scales outside [0.5,1.5], accel bias > 2 m/s^2, gyro bias > 5 deg/s. */
int hal_calibration_errors(const hal_calibration_t *cal);

/* CRC-32/ISO-HDLC (zlib polynomial, reflected, init/xor 0xFFFFFFFF).
 * Used for memory-integrity shadows and audit records. */
uint32_t hal_crc32(const void *data, size_t len);

/* Run boot diagnostics. Returns the number of FAILED tests and fills
 * health->boot_tests with the passed-bit mask. Never "passes" silently:
 * a bad calibration or a damaged memory shadow fails loudly. */
int hal_boot_diagnostics(const hal_calibration_t *cal, hal_health_t *health,
                         double ambient_temp_c);

/* Advance thermal/power/RAM state by dt_s at the given compute load.
 * Deterministic: no wall-clock, no /proc, no OS dependency. */
void hal_health_step(hal_health_t *health, double dt_s, double load_pct,
                     uint32_t faults);

/* Watchdog: kick in the main loop, then check the elapsed budget. */
void hal_watchdog_kick(hal_health_t *health);
int hal_watchdog_expired(const hal_health_t *health, double elapsed_since_kick_s,
                         double budget_s);

/* Pure state decision from health + active faults. */
uint32_t hal_evaluate_state(const hal_health_t *health, uint32_t faults);

/* 3-band ISA atmosphere model (troposphere, tropopause, lower stratosphere). */
void hal_isa_atmosphere(double alt_m, double ambient_sea_temp_c,
                        double *temp_c, double *pressure_hpa,
                        double *rho_kg_m3, double *speed_of_sound_mps);

/* Simulate one sample. `health` may be NULL only for isolated unit tests. */
void hal_read(const hal_truth_t *truth, const hal_calibration_t *cal,
              const hal_health_t *health, uint32_t faults,
              hal_reading_t *out);

#ifdef __cplusplus
}
#endif
#endif /* HAL_H */
