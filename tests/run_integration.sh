#!/usr/bin/env bash
# Cross-language integration test.
#
#   Python scenario -> C++ twin -> C sensors -> Rust validation/sealing
#   -> SQLite recorder + Python analytics/report + Java report + Go
#   aggregation + TypeScript gate, plus replay determinism, fault
#   windows, corruption rejection and OSM ingest/query.
set -euo pipefail
export PATH="$HOME/.cargo/bin:$HOME/tools/go/bin:$HOME/tools/jdk/bin:$PATH"

fail() { echo "INTEGRATION FAIL: $1" >&2; exit 1; }
OUT=build/integration
mkdir -p "$OUT"

# --- 1. OSM world maths + ingest ----------------------------------------
python3 tools/osm_world.py --point "37.7749,-122.4194" --zoom 10 > "$OUT/tile.json"
grep -q '"region": "North America"' "$OUT/tile.json" || fail "tile region"
rm -f "$OUT/osm.sqlite"
python3 tools/osm_ingest.py scenarios/osm/world_overview.geojson --db "$OUT/osm.sqlite" > /dev/null
python3 tools/osm_ingest.py scenarios/osm/world_overview.geojson --db "$OUT/osm.sqlite" \
  --query-cell "37,-123" > "$OUT/osm_query.json"
grep -q "San Francisco" "$OUT/osm_query.json" || fail "osm query finds SF"

# --- 2. Invalid GPS rejected at generation ------------------------------
if python3 simulation/python-scenarios/generate_scenario.py \
     --output "$OUT/bad.json" --lat 999 --lon 0 2>/dev/null; then
  fail "invalid lat accepted"
fi

# --- 3. Deterministic clean run ----------------------------------------
python3 simulation/python-scenarios/generate_scenario.py \
  --output "$OUT/demo.json" --city "San Francisco" --seed 42 --duration-s 60 > /dev/null
./build/bin/sim-engine run --scenario "$OUT/demo.json" --output "$OUT/telemetry.csv" \
  --geojson "$OUT/track.geojson" --record "$OUT/telemetry.tsr" \
  --events "$OUT/events.json" > "$OUT/engine.json"
./build/bin/sim-engine run --scenario "$OUT/demo.json" --output "$OUT/telemetry2.csv" > /dev/null
cmp "$OUT/telemetry.csv" "$OUT/telemetry2.csv" || fail "seeded runs not deterministic"
grep -q '"type":"LineString"' "$OUT/track.geojson" || fail "geojson track"
grep -q '"boot"' "$OUT/events.json" || fail "event log missing boot"

# --- 4. Replay from binary snapshot is byte-identical -------------------
./build/bin/sim-engine replay --record "$OUT/telemetry.tsr" --output "$OUT/replayed.csv" > /dev/null
./build/bin/sim-engine compare --a "$OUT/telemetry.csv" --b "$OUT/replayed.csv" \
  | grep -q '"equal":true' || fail "replay not identical"

# --- 5. Every language agrees on the same 600 valid records -----------
./build/bin/rust-guard validate "$OUT/telemetry.csv" --strict > "$OUT/rust.json"
grep -q '"rows":600' "$OUT/rust.json" || fail "rust rows"
grep -q '"errors":0' "$OUT/rust.json" || fail "rust errors"
rm -f "$OUT/telemetry.sqlite"
python3 tools/record_sqlite.py "$OUT/telemetry.csv" --db "$OUT/telemetry.sqlite" \
  --integrity-check > "$OUT/record.json"
grep -q '"inserted": 600' "$OUT/record.json" || fail "sqlite insert count"
grep -q '"integrity_check": "ok"' "$OUT/record.json" || fail "sqlite integrity"
python3 ai/anomaly.py "$OUT/telemetry.csv" --output "$OUT/report.json" > /dev/null
./build/bin/telemetry-monitor "$OUT/telemetry.csv" | grep -q '"rows":600' || fail "java rows"
./build/bin/go-orchestrator aggregate "$OUT/telemetry.csv" | grep -q '"rows":600' || fail "go rows"
node build/bin/ts-validate.js "$OUT/telemetry.csv" | grep -q '"rows":600' || fail "ts rows"
node build/bin/ts-gate.js "$OUT/telemetry.csv" --min-rows 600 | grep -q '"ok":true' \
  || fail "ts gate"

# --- 6. Report generation (CSV/MD/PDF) --------------------------------
python3 tools/report.py "$OUT/telemetry.csv" --analysis "$OUT/report.json" \
  --out-prefix "$OUT/summary" --title "Integration report" > /dev/null
test -s "$OUT/summary.pdf" || fail "pdf not written"
head -c 5 "$OUT/summary.pdf" | grep -q "%PDF-" || fail "pdf magic"

# --- 7. Fault window: exactly 100 injected rows, all detected ----------
python3 simulation/python-scenarios/generate_scenario.py \
  --output "$OUT/fault.json" --city "San Francisco" --seed 42 --duration-s 60 \
  --fault-mask 33 --fault-start 100 --fault-end 200 > /dev/null
./build/bin/sim-engine run --scenario "$OUT/fault.json" --output "$OUT/fault.csv" \
  --events "$OUT/fault_events.json" > /dev/null
python3 - <<'PY' || fail "fault window semantics"
import csv
rows = list(csv.DictReader(open("build/integration/fault.csv")))
flagged = [i for i, r in enumerate(rows) if int(r["faults"]) != 0]
assert flagged == list(range(100, 200)), (flagged[:3], flagged[-3:], len(flagged))
print("fault window rows:", len(flagged))
PY
python3 ai/anomaly.py "$OUT/fault.csv" --output "$OUT/fault_report.json" > /dev/null
python3 - <<'PY' || fail "anomaly should flag injected faults"
import json
r = json.load(open("build/integration/fault_report.json"))
assert r["fault_rows"] == 100, r["fault_rows"]
assert r["finding_count"] > 0, r
assert r["drift"]["status"] in ("stable", "drift")
print("findings:", r["finding_count"])
PY
grep -q "recovery" "$OUT/fault_events.json" || fail "recovery event missing"

# --- 8. Corruption: NaN rejected by Rust --strict, TS, Java ------------
python3 - <<'PY'
lines = open("build/integration/telemetry.csv").read().splitlines()
f = lines[11].split(",")
f[7] = "nan"
lines[11] = ",".join(f)
open("build/integration/corrupt.csv", "w").write("\n".join(lines) + "\n")
PY
if ./build/bin/rust-guard validate "$OUT/corrupt.csv" --strict > /dev/null; then
  fail "rust strict accepted NaN corruption"
fi
if node build/bin/ts-validate.js "$OUT/corrupt.csv" > /dev/null; then
  fail "ts accepted NaN corruption"
fi
if ./build/bin/telemetry-monitor "$OUT/corrupt.csv" > /dev/null 2>&1; then
  fail "java accepted NaN corruption"
fi
./build/bin/telemetry-monitor "$OUT/corrupt.csv" > "$OUT/java_corrupt.json" 2>/dev/null || true
grep -q '"corrupt_rows":1' "$OUT/java_corrupt.json" || fail "java corrupt count"

# --- 9. Encrypted storage + audit chain -------------------------------
./build/bin/rust-guard keygen --out "$OUT/test.key" > /dev/null
./build/bin/rust-guard seal --key "$OUT/test.key" --in "$OUT/telemetry.csv" \
  --out "$OUT/telemetry.tse" > /dev/null
./build/bin/rust-guard open --key "$OUT/test.key" --in "$OUT/telemetry.tse" \
  --out "$OUT/decrypted.csv" > /dev/null
cmp "$OUT/telemetry.csv" "$OUT/decrypted.csv" || fail "seal/open roundtrip"
python3 - <<'PY' || fail "ciphertext must not contain plaintext header"
data = open("build/integration/telemetry.tse", "rb").read()
assert b"timestamp_us" not in data, "plaintext leaked into sealed blob"
print("sealed bytes:", len(data))
PY
python3 - <<'PY'
p = "build/integration/telemetry.tse"
b = bytearray(open(p, "rb").read())
b[100] ^= 0xFF
open("build/integration/tampered.tse", "wb").write(b)
PY
if ./build/bin/rust-guard open --key "$OUT/test.key" --in "$OUT/tampered.tse" \
     --out "$OUT/should_not_exist.csv" 2>/dev/null; then
  fail "tampered ciphertext accepted"
fi
./build/bin/rust-guard audit --in "$OUT/telemetry.csv" --out "$OUT/audit.jsonl" > /dev/null
./build/bin/rust-guard verify-audit "$OUT/audit.jsonl" | grep -q '"verified"' \
  || fail "audit chain verify"

# --- 10. Go supervision of a real child process -----------------------
./build/bin/go-orchestrator supervise --scenario "$OUT/demo.json" \
  --output "$OUT/supervised.csv" | grep -q '"ok":true' || fail "go supervise"

echo "INTEGRATION PASSED"
