/*
 * sensors.c - simulated sensor physics (IMU, GNSS, magnetometer,
 * environment) behind hal.h.
 *
 * Reasoning about the models:
 *  - Gravity is the dominant body-z term; a coordinated turn produces
 *    a genuine centripetal body-y term (v * omega), so consistency
 *    checks downstream have real physics to test against.
 *  - Pressure uses the ISA barometric formula; temperature uses the
 *    standard lapse rate. Both are first-order, not flight-grade.
 *  - Noise is Irwin-Hall (sum of 12 uniforms, re-centred), integer-RNG
 *    driven, so a seed reproduces byte-identical output on any target.
 *  - Faults are explicit inputs and mirrored in the faults bitmask;
 *    nothing bad is ever injected invisibly.
 */
#include "hal.h"

#include <math.h>
#include <string.h>

#define HAL_PI 3.14159265358979323846

static uint64_t g_rng_state = 0x9E3779B97F4A7C15ull;

static uint64_t rng_next(void) {
    uint64_t x = g_rng_state;
    x ^= x >> 12;
    x ^= x << 25;
    x ^= x >> 27;
    g_rng_state = x;
    return x * 0x2545F4914F6CDD1Dull;
}

static double rng_uniform(void) {
    return (double)(rng_next() >> 11) * (1.0 / 9007199254740992.0);
}

static double rng_gauss(void) {
    double s = 0.0;
    for (int i = 0; i < 12; i++) s += rng_uniform();
    return s - 6.0;
}

void hal_init(uint64_t seed) {
    g_rng_state = seed ? seed : 0x9E3779B97F4A7C15ull;
}

void hal_default_calibration(hal_calibration_t *cal) {
    memset(cal, 0, sizeof(*cal));
    for (int i = 0; i < 3; i++) {
        cal->accel_scale[i] = 1.0;
        cal->gyro_scale[i] = 1.0;
    }
}

int hal_calibration_errors(const hal_calibration_t *cal) {
    int errors = 0;
    for (int i = 0; i < 3; i++) {
        const double as = cal->accel_scale[i], gs = cal->gyro_scale[i];
        const double ab = cal->accel_bias[i], gb = cal->gyro_bias[i];
        if (!isfinite(as) || as < 0.5 || as > 1.5) errors++;
        if (!isfinite(gs) || gs < 0.5 || gs > 1.5) errors++;
        if (!isfinite(ab) || fabs(ab) > 2.0) errors++;
        if (!isfinite(gb) || fabs(gb) > 5.0) errors++;
    }
    return errors;
}

void hal_isa_atmosphere(double alt_m, double ambient_sea_temp_c,
                        double *temp_c, double *pressure_hpa,
                        double *rho_kg_m3, double *speed_of_sound_mps) {
    const double h = isfinite(alt_m) ? alt_m : 0.0;
    const double t0_c = isfinite(ambient_sea_temp_c) ? ambient_sea_temp_c : 15.0;
    const double t11_c = fmax(-65.0, t0_c - 71.5);
    const double t11_k = t11_c + 273.15;
    const double p11 = 1013.25 * pow(1.0 - 2.25577e-5 * 11000.0, 5.25588);

    double tc = 0.0;
    double p_hpa = 0.0;
    if (h <= 11000.0) {
        tc = t0_c - 0.0065 * h;
        if (h > 0.0 && tc < -65.0) tc = -65.0;
        const double base = fmax(1e-6, 1.0 - 2.25577e-5 * h);
        p_hpa = 1013.25 * pow(base, 5.25588);
    } else if (h <= 20000.0) {
        tc = t11_c;
        p_hpa = p11 * exp(-9.80665 * (h - 11000.0) / (287.05 * t11_k));
    } else {
        const double p20 = p11 * exp(-9.80665 * (20000.0 - 11000.0) / (287.05 * t11_k));
        tc = t11_c + 0.001 * (h - 20000.0);
        const double t_k = fmax(1.0, tc + 273.15);
        p_hpa = p20 * pow(t_k / t11_k, -9.80665 / (287.05 * 0.001));
    }
    if (tc < -75.0) tc = -75.0;
    if (tc > 85.0) tc = 85.0;
    const double t_k = fmax(1.0, tc + 273.15);
    const double rho = (p_hpa * 100.0) / (287.05 * t_k);
    const double a = sqrt(1.4 * 287.05 * t_k);

    if (temp_c) *temp_c = tc;
    if (pressure_hpa) *pressure_hpa = p_hpa;
    if (rho_kg_m3) *rho_kg_m3 = rho;
    if (speed_of_sound_mps) *speed_of_sound_mps = a;
}

void hal_read(const hal_truth_t *truth, const hal_calibration_t *cal,
              const hal_health_t *health, uint32_t faults,
              hal_reading_t *out) {
    memset(out, 0, sizeof(*out));
    out->timestamp_us = truth->timestamp_us;
    out->faults = faults & HAL_FAULT_KNOWN_MASK;
    out->valid = 1;

    /* Environment: 3-band ISA atmosphere. */
    double isa_temp_c = 15.0;
    double isa_pressure_hpa = 1013.25;
    double isa_rho = 1.225;
    double isa_sound = 340.29;
    hal_isa_atmosphere(truth->altitude_m, truth->ambient_temp_c,
                       &isa_temp_c, &isa_pressure_hpa, &isa_rho, &isa_sound);

    const double temp = isa_temp_c + rng_gauss() * 0.15;
    const double pressure = fmin(1100.0, fmax(0.0, isa_pressure_hpa + rng_gauss() * 0.4));

    out->temp_c = temp + ((faults & HAL_FAULT_TEMP_SPIKE) ? 35.0 : 0.0);
    out->pressure_hpa = pressure;
    out->humidity_pct = truth->humidity_pct + rng_gauss() * 0.8;
    if (out->humidity_pct < 0.0) out->humidity_pct = 0.0;
    if (out->humidity_pct > 100.0) out->humidity_pct = 100.0;

    /* IMU. */
    if (truth->has_body_dynamics) {
        for (int i = 0; i < 3; i++) {
            out->accel_mps2[i] = truth->body_accel_mps2[i] * cal->accel_scale[i]
                                 + cal->accel_bias[i] + rng_gauss() * 0.03;
            out->gyro_deg_s[i] = truth->body_rates_deg_s[i] * cal->gyro_scale[i]
                                 + cal->gyro_bias[i] + rng_gauss() * 0.04;
        }
    } else {
        const double turn_rad = truth->turn_rate_deg_s * (HAL_PI / 180.0);
        const double raw_accel[3] = {0.0, truth->speed_mps * turn_rad, 9.80665};
        const double raw_gyro[3] = {rng_gauss() * 0.05, rng_gauss() * 0.05,
                                    truth->turn_rate_deg_s};
        for (int i = 0; i < 3; i++) {
            out->accel_mps2[i] = raw_accel[i] * cal->accel_scale[i]
                                 + cal->accel_bias[i] + rng_gauss() * 0.03;
            out->gyro_deg_s[i] = raw_gyro[i] * cal->gyro_scale[i]
                                 + cal->gyro_bias[i] + rng_gauss() * 0.04;
        }
    }
    if (faults & HAL_FAULT_ACCEL_BIAS) out->accel_mps2[0] += 2.5;
    if (faults & HAL_FAULT_GYRO_STUCK)
        out->gyro_deg_s[0] = out->gyro_deg_s[1] = out->gyro_deg_s[2] = 0.0;

    /* Magnetometer: heading rotation with fixed inclination, plus pitch/roll
     * rotation when body dynamics are active. */
    const double hdg = truth->heading_deg * (HAL_PI / 180.0);
    double mx = cos(hdg) * 0.42;
    double my = sin(hdg) * 0.42;
    double mz = 0.91;
    if (truth->has_body_dynamics) {
        const double p = truth->pitch_deg * (HAL_PI / 180.0);
        const double r = truth->roll_deg * (HAL_PI / 180.0);
        const double cp = cos(p), sp = sin(p);
        const double cr = cos(r), sr = sin(r);
        const double mx1 = mx * cp - mz * sp;
        const double my1 = my;
        const double mz1 = mx * sp + mz * cp;
        mx = mx1;
        my = my1 * cr + mz1 * sr;
        mz = -my1 * sr + mz1 * cr;
    }
    out->mag[0] = mx + rng_gauss() * 0.002;
    out->mag[1] = my + rng_gauss() * 0.002;
    out->mag[2] = mz + rng_gauss() * 0.002;

    /* Vibration. */
    double vib = 1.2 + fabs(rng_gauss()) * 0.4;
    if (faults & HAL_FAULT_VIBRATION_HIGH) vib *= 8.0;
    out->vibration_mm_s = vib;

    /* Health/power fields: copied from the simulated board state, never
     * randomly invented, so telemetry always matches the health model. */
    if (health) {
        out->battery_pct = health->battery_pct;
        out->bus_voltage_v = health->bus_voltage_v;
        out->cpu_temp_c = health->cpu_temp_c + rng_gauss() * 0.1;
        out->ram_used_pct = health->ram_used_pct;
        out->sys_state = health->state;
    } else {
        out->battery_pct = 100.0;
        out->bus_voltage_v = 28.0;
        out->cpu_temp_c = 40.0;
        out->ram_used_pct = 20.0;
        out->sys_state = HAL_STATE_NOMINAL;
    }

    /* Flight dynamics: ground-truth attitude/thrust copied from the plant,
     * then Mach and dynamic pressure from the 3-band ISA atmosphere. */
    out->vertical_speed_mps = truth->vertical_speed_mps;
    out->pitch_deg = truth->pitch_deg;
    out->roll_deg = truth->roll_deg;
    out->thrust_n = truth->thrust_n;
    out->mass_kg = truth->mass_kg;
    {
        const double speed = sqrt(truth->speed_mps * truth->speed_mps +
                                  truth->vertical_speed_mps * truth->vertical_speed_mps);
        out->mach = (isa_sound > 0.0) ? (speed / isa_sound) : 0.0;
        out->dynamic_pressure_pa = 0.5 * isa_rho * speed * speed;
    }

    /* Simulated range sensors (lidar / sonar / radar): slant range from AGL
     * with cone, Mach, fog/humidity, and ceiling cutoffs. RNG draws are
     * unconditional so branching never perturbs downstream noise. */
    {
        const double n_lidar = rng_gauss();
        const double n_sonar = rng_gauss();
        const double n_radar = rng_gauss();
        const double h_agl = fmax(0.0, truth->altitude_m - truth->ground_elevation_m);
        const double cos_tilt = fabs(cos(truth->pitch_deg * HAL_PI / 180.0) *
                                     cos(truth->roll_deg * HAL_PI / 180.0));
        const double tilt_deg = acos(fmin(1.0, cos_tilt)) * (180.0 / HAL_PI);
        const double slant = (cos_tilt > 0.1) ? (h_agl / cos_tilt) : 1e9;

        if (tilt_deg <= 35.0 && slant <= 4990.0 &&
            !(truth->humidity_pct > 96.0 && slant > 150.0)) {
            const double v = slant + (0.03 + 0.0002 * slant) *
                                     (1.0 + 0.005 * truth->humidity_pct) * n_lidar;
            out->lidar_m = fmin(4999.0, fmax(0.0, v));
        } else {
            out->lidar_m = 0.0;
        }

        if (tilt_deg <= 22.0 && slant <= 40.0 && out->mach < 0.25) {
            const double v = slant + (0.015 + 0.002 * slant) * n_sonar;
            out->sonar_m = fmin(100.0, fmax(0.0, v));
        } else {
            out->sonar_m = 0.0;
        }

        if (tilt_deg <= 45.0 && slant <= 19950.0) {
            const double v = slant + (0.25 + 0.0008 * slant) * n_radar;
            out->radar_m = fmin(19999.0, fmax(0.0, v));
        } else {
            out->radar_m = 0.0;
        }
    }

    /* GNSS: simulated fix only. No receiver, no RF, no guidance. */
    out->lat_deg = truth->lat_deg + rng_gauss() * 1e-6;
    out->lon_deg = truth->lon_deg + rng_gauss() * 1e-6;
    out->altitude_m = truth->altitude_m + rng_gauss() * 0.8;
    out->satellites = (int32_t)truth->satellites;
    out->gnss_hdop = truth->gnss_hdop;
    if (faults & HAL_FAULT_GNSS_OUTAGE) {
        out->satellites = 0;
        out->gnss_hdop = 999.0;
    }
    if (faults & HAL_FAULT_GNSS_JUMP) out->lon_deg += 0.5;

    if (faults & HAL_FAULT_CORRUPT_NAN) {
        out->accel_mps2[0] = NAN;
        out->valid = 0;
        strncpy(out->error, "corrupt_nan_injected", sizeof(out->error) - 1);
    }
}
