# API specifications

All interfaces are CLI/file based. Every tool prints one JSON status
object (stdout) and uses documented exit codes; diagnostics go to stderr.

## 1. Telemetry record (schema 4.0)

36 columns, fixed order, generated into every language:

```
timestamp_us,seq,lat_deg,lon_deg,altitude_m,gnss_hdop,satellites,
accel_x,accel_y,accel_z,gyro_x,gyro_y,gyro_z,mag_x,mag_y,mag_z,
temp_c,pressure_hpa,humidity_pct,vibration_mm_s,
battery_pct,bus_voltage_v,cpu_temp_c,ram_used_pct,
lidar_m,sonar_m,radar_m,vertical_speed_mps,pitch_deg,roll_deg,
thrust_n,mass_kg,mach,dynamic_pressure_pa,sys_state,faults
```

The offline reader also accepts a bundle labelled `telemetry_schema: "3.0"` as
a legacy label. It applies the 4.0 contract and shows columns missing from old
files as unavailable. No other schema label loads.

Bounds, units and notes: [generated/telemetry_fields.md](generated/telemetry_fields.md).
Invariants: `timestamp_us` strictly increases; `seq` increases by exactly
one; `sys_state` ∈ {0 BOOT, 1 NOMINAL, 2 DEGRADED, 3 SAFE, 4 FAULT,
5 RECOVERY}; `faults` uses bits 0–7 from `hal.h`.

## 2. Scenario JSON

Required: `seed`, `start_lat_deg`, `start_lon_deg`. Optional with
defaults in `Scenario` (`sim_engine.hpp`): `start_altitude_m`,
`heading_deg`, `speed_mps`, `vertical_speed_mps`, `turn_rate_deg_s`,
`ambient_temp_c`, `humidity_pct`, `satellites`, `gnss_hdop`, `load_pct`,
`recharge_watts`, `duration_s`, `step_us`, `accelerate`,
`timestamp_base_us`, `fault_mask`, `fault_start_seq`, `fault_end_seq`.
Unknown keys are ignored; out-of-range values are rejected with a reason.

## 3. Tools

| Tool | Invocation | Exit codes |
|---|---|---|
| `sim-engine run` | `--scenario P --output P [--format csv\|jsonl] [--steps N] [--record BIN] [--geojson P] [--events P]` | 0 ok, 2 usage/scenario/IO, 3 invariant |
| `sim-engine replay` | `--record BIN --output CSV` | 0, 2 |
| `sim-engine compare` | `--a CSV --b CSV` | 0 equal, 1 different, 2 IO |
| `sim-engine bench` | `--scenario P [--steps N]` | 0, 2 |
| `sim-engine selftest` | — | 0 pass, 1 fail |
| `rust-guard validate` | `<csv\|-> [--strict]` | 0 ok, 1 strict+errors, 2 IO |
| `rust-guard validate-actuator` | `<csv\|-> [--strict]` | 0 ok, 1 strict+errors, 2 IO |
| `rust-guard keygen` | `--out PATH` | 0, 2 |
| `rust-guard seal` | `--key K --in CSV --out TSE` | 0, 2 |
| `rust-guard open` | `--key K --in TSE --out CSV` | 0, 2 IO, 3 tag mismatch |
| `rust-guard audit` | `--in CSV [--out JSONL]` | 0, 2 |
| `rust-guard verify-audit` | `<jsonl>` | 0 verified, 3 broken, 2 IO |
| `rust-guard stress` | `[--messages N --threads T]` | 0 ok, 3 incomplete/forged, 2 usage |
| `rust-guard selftest` | — | 0 pass, 3 fail |
| `record_sqlite.py` | `<csv> [--db P] [--scenario-name S] [--seed N] [--integrity-check]` | 0, 2 header/schema mismatch |
| `anomaly.py` | `<csv> [--output P]` | 0 |
| `report.py` | `<csv> [--analysis J] [--out-prefix P] [--title T]` | 0 |
| `generate_scenario.py` | `--output P [--city NAME\|--lat/--lon] ...` | 0, 2 invalid input |
| `osm_world.py` | `--point "lat,lon" --zoom Z` \| `--overview` | 0, 2 |
| `osm_ingest.py` | `<extract> [--db P]` \| `--query-cell "lat,lon"` | 0, 2 unsupported, 3 osmium missing |
| `go-orchestrator` | `health [root]` \| `aggregate <csv>` \| `supervise --scenario P [--timeout-seconds N] [--max-restarts N]` \| `selfcheck` | 0, 2, 3 supervision failed |
| `telemetry-monitor` (Java) | `<csv> [--role R] [--audit P]` | 0, 1 denied, 2 IO, 3 corrupt rows |
| `java-selftest` | — | 0, 3 |
| `ts-validate.js` | `<csv>` | 0, 1 invalid, 2 IO |
| `ts-validate-actuator.js` | `<csv> [--strict]` | 0 ok, 1 strict+errors, 2 usage/IO |
| `ts-gate.js` | `<csv> [--min-rows N] [--max-safe-fraction F] [--require-faults]` | 0 pass, 1 fail, 2 IO |

## 4. Wire formats

**Sealed envelope (`TSE1`), format version 2 (current)**

```
"TSE1" | u8 version=2 | nonce[12] | u32le ciphertext_len | ciphertext | tag[16]
```

`ciphertext || tag = ChaCha20-Poly1305(key=master, nonce, plaintext,
aad = "TSE1" || u8 version || u32le ciphertext_len)`. `rust-guard seal`
writes this format. `open` accepts it and exits 3 on authentication failure.

**Sealed envelope, legacy format versions 0 and 1 (read-only, deprecated)**

```
"TSE1" | u8 version=0|1 | nonce[16] | u32le ciphertext_len | ciphertext | tag[32]
```

`enc_key = SHA256(master || "enc")`, `mac_key = SHA256(master || "mac")`;
`tag = HMAC-SHA256(mac_key, magic||version||nonce||len||ciphertext)`;
ciphertext = AES-256-CTR with counter block `nonce[0..12] || be32(index)`.
`open` prints a deprecation warning and `"deprecated_format":true`; re-seal
with `rust-guard seal` to upgrade.

**Frame (`TSF1`)**

```
"TSF1" | u16le schema=2 | u64le seq | u32le payload_len | payload | tag[32]
```

Receiver rejects gaps, duplicates, bad tags and version mismatches.

**Replay (`TSR1`)**

```
"TSR1" | u32le version=1 | u32le header_len | header bytes
records: u64 seq | u64 timestamp_us | 31×f64 | u32 satellites |
         u32 sys_state | u32 faults | u8 valid | 64-byte error
```

All integers/f64 are explicitly little-endian encoded.

**Audit chain (JSONL)**

```
{"seq":N,"row_hash":"<sha256(row)>","prev_hash":"<hex>","hash":"<hex>"}
hash = SHA256(le64(seq) || row_hash || prev_hash)
```

## 5. SQL

`schemas/sql/sqlite_schema.sql`: `scenarios`, `telemetry` (36 columns +
id/scenario_id), `actuator_commands` (13 columns + id/scenario_id),
`device_events`, `events`, `audit_log`; indexes on time, scenario replay,
non-zero faults and non-nominal states. `record_sqlite.py` refuses to
write into an old database without `sys_state` rather than failing deep inside
an index creation, and imports the actuator CSV with `--actuator` under the same
scenario_id so the two streams join on `(scenario_id, seq)`.

## 6. RBAC matrix (Java supervisory layer)

| Role | read telemetry | export report | inject fault | change config | administer |
|---|---|---|---|---|---|
| VIEWER | yes | no | no | no | no |
| ANALYST | yes | yes | no | no | no |
| OPERATOR | yes | yes | yes | no | no |
| ADMIN | yes | yes | yes | yes | yes |

Deny by default; `require()` throws `SecurityException`, audited to
JSONL. This is local authorisation for a demonstrator, not an identity
provider.

## 7. Actuator stream (schema 1.0)

13 columns, fixed order, generated from `schemas/actuator.fields.json`:
`timestamp_us, seq, flight_phase, guidance_mode, armed, abort,
throttle_pct, tvc_pitch_deg, tvc_yaw_deg, fin_roll_deg, parachute_pct,
commanded_accel_mps2, g_load`.

Values are the **applied** command after `hal_actuator_apply()` — not the
raw request — so the file records what the vehicle did. Phase/mode enums
are in `simulation/cpp-engine/include/guidance.hpp`. Validation:
`rust-guard validate-actuator` and `build/bin/ts-validate-actuator.js`
(bounds, disarmed motion, abort/recovery consistency, one-way parachute
deployment, slew rates, seq; `--strict` turns any error into exit 1).

## 8. Map index

`storage/vinograd_map.sqlite`: `osm_features(name, kind, centroid_lat,
centroid_lon, cell_lat, cell_lon)` plus a cell index. Populated from a
real Geofabrik `.osm.pbf` by `tools/osm_ingest.py` (osmium when present,
stdlib decoder otherwise).

## 9. Panel and device link

- `config/panel.json`: six actions, debounce and hold windows; the C
  debounce state machine reports press/release/hold.
- Device frames: newline JSON `{device, seq, ts_us, range_m, mac}` with
  `mac = HMAC-SHA256(key, "device|seq|ts_us|range_m")`; Go client verifies.
