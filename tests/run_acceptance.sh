#!/usr/bin/env bash
# Acceptance suite: the 11 hard tests, each producing measured output.
# Any failure exits non-zero. Results are summarised at the end as JSON.
set -euo pipefail
export PATH="$HOME/.cargo/bin:$HOME/tools/go/bin:$HOME/tools/jdk/bin:$PATH"

OUT=build/acceptance
mkdir -p "$OUT"
fail() { echo "ACCEPTANCE FAIL [$1]: $2" >&2; exit 1; }
note() { echo "== $1"; }

note "1/11 100,000 simulated sensor records"
./build/bin/sim-engine bench --scenario examples/demo_scenario.json --steps 100000 \
  > "$OUT/bench.json"
python3 - "$OUT/bench.json" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))
assert r["records"] == 100000, r
assert r["records_per_second"] > 1000, r
print(f"  engine: {r['records_per_second']:.0f} records/s")
PY

note "2/11 24-hour simulated operation (accelerated, 864k records)"
python3 simulation/python-scenarios/generate_scenario.py --output "$OUT/24h.json" \
  --city "London" --duration-s 86400 --accelerate 1 > /dev/null
# 864000 records at 10 Hz == one simulated day.
python3 tools/measure.py ./build/bin/sim-engine run --scenario "$OUT/24h.json" \
  --output "$OUT/24h.csv" --steps 864000 > "$OUT/24h_time.json"
./build/bin/rust-guard validate "$OUT/24h.csv" --strict > "$OUT/24h_rust.json"
grep -q '"errors":0' "$OUT/24h_rust.json" || fail "24h" "validator errors"
grep -q '"rows":864000' "$OUT/24h_rust.json" || fail "24h" "row count"
cat "$OUT/24h_time.json"

note "3/11 10,000 concurrent authenticated messages"
./build/bin/rust-guard stress --messages 10000 --threads 4 | tee "$OUT/stress.json"
grep -q '"ok":true' "$OUT/stress.json" || fail "stress" "messages not all verified"

note "4/11 Random sensor corruption (500 rows mutated)"
python3 - "$OUT/24h.csv" "$OUT/corrupt_random.csv" <<'PY'
import random, sys
src, dst = sys.argv[1], sys.argv[2]
lines = open(src).read().splitlines()
rng = random.Random(1234)
header = lines[0].split(",")
cols = [i for i, n in enumerate(header) if n not in ("timestamp_us", "seq")]
touched = 0
for _ in range(500):
    idx = rng.randrange(1, len(lines))
    f = lines[idx].split(",")
    choice = rng.randrange(3)
    if choice == 0:
        f[rng.choice(cols)] = "nan"
    elif choice == 1:
        f[rng.choice(cols)] = "1e309"
    else:
        f[rng.choice(cols)] = str(rng.uniform(-1e9, 1e9))
    lines[idx] = ",".join(f)
    touched += 1
open(dst, "w").write("\n".join(lines) + "\n")
print(f"  mutated {touched} rows")
PY
if ./build/bin/rust-guard validate "$OUT/corrupt_random.csv" --strict > "$OUT/corrupt_rust.json" 2>&1; then
  fail "corruption" "rust --strict accepted corrupt rows"
fi
python3 - "$OUT/corrupt_rust.json" <<'PY'
import json, sys
text = open(sys.argv[1]).read()
start = text.find("{")
r = json.loads(text[start:])
assert r["errors"] >= 1, r
print(f"  validator caught errors: {r['errors']} (first: {r['first_error']})")
PY

note "5/11 Network interruption (frame loss + process kill/restart)"
./build/bin/rust-guard selftest > "$OUT/rust_selftest.json"
grep -q '"selftest":"passed"' "$OUT/rust_selftest.json" || fail "frames" "rust selftest"
./build/bin/go-orchestrator supervise --scenario examples/demo_scenario.json \
  --output "$OUT/supervised.csv" --timeout-seconds 20 | tee "$OUT/supervise.json"
grep -q '"ok":true' "$OUT/supervise.json" || fail "supervise" "child process supervision"

note "6/11 Database restart / crash persistence"
python3 simulation/python-scenarios/generate_scenario.py --output "$OUT/db.json" \
  --city "Tokyo" --duration-s 60 > /dev/null
./build/bin/sim-engine run --scenario "$OUT/db.json" --output "$OUT/db.csv" \
  --steps 80000 > /dev/null
rm -f "$OUT/crash.sqlite"
# Phase 1: a complete recording establishes committed history.
python3 tools/record_sqlite.py "$OUT/db.csv" --db "$OUT/crash.sqlite" \
  --scenario-name baseline > "$OUT/crash_base.json"
python3 - "$OUT/crash_base.json" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))
assert r["inserted"] == 80000, r
print(f"  baseline rows: {r['inserted']}")
PY
# Phase 2: kill a second writer mid-run; committed history must survive,
# the database must stay intact, and a restart must work.
python3 tools/record_sqlite.py "$OUT/db.csv" --db "$OUT/crash.sqlite" \
  --scenario-name interrupted > "$OUT/crash_partial.json" &
RECORDER_PID=$!
sleep 0.6
kill -9 "$RECORDER_PID" 2>/dev/null || true
wait "$RECORDER_PID" 2>/dev/null || true
python3 - "$OUT/crash.sqlite" <<'PY'
import sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
assert integrity == "ok", integrity
rows = conn.execute("SELECT COUNT(*) FROM telemetry").fetchone()[0]
assert rows >= 80000, f"committed history lost: {rows}"
scenarios = conn.execute("SELECT COUNT(*) FROM scenarios").fetchone()[0]
assert scenarios >= 1, scenarios
print(f"  integrity=ok rows_after_kill={rows} scenarios={scenarios}")
PY
python3 tools/record_sqlite.py "$OUT/db.csv" --db "$OUT/crash.sqlite" \
  --scenario-name recovered --integrity-check \
  | grep -q '"integrity_check": "ok"' || fail "database" "restart after crash"

note "7/11 Invalid GPS records rejected"
if python3 simulation/python-scenarios/generate_scenario.py --output "$OUT/bad.json" \
     --lat 91 --lon 0 2>/dev/null; then
  fail "gps" "generator accepted lat=91"
fi
python3 - "$OUT/bad.json" <<'PY'
import json, sys, pathlib
pathlib.Path("build/acceptance/bad_engine.json").write_text(
    json.dumps({"start_lat_deg": 999, "start_lon_deg": 0, "seed": 1}))
PY
if ./build/bin/sim-engine run --scenario "$OUT/bad_engine.json" \
     --output "$OUT/bad.csv" 2>/dev/null; then
  fail "gps" "engine accepted lat=999"
fi
echo "  generator and engine both reject invalid coordinates"

note "8/11 Cross-language integration"
bash tests/run_integration.sh | tail -2

note "9/11 Memory stress (1,000,000 records, RSS ceiling)"
python3 tools/measure.py ./build/bin/sim-engine run --scenario "$OUT/db.json" \
  --output "$OUT/mem.csv" --steps 1000000 > "$OUT/mem_time.json"
python3 - "$OUT/mem_time.json" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))
# 64 MiB ceiling: the engine streams records and must not accumulate.
assert r["max_rss_kb"] < 64 * 1024, r
print(f"  max_rss={r['max_rss_kb']} kB seconds={r['seconds']}")
PY
rm -f "$OUT/mem.csv" "$OUT/24h.csv" "$OUT/db.csv"

note "10/11 Dependency audit"
bash tests/dependency_audit.sh | tail -3

note "11/11 Long-duration reliability (50 sequential runs, identical results)"
for i in $(seq 1 50); do
  ./build/bin/sim-engine run --scenario examples/demo_scenario.json \
    --output "$OUT/soak_$i.csv" --steps 2000 > /dev/null
done
for i in $(seq 2 50); do
  cmp -s "$OUT/soak_1.csv" "$OUT/soak_$i.csv" || fail "soak" "run $i diverged"
done
echo "  50 runs x 2000 records identical"

note "RESULT"
echo "ACCEPTANCE PASSED (11/11)"
