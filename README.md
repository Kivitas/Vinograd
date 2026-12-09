# vinograd · виноград

**A ground-based simulation of a missile**, built to test guidance, telemetry, mapping, and hardware links.
Copyright (C) 2026 kivitas. Licensed under **LGPL-3.0-or-later** (see [LICENSE](LICENSE)).

> ## ⚠ EXPERIMENT — NOT FLIGHT SOFTWARE
>
> This project is a **simulation of a missile**. It is not
> flight-certified, not reviewed by a range safety authority, and not
> validated against a real vehicle.
>
> Because the actuator layer can drive real pins (Linux PWM/GPIO and
> ESP32/Arduino serial nodes) and allows disabling software interlocks
> (`--interlocks none`), **do not use this to launch or control a real
> missile without independent safety review, qualified supervision, and a
> licensed range.** See [LICENSE](LICENSE) for the full `NOTICE FOR
> AEROSPACE / ROCKET USE`.

---

## What this project does (in plain English)

1. **Picks a real-world launch site from OpenStreetMap** — browse by continent → country → region and download *only* the map you choose (no 89 GB planet download). It indexes places, runways, peaks, and elevation (`ele`) locally in SQLite.
2. **Simulates an missile flight** — runs a closed-loop 3-DOF + 3-axis missile model (gravity turn, TVC pitch & yaw, active fin roll damping, drag-aware apogee targeting, and a two-stage drogue + main parachute).
3. **Simulates onboard sensors & faults** — produces deterministic IMU, magnetometer, barometer, GNSS, and slant-range **lidar / sonar / radar** readings with explicit fault injection.
4. **Checks everything independently** — logs telemetry (36 fields) and actuator commands (13 fields), then verifies them with separate Rust, TypeScript, Java, Go, and Python checkers.
5. **Works on a small display with 4 physical buttons** — includes a dropdown console (`make panel`) designed for a headless board on Ethernet with `UP / DOWN / SELECT / BACK` buttons.
6. **Optional hardware output** — defaults to `null` (simulation only), or streams CRC-checked `VG1` frames to ESP32 / Arduino Uno nodes or Linux sysfs PWM/GPIO pins.

---

## Quick start

Prerequisites: `make`, `gcc`/`g++`, Rust, Go 1.22+, JDK 17, Node 20+/npm, Python 3.10+.

```bash
make            # generate schemas and build all 8 languages
make test       # run all unit, self, CRC, and cross-language integration tests
make acceptance # run the 11-part stress, crash, memory, and soak suite
```

### Run a simulated missile flight

**4-button dropdown menu** (for terminal or small 16×2 / 20×4 LCD + GPIO):
```bash
python3 tools/vinograd.py menu        # or: make panel
```

**Single-command flight** (Monaco map + 90 s guided flight + full report):
```bash
python3 tools/vinograd.py map-load region:monaco
python3 tools/vinograd.py run --anchor 43.7384,7.4246 --duration 90 --guidance --arm --name monaco-flight
```

Outputs are written to `build/vinograd/`:
- `telemetry.csv` — 36-channel sensor + flight-dynamics log
- `actuator.csv` — post-interlock, slew-limited actuator commands
- `track.geojson` — 3D flight path (`[lon, lat, alt_m]`), flight-phase markers (`PAD`, `LIFTOFF`, `MAX_Q`, `MECO`, `APOGEE`, `CHUTE_DEPLOY`, `LANDED`), and nearby OSM landmarks
- `events.json`, `analysis.json`, `report.md`, `report.pdf`

---

## Key features

### 1. Guided flight & interlocks
- **Flight computer** ([`guidance.cpp`](simulation/cpp-engine/src/guidance.cpp)) commands thrust, TVC pitch/yaw, fin roll, and parachute deployment through the **actuator HAL** ([`actuators.c`](firmware-core/c-hal/src/actuators.c)), which enforces rate/slew limits and safety latches before the physics plant moves.
- **Interlock profiles**:
  - `--interlocks full` *(default)*: requires `--arm`, nominal health, geofence, and over-g limits.
  - `--interlocks none`: disables software gates so the simulated missile arms immediately and flies the full envelope.
- **Atmosphere & recovery**: 3-band ISA atmosphere (`0–50 km`), transonic drag curve, deterministic Dryden wind gusts, and reefed drogue + main parachutes.

### 2. Local maps & small-panel UI
- **Download only what you pick**: [`osm_catalog.py`](tools/osm_catalog.py) + [`osm_fetch.py`](tools/osm_fetch.py) browse Geofabrik's regional index with HTTP-Range resume and MD5 verification.
- **Ways + elevation**: [`osm_pbf.py`](tools/osm_pbf.py) decodes nodes, aeroways, peaks, towers, and named ways (with `ele` tags) using Python's standard library alone (`osmium` is optional).
- **Panel UI**: `python3 tools/vinograd.py menu --gpio auto --size 20x4` supports hardware buttons, persistent settings, and a live `Hardware -> Monitor peripherals` screen. See [docs/panel.md](docs/panel.md) and [docs/maps.md](docs/maps.md).

### 3. Radar, lidar, sonar & hardware nodes
- **Simulated rangefinders** ([`sensors.c`](firmware-core/c-hal/src/sensors.c)): slant-range AGL models with beam-cone cutoffs, Mach washout (sonar), humidity attenuation (lidar), and SNR noise (radar).
- **Node firmware** (`firmware/esp32/vinograd_node/` & `firmware/arduino/vinograd_node/`): non-blocking sonar echo ISRs, TF-Luna lidar (`Serial2`), FMCW/LD2410 radar (`Serial1`), and auto-probed I2C BMP280 barometer + MPU-6050 IMU.
- **Bidirectional serial & Linux sysfs**: `sim-engine` polls node JSON telemetry (`btn_arm`, `btn_abort`, range/env sensors) and supports `--realtime` pacing for bench runs. See [docs/hardware.md](docs/hardware.md).

---

## Languages & architecture

`schemas/telemetry.fields.json` (36 fields) and `schemas/actuator.fields.json` (13 fields) generate matching definitions across all 8 languages (`make schema-check` verifies they stay in sync):

| Language | Role | Verified by |
|---|---|---|
| **C** | Sensor HAL, ISA atmosphere, actuator slew/interlocks, panel debounce, serial/Linux backends | `test_sensors`, `test_backend`, `test_linux_backend` |
| **C++** | Digital twin, 3-DOF+3-axis flight plant, guidance, `TSR1` binary replay, CLI | `sim-engine selftest` (54 checks), integration, acceptance |
| **Rust** | Strict telemetry & actuator validators, AES-256-CTR + HMAC sealing, audit hash chain | `cargo test` (13), `rust-guard selftest` |
| **Python** | CLI console, 4-button panel UI, OSM fetch/PBF/SQLite, scenario generator, analytics, PDF reports | 51 `unittest` tests, integration |
| **Go** | Process supervisor, telemetry aggregator, signed `go-link` device client | `go-orchestrator selfcheck`, `go-link` |
| **Java** | Independent telemetry report, RBAC, audit, flight-authority checks | `java-selftest` (16 checks) |
| **TypeScript** | Cross-language codegen, telemetry & actuator validators, CI gate | `schema-check`, integration |
| **SQL** | SQLite grid map index (`osm_features`) and mission storage (`vinograd.sqlite`) | `PRAGMA integrity_check` |

---

## Repository layout

```
firmware-core/c-hal/          C HAL, sensors, actuators, buttons, serial/Linux backends
firmware-core/rust-guard/     Rust validators, encryption, and audit chain
firmware/                     ESP32 & Arduino Uno node sketches (VG1 protocol)
simulation/cpp-engine/        C++ simulation engine, flight computer, and plant
simulation/python-scenarios/  Scenario generator with optional map elevation/wind coupling
tools/                        vinograd CLI, 4-button panel UI, OSM fetch/PBF/ingest, reports
host-services/                Go orchestrator & link client, Java supervisory, TypeScript tooling
schemas/                      JSON field contracts, SQL schema, protobuf definitions
tests/                        Unit, integration, CRC parity, dependency audit, acceptance tests
config/                       Panel button & hardware BSP JSON configs
docs/                         Architecture, guidance, maps, panel, hardware, security docs
```

---

## Licence

**LGPL-3.0-or-later** — Copyright (C) 2026 kivitas.
See [LICENSE](LICENSE) for the full GNU Lesser General Public License v3 and the mandatory **NOTICE FOR AEROSPACE / ROCKET USE**.
