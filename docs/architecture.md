# Architecture

## 1. Three separations that drive the design

**Simulated hardware vs software.** Every measurement crosses `hal.h`.
Above it, nothing knows whether a real driver or the simulator produced a
sample. A board port replaces the four `hal_*` functions; the twin,
validator, recorder and analytics are untouched.

**Chip core vs station tools.** C (HAL) and Rust (validation/security)
are dependency-free and portable to a target. C++ (twin), Python, Go,
Java and TypeScript run on the host. Python and Java cannot run on a bare
MCU, so they are not described as firmware.

**Producer vs validator.** The engine emits records; independent readers
re-validate them. Rust, Java, Go and TypeScript each parse the same CSV
with generated indexes, so agreement between them is meaningful evidence
rather than a single implementation checking itself.

## 2. Data flow

```
schemas/telemetry.fields.json
        │  codegen (TypeScript)
        ▼
 C header · Rust module · Python module · Go file · Java class · TS module
        │
 OSM extract ──> osm_ingest.py ──> SQLite grid ──> scenario anchors
 scenario JSON ──> C++ DigitalTwin (SimClock + kinematics + EventEngine)
                        │ hal_truth_t
                        ▼
                 C HAL sensors (noise, calibration, power/thermal, faults)
                        │ hal_reading_t
                        ▼
        CSV/JSONL rows ──> Rust validate ──> SQLite · analytics · reports
                        │                 └─> Java / Go / TS cross-checks
                        └─> binary replay (TSR1) ──> replay/compare
```

## 3. Time and determinism

`SimClock` is the only writer of timestamps. It advances by
`step_us × accelerate` per record and asserts monotonicity. The C RNG is
xorshift64*, seeded per run, so the same scenario and seed reproduce the
same bytes on any platform. No wall clock, `/proc` or OS entropy enters
simulation output — randomness is confined to key/nonce generation in the
Rust tooling.

Why it matters: replay comparison, the 50-run soak and cross-language
agreement are only meaningful if two runs are supposed to be identical.

## 4. State machine and health model

```
BOOT ──boot diagnostics ok──> NOMINAL ──sensor fault/voltage sag──> DEGRADED
  │                              │                                    │
  └──any test failed──> FAULT    └──low battery/overtemp/undervolt──> SAFE
                                       └──fault window cleared──> RECOVERED
```

- **Boot diagnostics** (`hal_boot_diagnostics`): calibration bounds,
  memory CRC, watchdog counter movement, sensor plausibility, 64-bit clock
  round-trip, power rails. A failure yields `FAULT`, never a silent pass.
- **Power**: `P = 4 W + 18 W × load`, minus a simulated source
  (`recharge_watts`), integrated over a 120 Wh pack. Without a source a
  24-hour run correctly ends in `SAFE`; with the default 10 W source it
  ends near 58 %.
- **Thermal**: first-order lag toward `ambient + 12 °C × (0.35 + 0.65 × load)`.
- **RAM**: load-driven working set with a stable baseline so leak tooling
  can distinguish real growth from normal variation.
- **Watchdog**: explicit kick counter; the engine also refuses to emit a
  non-monotonic clock (`exit 3`).

All of this is deterministic and testable on the host without hardware.

## 5. Events, faults and lifecycle

`EventEngine` owns fault *schedules*; the HAL owns their physical effect.
A record always carries the `faults` bitmask that explains it, so an
anomaly can be tied to an injected condition instead of guessed at.
`ComponentRegistry` maps faults onto subsystem states
(gnss/imu/environment/power) and records transitions, which is what a
debrief needs: *which subsystem degraded, when, and for how long*.

## 6. Recorder and replay

`Recorder` writes `TSR1`: magic, version, CSV header, then fixed-layout
records with explicit little-endian encoding (no struct memcpy, so a
packed 32-bit target and a 64-bit host agree). Replay re-emits CSV
without re-simulating; `compare` proves byte equality. State
reconstruction is therefore file-driven.

## 7. Security boundary

`rust-guard` is the trust boundary between simulation and storage:

1. **Validate** every row against generated bounds and monotonicity.
2. **Seal** telemetry with ChaCha20-Poly1305 AEAD (envelope format 2; legacy AES-256-CTR + HMAC-SHA256 stays readable read-only).
3. **Audit** with a SHA-256 hash chain that detects edits, removals and
   reordering.
4. **Frame** internal messages with schema version, sequence and HMAC so
   loss and forgery are explicit errors.

Construction and limitations: [security.md](security.md).

## 8. Porting to a custom motherboard

Implement in a BSP:

```c
void hal_init(uint64_t seed);
void hal_default_calibration(hal_calibration_t *cal);
int  hal_calibration_errors(const hal_calibration_t *cal);
uint32_t hal_crc32(const void *data, size_t len);
int  hal_boot_diagnostics(const hal_calibration_t *cal, hal_health_t *h, double ambient);
void hal_health_step(hal_health_t *h, double dt_s, double load_pct, uint32_t faults);
void hal_watchdog_kick(hal_health_t *h);
int  hal_watchdog_expired(const hal_health_t *h, double elapsed_s, double budget_s);
uint32_t hal_evaluate_state(const hal_health_t *h, uint32_t faults);
void hal_read(const hal_truth_t *t, const hal_calibration_t *cal,
              const hal_health_t *h, uint32_t faults, hal_reading_t *out);
```

Replace the RNG/noise in `sensors.c` with driver reads, map driver errors
into `hal_reading_t.error` and clear `valid`, and keep the `faults`
bitmask semantics for injected/derived conditions. Nothing above the HAL
changes.

## 9. Guidance, maps, panels and devices (v3)

- **Flight computer & Plant** (`guidance.cpp`): 3-DOF ENU->WGS84 translation + 3-axis pitch/yaw/roll attitude dynamics, 3-band ISA atmosphere (0-50 km), transonic Cd(Mach) aerodynamics, Dryden gusts, drag-aware predictive apogee control, and two-stage reefed parachute recovery. Bounded PD + integral TVC, geofence/over-g governor. It emits *requests* only; `actuators.c` enforces disarmed refusal, slew/range limits and a latched abort that also works while disarmed (recovery is safety-positive).
- **Maps**: `tools/osm_fetch.py` downloads real regional PBFs;
  `tools/osm_pbf.py` decodes them with the standard library and
  `osm_ingest.py` builds a cell-indexed SQLite anchor table. Full world is
  covered by region: the panel menu downloads only the extract you pick.
- **Panel**: six debounced actions, configurable windows, driven through
  the real C code by `panel-sim`.
- **Devices & Firmware**: signed newline-JSON link for lidar/sonar/radar/ESP32/Arduino
  classes (including shipped Arduino & ESP32 sketches with non-blocking sonar ISRs, TF-Luna lidar, FMCW radar, and auto-probed BMP280/MPU-6050 sensors), verified by a Go client and backend polling.
- **Console**: `tools/vinograd.py` is a command-line UI only (map → anchor
  → mission → validation → report). There is still no graphical dashboard.

## 10. Known limits

- The C++ twin integrates a spherical-Earth dead-reckoning model for
  simulated truth only; it is not a navigation solution and is never
  exported as one.
- The analytics baseline is deterministic heuristics, not trained models;
  backends are detected and reported, not silently substituted.
- Transport adapters (gRPC/MQTT/Kafka/Redis) are specified by the
  Protobuf contract and frame format but not implemented; no broker
  behaviour is simulated.

