#!/usr/bin/env python3
"""Benchmark engine + validation throughput over N records.

Timings are measured wall-clock on this host and written into the
report; nothing here is estimated. Run: make bench
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))


def run_timed(argv: list[str]) -> float:
    start = time.perf_counter()
    subprocess.run(argv, check=True, capture_output=True, text=True, cwd=ROOT)  # noqa: S603 (argv list, no shell)
    return time.perf_counter() - start


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--records", type=int, default=100000)
    ap.add_argument("--output", default=os.path.join("build", "benchmark.json"))
    args = ap.parse_args(argv)

    with tempfile.TemporaryDirectory() as td:
        scenario = os.path.join(td, "bench_scenario.json")
        csv_out = os.path.join(td, "bench.csv")
        subprocess.run(  # noqa: S603 (argv list, no shell)
            [
                sys.executable,
                "simulation/python-scenarios/generate_scenario.py",
                "--output",
                scenario,
                "--city",
                "San Francisco",
                "--seed",
                "1",
                "--duration-s",
                "60",
            ],
            check=True,
            capture_output=True,
            text=True,
            cwd=ROOT,
        )

        engine_s = run_timed(
            [
                os.path.join(ROOT, "build", "bin", "sim-engine"),
                "run",
                "--scenario",
                scenario,
                "--output",
                csv_out,
                "--steps",
                str(args.records),
            ]
        )
        guard_s = run_timed([os.path.join(ROOT, "build", "bin", "rust-guard"), "validate", csv_out, "--strict"])
        ts_s = run_timed(
            ["node", os.path.join(ROOT, "build", "bin", "ts-gate.js"), csv_out, "--min-rows", str(args.records)]
        )
        size = os.path.getsize(csv_out)

    report = {
        "records": args.records,
        "engine_seconds": round(engine_s, 4),
        "engine_records_per_second": round(args.records / max(engine_s, 1e-9), 1),
        "validator_seconds": round(guard_s, 4),
        "validator_records_per_second": round(args.records / max(guard_s, 1e-9), 1),
        "gate_seconds": round(ts_s, 4),
        "csv_bytes": size,
        "note": "measured on this host; rerun to reproduce",
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=2)
        fh.write("\n")
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
