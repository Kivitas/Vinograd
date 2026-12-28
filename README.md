# vinograd · виноград

**A ground-based simulation of a missile**, built to test guidance, telemetry, mapping, and offline log review.
Copyright (C) 2026 kivitas. Licensed under **LGPL-3.0-or-later** (see [LICENSE](LICENSE)).

> ## ⚠ EXPERIMENT — NOT FLIGHT SOFTWARE
>
> This project is a **simulation of a missile**. It is not flight-certified,
> not reviewed by a range safety authority, and not validated against a real
> vehicle.
>
> **The default build has no hardware output.** It compiles only the `null`
> actuator backend. Software interlocks cannot be disabled (`--interlocks none`
> was removed in 4.0.0; see [docs/safety.md](docs/safety.md)).
>
> Serial and Linux sysfs output exist only in an opt-in hardware build and need
> `--hardware --ack "I have read docs/safety.md"` at an interactive TTY with
> full interlocks. **Do not use this to launch or control a real missile
> without independent safety review, qualified supervision, and a licensed
> range.** See [LICENSE](LICENSE) for the full `NOTICE FOR AEROSPACE / ROCKET
> USE` and [docs/safety.md](docs/safety.md) for the complete control list.

## Quick start · Offline log review

The offline reviewer needs Python 3.11+ and a browser. From a fresh checkout, run:

```bash
python3 tools/vinograd_offline.py view examples/offline --output build/offline-demo/review.html
```

Open `build/offline-demo/review.html` directly in your browser. The page includes the synthetic timeline, recorded channels, mock subsystem status, and fictional track. It runs from local files without a server, map tiles, or device access. Long recordings are stored at several downsampled resolutions (M4, so peaks and gaps stay visible) and the page picks the one that fits each chart's width; raw samples are embedded only when the page fits `--budget-mb` (default 16). Each chart says which resolution it is drawn from, and the recording summary is always computed from raw samples.

```bash
python3 tools/vinograd_offline.py export examples/offline --output build/offline-demo/report
python3 tools/vinograd_offline.py view examples/offline --strip-location --output build/offline-demo/share.html
```

Exports contain `report.json` (machine-readable, validated against [`schemas/report.schema.json`](schemas/report.schema.json)) plus CSV, Markdown, and PDF reports rendered from it. Output is byte-identical on rerun; set `SOURCE_DATE_EPOCH` to stamp a real date. Choose a new output directory name or reuse a previous Vinograd export; `--keep N` (default 3) keeps that many completed generations. Selection times are elapsed seconds from the first telemetry sample.

`--strip-location` removes the recorded track from the page or report, so a shared review does not publish coordinates. Demo bundles use synthetic coordinates.

To review a supported telemetry-only CSV, pass the file in place of `examples/offline`. To keep a completed local copy in SQLite, use `python3 tools/vinograd_offline.py import examples/offline --database build/offline-demo/runs.sqlite`.

Run `make offline-demo` to build the HTML and reports together, `make offline-test` for the Python checks, or `make offline-bench` for a synthetic performance baseline. See [the sample bundle](examples/offline), [the bundle format](docs/offline/bundle-format.md), [accessibility](docs/offline/accessibility.md), [privacy](docs/offline/privacy.md), and [the threat model](docs/threat-model.md).

For every option, the bundle checks, the benchmark targets and common error messages, see the [offline user guide](docs/offline/user-guide.md).

To include browser time to the first chart draw, use a Python environment with Playwright and supply a local Chromium executable with `python3 tools/vinograd_offline_benchmark.py --browser chromium --output build/offline-benchmark.json`.

## What this project does (in plain English)

1. **Picks a real-world launch site from OpenStreetMap** — browse by continent → country → region and download *only* the map you choose (no 89 GB planet download). It indexes places, runways, peaks, and elevation (`ele`) locally in SQLite.
2. **Simulates a missile flight** — runs a closed-loop 3-DOF + 3-axis missile model (gravity turn, TVC pitch & yaw, active fin roll damping, drag-aware apogee targeting, and a two-stage drogue + main parachute).
3. **Simulates onboard sensors & faults** — produces deterministic IMU, magnetometer, barometer, GNSS, and slant-range **lidar / sonar / radar** readings with explicit fault injection.
4. **Checks everything independently** — logs telemetry (36 fields) and actuator commands (13 fields), then verifies them with separate Rust, TypeScript, Java, Go, and Python checkers.
5. **Works on a small display with 4 physical buttons** — includes a dropdown console (`make panel`) designed for a headless board on Ethernet with `UP / DOWN / SELECT / BACK` buttons.
6. **Reviews recordings offline** — a single self-contained HTML page with charts, a shared timeline cursor, a track view, events, and data tables; no server and no network.

## Full project build

Prerequisites: `make`, `gcc`/`g++`, Rust, Go 1.22+, JDK 17, Node 20+/npm, Python 3.11+.

```bash
make            # generate schemas and build the default (simulation-only) binaries
make test       # unit, self, CRC, schema and cross-language integration tests
make hardware-test   # opt-in hardware build: serial/sysfs backends against a fake transport
make acceptance # run the 11-part stress, crash, memory, and soak suite
```

### Run a simulated flight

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

## Key features

### 1. Guided flight & interlocks
- **Flight computer** ([`guidance.cpp`](simulation/cpp-engine/src/guidance.cpp)) commands thrust, TVC pitch/yaw, fin roll, and parachute deployment through the **actuator HAL** ([`actuators.c`](firmware-core/c-hal/src/actuators.c)), which enforces rate/slew limits, hard clamps, a watchdog and safety latches before the physics plant moves.
- **Interlocks are always full** (single profile `full`): arming requires `--arm` (the simulated physical switch), nominal health, geofence, and over-g checks. `--interlocks none` was removed in 4.0.0 and exits with a tombstone message; see [UPGRADING.md](UPGRADING.md). Stored panel settings that say `"none"` load as `"full"` with a warning.
- **Atmosphere & recovery**: 3-band ISA atmosphere (`0–50 km`), transonic drag curve, deterministic Dryden wind gusts, and reefed drogue + main parachutes.

### 2. Local maps & small-panel UI
- **Download only what you pick**: [`osm_catalog.py`](tools/osm_catalog.py) + [`osm_fetch.py`](tools/osm_fetch.py) browse Geofabrik's regional index with HTTP-Range resume and MD5 verification.
- **Ways + elevation**: [`osm_pbf.py`](tools/osm_pbf.py) decodes nodes, aeroways, peaks, towers, and named ways (with `ele` tags) using Python's standard library alone (`osmium` is optional).
- **Panel UI**: `python3 tools/vinograd.py menu --gpio auto --size 20x4` supports hardware buttons, persistent settings, and a live `Hardware -> Monitor peripherals` screen. See [docs/panel.md](docs/panel.md) and [docs/maps.md](docs/maps.md).

### 3. Radar, lidar, sonar & hardware nodes (optional)
- **Simulated rangefinders** ([`sensors.c`](firmware-core/c-hal/src/sensors.c)): slant-range AGL models with beam-cone cutoffs, Mach washout (sonar), humidity attenuation (lidar), and SNR noise (radar).
- **Node firmware** (`firmware/esp32/vinograd_node/` & `firmware/arduino/vinograd_node/`): non-blocking sonar echo ISRs, TF-Luna lidar (`Serial2`), FMCW/LD2410 radar (`Serial1`), and auto-probed I2C BMP280 barometer + MPU-6050 IMU.
- **Hardware output is opt-in**: the default build compiles only `null`. Serial and Linux sysfs backends need `make hardware-build` and the runtime gate (`--hardware --ack` at a TTY, full interlocks, 600 s run cap). See [docs/hardware.md](docs/hardware.md) and [docs/safety.md](docs/safety.md).

---

## Languages & architecture

`schemas/telemetry.fields.json` (36 fields) and `schemas/actuator.fields.json` (13 fields) generate matching definitions across all 8 languages (`make schema-check` verifies they stay in sync):

| Language | Role | Verified by |
|---|---|---|
| **C** | Sensor HAL, ISA atmosphere, actuator slew/interlocks/clamps/watchdog, panel debounce; serial/Linux backends only in the hardware build | `test_sensors`, `test_backend`, `hardware-test` |
| **C++** | Digital twin, 3-DOF+3-axis flight plant, guidance, `TSR1` binary replay, CLI | `sim-engine selftest` ([count](docs/generated/facts.md)), integration, acceptance |
| **Rust** | Strict telemetry & actuator validators, AEAD sealing, audit hash chain | `cargo test` ([count](docs/generated/facts.md)), `rust-guard selftest` |
| **Python** | CLI console, 4-button panel UI, OSM fetch/PBF/SQLite, scenario generator, analytics, offline reviewer, PDF reports | `pytest` tests ([count](docs/generated/facts.md)), integration |
| **Go** | Process supervisor, telemetry aggregator, signed `go-link` device client | `go-orchestrator selfcheck`, `go-link` |
| **Java** | Independent telemetry report, RBAC, audit, flight-authority checks | `java-selftest` ([count](docs/generated/facts.md)) |
| **TypeScript** | Cross-language codegen, telemetry & actuator validators, CI gate | `schema-check`, integration |
| **SQL** | SQLite grid map index (`osm_features`) and mission storage (`vinograd.sqlite`) | `PRAGMA integrity_check` |

---

## Repository layout

```
firmware-core/c-hal/          C HAL, sensors, actuators, buttons; serial/sysfs backends (hardware build)
firmware-core/rust-guard/     Rust validators, AEAD envelope, and audit chain
firmware/                     ESP32 & Arduino Uno node sketches (VG1 protocol)
simulation/cpp-engine/        C++ simulation engine, flight computer, and plant
simulation/python-scenarios/  Scenario generator with optional map elevation/wind coupling
tools/                        vinograd CLI, panel UI, OSM fetch/PBF/ingest, offline reviewer, reports
host-services/                Go orchestrator & link client, Java supervisory, TypeScript tooling
schemas/                      JSON field contracts, SQL schema, protobuf definitions
tests/                        Unit, property, integration, CRC parity, safety, acceptance tests
config/                       Panel button & hardware BSP JSON configs
docs/                         Safety, threat model, architecture, guidance, maps, panel, hardware, security
```

---

## Documentation

- [Safety](docs/safety.md) — what the default build can and cannot do, and the layered controls
- [Threat model](docs/threat-model.md) — assets, threats, controls, residual risk
- [Offline bundle format](docs/offline/bundle-format.md), [accessibility](docs/offline/accessibility.md), [privacy](docs/offline/privacy.md)
- [Security architecture](docs/security.md), [security policy](SECURITY.md), [upgrading](UPGRADING.md), [changelog](CHANGELOG.md)
- [Hardware backends](docs/hardware.md), [guidance](docs/guidance.md), [architecture](docs/architecture.md), [releasing](docs/release.md)

## Licence

**LGPL-3.0-or-later** — Copyright (C) 2026 kivitas.
See [LICENSE](LICENSE) for the full GNU Lesser General Public License v3 and the mandatory **NOTICE FOR AEROSPACE / ROCKET USE**.
