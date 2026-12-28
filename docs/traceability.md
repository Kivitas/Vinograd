# Requirements traceability

Every requirement maps to code and to an executed check. "Verified by"
names the test that actually exercises it in `make test`,
`make acceptance` or `cargo test`.

## Simulation and sensors

| Requirement | Implementation | Verified by |
|---|---|---|
| Simulated GNSS lat/lon/altitude, HDOP, satellites | `sensors.c` GNSS model; `DigitalTwin` HDOP breathing | C unit tests, engine selftest |
| Position uncertainty | HDOP column, varying per record | integration (bounds), analytics |
| Timestamp validation | `SimClock` monotonic; Rust/TS monotonicity checks | engine selftest, Rust tests, acceptance 4 |
| Accelerometer/gyroscope/magnetometer | `sensors.c` with centripetal term and heading rotation | C tests (gravity axis, determinism) |
| Temperature/pressure/humidity/vibration | ISA barometric + lapse rate models | C tests (sane ranges at 120 m) |
| Calibration validation | `hal_calibration_errors`, boot gate | C tests, engine selftest, boot FAULT test |
| Sensor fault detection | fault bitmask → DEGRADED/SAFE; analytics rules | fault-window integration, acceptance 4 |
| CPU temp / RAM / voltage / power | `health.c` power-thermal-RAM model | C health tests, 24 h acceptance |
| Component health | `ComponentRegistry` lifecycle + events JSON | integration boot/recovery events |

## System management and reliability

| Requirement | Implementation | Verified by |
|---|---|---|
| Boot diagnostics | `hal_boot_diagnostics` (6 subsystems) | engine selftest, C tests |
| Memory integrity | CRC-32 shadow, `memory_ok` → FAULT | C tests, engine selftest (CRC vector) |
| Watchdog | kick counter + expiry | C tests |
| Safe-state function | `hal_evaluate_state` priority ladder | C tests (low battery/overtemp/undervolt) |
| Automatic recovery / supervision | Go `supervise` with watchdog + bounded restarts | acceptance 5 |
| Graceful degradation | DEGRADED state + component lifecycle | C tests, integration |
| Data corruption detection | Rust/TS/Java validators, SQL quarantine | acceptance 4, integration 8 |
| Crash persistence | per-batch commits, WAL, integrity check | acceptance 6 |

## Communications and security

| Requirement | Implementation | Verified by |
|---|---|---|
| Authenticated internal messaging | `frames.rs` HMAC + sequence | `rust-guard selftest`, acceptance 3 |
| AES-256 encrypted telemetry storage | `crypto.rs` CTR + HMAC envelope, `seal`/`open` | vectors + integration 9 (no plaintext leak, tamper rejected) |
| Data integrity validation | schema bounds, monotonicity, tags, hash chain | integration, acceptance |
| Communication failure detection | frame gap/duplicate counters; supervise restart | acceptance 5 |
| Message timestamps / schema versioning | `TSF1` header fields | frames tests |
| Role-based access | `Rbac` matrix | `java-selftest` |
| Audit logging | `audit.rs` chain; Java JSONL audit | integration 9, Rust audit tests |
| SBOM / dependency audit | `generate_sbom.py`, `dependency_audit.sh` | acceptance 10 |
| No hardcoded secrets | scan + keygen-to-file design | acceptance 10 |

## Artificial intelligence / analytics

| Requirement | Implementation | Verified by |
|---|---|---|
| Anomaly detection | rules + causal rolling z-scores | Python tests, fault integration |
| Explainable output | every finding carries `why` + `contributors` | Python tests |
| Sensor classification | `state_counts`, NOMINAL/DEGRADED/SAFE/FAULT | Python tests |
| Predictive maintenance | battery slope + fault/vibration density → records-to-threshold | Python tests, report |
| Drift monitoring | half-vs-half standardised shift | Python tests |
| Offline inference | stdlib-only, no network | dependency audit |
| Multiple backends | `backends_available` detection, honest fallback | Python test |

## Digital twin and simulation

| Requirement | Implementation | Verified by |
|---|---|---|
| Virtual hardware representation | HAL + health model | C tests |
| Component lifecycle | `ComponentRegistry`, events | integration events JSON |
| Time acceleration | `accelerate` factor in `SimClock` | scenario loader + 24 h run |
| Pause/resume/replay | binary recorder + `replay`/`compare` | integration 4 (byte-identical) |
| State reconstruction | `TSR1` replay without re-simulation | integration 4 |
| Scenario generation | Python generator, OSM anchors | Python tests, acceptance 7 |
| Automated fault injection | fault windows by sequence | integration 7 (exactly 100 rows) |
| Performance benchmarking | `sim-engine bench`, `tools/benchmark.py` | acceptance 1 |

## Interface, data and tooling

| Requirement | Implementation | Verified by |
|---|---|---|
| Consistent schemas across languages | generated contract + schema check | `make schema-check` |
| Documented APIs | `docs/api.md` | reviewed |
| SQL storage and history | schema v3 + recorder | integration (integrity ok) |
| Full-world OSM coverage | tile maths + region catalogue + ingest | Python tests, integration 1 |
| Reports (CSV/MD/PDF) | `tools/report.py` with xref verification | Python test, integration 6 |
| Reproducible builds | fixed seeds, pinned deps, `-Werror` | acceptance 11, audit |
| Containerisation / CI | Dockerfile, compose, workflow | **files only — not executed here** |

## Safety

| Requirement | Implementation | Verified by |
|---|---|---|
| Guidance stays simulated; interlocks are policy, hardware output is real | interlocks always full (`--interlocks none` removed in 4.0.0); default build ships only the null backend; serial/sysfs need the opt-in hardware build and `--hardware --ack` | `sim-engine selftest` (count in `docs/generated/facts.md`), actuator validators + golden vectors, `test_backend`, PTY serial run |
| Local map, any region on Earth | single-extract Geofabrik download chosen from a catalogue (resumable, MD5) + offline bbox index | Monaco 709 KB download, 1,104 features indexed; bbox clip verified |
| Physical buttons are configurable | six actions, debounce/hold in `config/panel.json` | `panel-sim` press/release/hold events, bounce rejected |
| ESP32/Arduino/lidar/sonar/radar link | signed frame protocol + Go verifier | 50-frame link test, 0 errors |
| Every language has a real workload | see README table | build + per-language self tests |
| Ground-based demonstrator only | outputs are files/DB records; no transmit path | README + architecture safety statement |
| No phantom data / no placeholders presented as complete | limitations documented in README, security.md, architecture.md §9 | this document |
