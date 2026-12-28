#!/usr/bin/env bash
# Run every telemetry and actuator validator over the golden-vector corpus
# and print agreement matrices. Fails when a validator's verdict differs from
# expected.json, unless that exact verdict is recorded under
# "known_disagreement" (see tests/fixtures/vectors/README.md).
#
# Needs the binaries from `make all`. Usage: bash tests/run_vectors.sh
set -euo pipefail
cd "$(dirname "$0")/.."
for bin in rust-guard ts-validate.js ts-validate-actuator.js actuatorFields.js telemetry-monitor go-orchestrator; do
  [ -e "build/bin/$bin" ] || { echo "missing build/bin/$bin; run make all" >&2; exit 2; }
done
mkdir -p build/vectors
exec python3 - "$@" <<'PY'
import json, subprocess, sys
from pathlib import Path

sys.path.insert(0, "tools")
import vinograd_offline  # noqa: E402

CORPUS = Path("tests/fixtures/vectors/telemetry")
ACT_CORPUS = Path("tests/fixtures/vectors/actuator")
VALIDATORS = ("rust", "ts", "java", "go", "python")
ACT_VALIDATORS = ("rust", "ts")


def run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout + p.stderr


def rust(path):
    rc, out = run(["build/bin/rust-guard", "validate", str(path), "--strict"])
    return {0: "accept", 1: "reject"}.get(rc, f"error:{rc}"), out


def ts(path):
    rc, out = run(["node", "build/bin/ts-validate.js", str(path), "--strict"])
    return {0: "accept", 1: "reject"}.get(rc, f"error:{rc}"), out


def java(path):
    # Exit 3 = corrupt rows, 2 = unreadable/empty input; both reject the file.
    rc, out = run(["build/bin/telemetry-monitor", str(path), "--audit", "build/vectors/java-audit.jsonl"])
    return {0: "accept", 2: "reject", 3: "reject"}.get(rc, f"error:{rc}"), out


def go(path):
    # `aggregate` is a summariser, not a strict validator: it exits 0 and
    # counts corrupt rows, or exits 2 on a header mismatch. It reports no reason.
    rc, out = run(["build/bin/go-orchestrator", "aggregate", str(path)])
    if rc == 2:
        return "reject", ""
    if rc != 0:
        return f"error:{rc}", out
    return ("reject" if json.loads(out)["corrupt_rows"] else "accept"), ""


def python(path):
    # The offline reviewer degrades bad cells to "unavailable" with a warning;
    # for this corpus a structural error or any invalid-cell warning is a reject.
    try:
        data = vinograd_offline.load_bundle(path)
    except (ValueError, UnicodeDecodeError) as error:
        return "reject", str(error)
    bad = [w for w in data["warnings"] if ": invalid " in w]
    return ("reject" if bad else "accept"), "\n".join(bad)


def actuator_rust(path):
    rc, out = run(["build/bin/rust-guard", "validate-actuator", str(path), "--strict"])
    return {0: "accept", 1: "reject"}.get(rc, f"error:{rc}"), out


def actuator_ts(path):
    rc, out = run(["node", "build/bin/ts-validate-actuator.js", str(path), "--strict"])
    return {0: "accept", 1: "reject"}.get(rc, f"error:{rc}"), out


RUNNERS = {"rust": rust, "ts": ts, "java": java, "go": go, "python": python}
ACT_RUNNERS = {"rust": actuator_rust, "ts": actuator_ts}


def check_corpus(title, corpus, validators, runners):
    failures, disagreements = [], []
    width = max(len(p.name) for p in corpus.iterdir() if p.is_dir())
    print(f"\n{title} ({corpus})")
    print(f"{'case':<{width}}  {'expected':<8}  " + "  ".join(f"{v:<8}" for v in validators))
    for case in sorted(p for p in corpus.iterdir() if p.is_dir()):
        expected = json.loads((case / "expected.json").read_text())
        known = expected.get("known_disagreement", {})
        unknown = set(known) - set(validators)
        if unknown:
            failures.append(f"{case.name}: known_disagreement names unknown validators {sorted(unknown)}")
        cells = []
        for name in validators:
            verdict, output = runners[name](case / "input.csv")
            want = known.get(name, expected["verdict"])
            mark = " "
            if name in known:
                mark = "*"
                disagreements.append(f"{case.name}: {name} -> {verdict} (expected {expected['verdict']})")
            if verdict != want:
                mark = "!"
                failures.append(f"{case.name}: {name} gave {verdict}, expected {want}")
            elif (verdict == "reject" and expected.get("reason") and output
                  and expected["reason"] not in output and name not in known):
                mark = "?"
                failures.append(f"{case.name}: {name} rejected without reason {expected['reason']!r}: {output.strip()[:160]}")
            cells.append(f"{verdict + mark:<8}")
        print(f"{case.name:<{width}}  {expected['verdict']:<8}  " + "  ".join(cells))
    if disagreements:
        print(f"\n{len(disagreements)} known disagreement(s):")
        for line in disagreements:
            print("  " + line)
    return failures


failures = check_corpus("telemetry", CORPUS, VALIDATORS, RUNNERS)
failures += check_corpus("actuator", ACT_CORPUS, ACT_VALIDATORS, ACT_RUNNERS)
print("\n* known disagreement (recorded in expected.json)   ! unexpected verdict   ? reason missing")
if failures:
    print(f"\nFAIL: {len(failures)} problem(s):")
    for line in failures:
        print("  " + line)
    sys.exit(1)
print("\nvectors: all validators match expected.json")
PY
