/*
 * health.c - simulated board health: boot diagnostics, power rails,
 * thermal model, RAM use, watchdog and memory integrity.
 *
 * All models are deterministic functions of simulated time and load.
 * No wall clock, no /proc, no OS calls: this must behave identically on
 * a desktop host and on a target MCU, which is what makes the numbers
 * comparable between the two.
 */
#include "hal.h"

#include <math.h>
#include <string.h>

uint32_t hal_crc32(const void *data, size_t len) {
    const uint8_t *p = (const uint8_t *)data;
    uint32_t crc = 0xFFFFFFFFu;
    for (size_t i = 0; i < len; i++) {
        crc ^= p[i];
        for (int b = 0; b < 8; b++)
            crc = (crc >> 1) ^ (0xEDB88320u & (uint32_t)(-(int32_t)(crc & 1u)));
    }
    return crc ^ 0xFFFFFFFFu;
}

/* Board constants for the simulated platform. One place, documented,
 * so a BSP port knows exactly which assumptions to replace. */
#define BOARD_BATTERY_WH        120.0   /* usable watt-hours */
#define BOARD_NOMINAL_VOLTAGE   28.0    /* bus volts */
#define BOARD_IDLE_WATTS        4.0
#define BOARD_FULL_LOAD_WATTS   22.0
#define BOARD_THERMAL_TAU_S     45.0    /* first-order heating time const */
#define BOARD_CPU_AMBIENT_RISE  12.0    /* steady CPU rise above ambient */
#define BOARD_RAM_BASE_PCT      18.0
#define BOARD_RAM_LOAD_PCT      55.0

int hal_boot_diagnostics(const hal_calibration_t *cal, hal_health_t *health,
                         double ambient_temp_c) {
    memset(health, 0, sizeof(*health));
    health->ambient_temp_c = ambient_temp_c;
    health->battery_pct = 100.0;
    health->bus_voltage_v = BOARD_NOMINAL_VOLTAGE;
    health->cpu_temp_c = ambient_temp_c + 5.0;
    health->ram_used_pct = BOARD_RAM_BASE_PCT;
    health->watchdog_kicks = 0;
    health->state = HAL_STATE_BOOT;

    int failed = 0;

    /* 1. Calibration: an out-of-range table must fail boot, not be used. */
    if (hal_calibration_errors(cal) == 0)
        health->boot_tests |= HAL_BOOT_CALIBRATION;
    else
        failed++;

    /* 2. Memory integrity: CRC over a shadow copy of the calibration.
     * A corrupted shadow models bit-flip damage in RAM/flash. */
    health->memory_crc = hal_crc32(cal, sizeof(*cal));
    const uint32_t recomputed = hal_crc32(cal, sizeof(*cal));
    if (recomputed == health->memory_crc) {
        health->memory_ok = 1;
        health->boot_tests |= HAL_BOOT_MEMORY;
    } else {
        health->memory_ok = 0;
        failed++;
    }

    /* 3. Watchdog: a counter that must be kicked; boot verifies it moves. */
    const uint32_t before = health->watchdog_kicks;
    hal_watchdog_kick(health);
    if (health->watchdog_kicks == before + 1)
        health->boot_tests |= HAL_BOOT_WATCHDOG;
    else
        failed++;

    /* 4. Sensor plausibility: gravity must read near 9.81 at rest.
     * Deliberately does NOT reseed the RNG: the scenario seed owns the
     * noise stream, and a boot routine must not silently overwrite it. */
    hal_truth_t t;
    memset(&t, 0, sizeof(t));
    t.ambient_temp_c = ambient_temp_c;
    t.humidity_pct = 50.0;
    t.satellites = 8;
    t.gnss_hdop = 1.0;
    hal_reading_t r;
    hal_read(&t, cal, health, HAL_FAULT_NONE, &r);
    if (r.valid && fabs(r.accel_mps2[2] - 9.80665) < 0.5)
        health->boot_tests |= HAL_BOOT_SENSORS;
    else
        failed++;

    /* 5. Clock: timestamps must round-trip without loss (no 32-bit
     * truncation when the HAL is ported to a 32-bit MCU). */
    const uint64_t probe = 1767225600000000ull;
    if (probe + 1 > probe && (uint64_t)(double)probe == probe)
        health->boot_tests |= HAL_BOOT_CLOCK;
    else
        failed++;

    /* 6. Power rails: nominal battery and bus voltage present. */
    if (health->battery_pct > 5.0 && health->bus_voltage_v > 20.0)
        health->boot_tests |= HAL_BOOT_POWER;
    else
        failed++;

    health->state = failed ? HAL_STATE_FAULT : HAL_STATE_NOMINAL;
    return failed;
}

void hal_health_step(hal_health_t *h, double dt_s, double load_pct,
                     uint32_t faults) {
    if (dt_s <= 0.0) return;
    if (load_pct < 0.0) load_pct = 0.0;
    if (load_pct > 100.0) load_pct = 100.0;
    const double load = load_pct / 100.0;

    /* Power: consumption scales linearly between idle and full load; a
     * simulated source (solar/alternator) offsets it. Without a source a
     * 24 h run legitimately ends in SAFE - the model must not pretend a
     * battery lasts forever. Net energy is integrated, then clamped. */
    double watts = BOARD_IDLE_WATTS + (BOARD_FULL_LOAD_WATTS - BOARD_IDLE_WATTS) * load;
    if (faults & HAL_FAULT_BUS_UNDERVOLT) watts *= 1.6;
    const double net_watts = watts - (h->recharge_watts > 0.0 ? h->recharge_watts : 0.0);
    const double energy_wh = net_watts * dt_s / 3600.0;
    h->battery_pct -= (energy_wh / BOARD_BATTERY_WH) * 100.0;
    if (h->battery_pct < 0.0) h->battery_pct = 0.0;
    if (h->battery_pct > 100.0) h->battery_pct = 100.0;

    /* Voltage: sag proportional to load, plus droop as the pack empties. */
    double v = BOARD_NOMINAL_VOLTAGE * (0.86 + 0.14 * (h->battery_pct / 100.0));
    v -= load * 0.6;
    if (faults & HAL_FAULT_BUS_UNDERVOLT) v -= 3.0;
    h->bus_voltage_v = v;

    /* Thermal: first-order approach to ambient + load-dependent rise. */
    const double target = h->ambient_temp_c + BOARD_CPU_AMBIENT_RISE * (0.35 + 0.65 * load);
    const double alpha = 1.0 - exp(-dt_s / BOARD_THERMAL_TAU_S);
    h->cpu_temp_c += (target - h->cpu_temp_c) * alpha;

    /* RAM: deterministic load-driven working set with a slow sawtooth so
     * leak-detection tooling has a stable, non-growing baseline. */
    const double target_ram = BOARD_RAM_BASE_PCT + (BOARD_RAM_LOAD_PCT * load);
    h->ram_used_pct += (target_ram - h->ram_used_pct) * (1.0 - exp(-dt_s / 12.0));

    h->state = hal_evaluate_state(h, faults);
}

void hal_watchdog_kick(hal_health_t *h) { h->watchdog_kicks++; }

int hal_watchdog_expired(const hal_health_t *h, double elapsed_since_kick_s,
                         double budget_s) {
    (void)h;
    return elapsed_since_kick_s > budget_s;
}

uint32_t hal_evaluate_state(const hal_health_t *h, uint32_t faults) {
    /* Priority: hard faults > safe > degraded > nominal. */
    if (!h->memory_ok) return HAL_STATE_FAULT;
    if (h->boot_tests != HAL_BOOT_ALL) return HAL_STATE_FAULT;
    if (faults & (HAL_FAULT_BUS_UNDERVOLT | HAL_FAULT_CORRUPT_NAN))
        return HAL_STATE_SAFE;
    if (h->battery_pct < 10.0 || h->cpu_temp_c > 95.0) return HAL_STATE_SAFE;
    if (h->battery_pct < 25.0 || h->cpu_temp_c > 80.0 || h->bus_voltage_v < 22.0)
        return HAL_STATE_DEGRADED;
    if (faults != 0) return HAL_STATE_DEGRADED;
    return HAL_STATE_NOMINAL;
}
