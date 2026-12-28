#!/usr/bin/env python3
"""Explainable telemetry analytics (offline, standard library only).

Detectors, all deterministic and inspectable:
  1. Schema/physics rules (hard bounds, discrete state sanity).
  2. Causal rolling z-scores per channel (past window only, so a spike
     cannot inflate its own baseline).
  3. Cross-channel consistency: a temperature rise without a CPU-load
     rise, or GNSS loss without a state change, is flagged as incoherent.
  4. Distribution drift: first-half vs second-half standardised shift.

Predictive maintenance is a transparent heuristic over fault density,
vibration burden and battery/thermal trend, converted to an estimated
records-to-threshold. It is explicitly labelled heuristic - no trained
weights are claimed.

Model backends: `backends()` reports whether onnxruntime / torch /
tensorflow are importable on this host. Nothing is silently substituted:
if none is present, the deterministic baseline runs and says so.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
from generated_fields import FLOAT_BOUNDS, SCHEMA_VERSION

MODEL_ID = "baseline-rules-zscore"
MODEL_VERSION = "2.0.0"
Z_THRESHOLD = 6.0
WINDOW = 50
CHANNELS = [
    "vibration_mm_s",
    "temp_c",
    "pressure_hpa",
    "accel_x",
    "accel_y",
    "battery_pct",
    "cpu_temp_c",
    "ram_used_pct",
]

STATE_NAMES = {0: "BOOT", 1: "NOMINAL", 2: "DEGRADED", 3: "SAFE", 4: "FAULT", 5: "RECOVERY"}


def backends() -> dict[str, bool]:
    """Which optional ML runtimes are importable here (no import side effects)."""
    return {
        name: importlib.util.find_spec(mod) is not None
        for name, mod in (("onnxruntime", "onnxruntime"), ("pytorch", "torch"), ("tensorflow", "tensorflow"))
    }


def _f(row: dict, name: str) -> float:
    try:
        return float(row[name])
    except (KeyError, TypeError, ValueError):
        return math.nan


def _i(row: dict, name: str) -> int:
    try:
        return int(row[name])
    except (KeyError, TypeError, ValueError):
        return -1


def _classify(row: dict) -> str:
    state = _i(row, "sys_state")
    return STATE_NAMES.get(state, "UNKNOWN")


def analyse(rows: list[dict]) -> dict:
    findings: list[dict] = []
    history: dict[str, list[float]] = {c: [] for c in CHANNELS}
    state_counts: dict[str, int] = {}
    fault_rows = 0
    prev: dict | None = None

    for i, row in enumerate(rows):
        # Schema bounds first: a row violating them is quarantined upstream,
        # but analytics still reports it rather than pretending it is fine.
        violation = None
        for name, (_idx, lo, hi) in FLOAT_BOUNDS.items():
            v = _f(row, name)
            if not math.isfinite(v):
                violation = f"{name}:non_finite"
                break
            if v < lo or v > hi:
                violation = f"{name}:out_of_range({v})"
                break
        if violation:
            findings.append({"seq": i, "kind": "schema_violation", "why": violation, "contributors": [violation]})
            continue

        state = _classify(row)
        state_counts[state] = state_counts.get(state, 0) + 1
        faults = _i(row, "faults")
        if faults != 0:
            fault_rows += 1

        # Rule checks.
        vib = _f(row, "vibration_mm_s")
        temp = _f(row, "temp_c")
        if vib > 10.0:
            findings.append(
                {
                    "seq": i,
                    "kind": "high_vibration",
                    "why": f"vibration={vib:.2f} mm/s > 10.0 limit",
                    "contributors": [f"vibration_mm_s={vib:.2f}"],
                }
            )
        if temp > 60.0 or temp < -40.0:
            findings.append(
                {
                    "seq": i,
                    "kind": "temp_out_of_bounds",
                    "why": f"temp={temp:.2f} C outside [-40,60]",
                    "contributors": [f"temp_c={temp:.2f}"],
                }
            )
        if state in ("SAFE", "FAULT"):
            findings.append(
                {
                    "seq": i,
                    "kind": "non_nominal_state",
                    "why": f"sys_state={state}",
                    "contributors": [f"sys_state={state}", f"faults={faults}"],
                }
            )

        # Causal z-score sweep.
        for c in CHANNELS:
            window = history[c][-WINDOW:]
            v = _f(row, c)
            if len(window) >= 10:
                sd = statistics.pstdev(window)
                if sd > 1e-9:
                    mean = statistics.fmean(window)
                    z = abs(v - mean) / sd
                    if z > Z_THRESHOLD:
                        findings.append(
                            {
                                "seq": i,
                                "kind": f"zscore_{c}",
                                "why": f"{c}={v:.4g} vs mean {mean:.4g} sd {sd:.4g} z={z:.1f}",
                                "contributors": [f"{c}={v:.4g}", f"window_mean={mean:.4g}"],
                            }
                        )
            history[c].append(v)

        # Cross-channel coherence: GNSS loss must be accompanied by a
        # state change, otherwise the telemetry is internally inconsistent.
        if prev is not None:
            if _i(row, "satellites") == 0 and _i(prev, "satellites") > 0 and state == "NOMINAL":
                findings.append(
                    {
                        "seq": i,
                        "kind": "incoherent_gnss_loss",
                        "why": "satellites dropped to 0 while state stayed NOMINAL",
                        "contributors": ["satellites=0", "sys_state=NOMINAL"],
                    }
                )
            if _f(row, "cpu_temp_c") - _f(prev, "cpu_temp_c") > 5.0 and _f(row, "ram_used_pct") < 25.0:
                findings.append(
                    {
                        "seq": i,
                        "kind": "incoherent_thermal_step",
                        "why": "CPU temperature step without reported load",
                        "contributors": [f"cpu_delta={_f(row, 'cpu_temp_c') - _f(prev, 'cpu_temp_c'):.2f}"],
                    }
                )
        prev = row

    drift = _drift(rows)
    maintenance = _predictive_maintenance(rows)
    return {
        "schema_version": SCHEMA_VERSION,
        "model": {
            "id": MODEL_ID,
            "version": MODEL_VERSION,
            "kind": "deterministic heuristic",
            "backends_available": backends(),
        },
        "rows": len(rows),
        "state_counts": state_counts,
        "findings": findings[:200],
        "finding_count": len(findings),
        "fault_rows": fault_rows,
        "drift": drift,
        "maintenance": maintenance,
        "health": {
            "degradation_score_heuristic": maintenance["degradation_score"],
            "interpretation": "heuristic over fault/vibration/battery density; not a trained model",
            "advice": maintenance["advice"],
        },
    }


def _drift(rows: list[dict]) -> dict:
    if len(rows) < 20:
        return {"status": "insufficient_data"}
    half = len(rows) // 2
    out = {}
    for c in CHANNELS:
        first = [_f(r, c) for r in rows[:half]]
        second = [_f(r, c) for r in rows[half:]]
        first = [v for v in first if math.isfinite(v)]
        second = [v for v in second if math.isfinite(v)]
        if not first or not second:
            continue
        sd = statistics.pstdev(first) or 1e-9
        shift = abs(statistics.fmean(second) - statistics.fmean(first)) / sd
        out[c] = round(shift, 4)
    worst = max(out.items(), key=lambda kv: kv[1]) if out else ("", 0.0)
    return {
        "standardised_shift": out,
        "worst_channel": worst[0],
        "worst_shift": worst[1],
        "status": "drift" if worst[1] > 2.0 else "stable",
    }


def _predictive_maintenance(rows: list[dict]) -> dict:
    n = max(len(rows), 1)
    vib_burden = sum(1 for r in rows if _f(r, "vibration_mm_s") > 10.0) / n
    fault_density = sum(1 for r in rows if _i(r, "faults") != 0) / n
    batteries = [_f(r, "battery_pct") for r in rows if math.isfinite(_f(r, "battery_pct"))]
    cpu = [_f(r, "cpu_temp_c") for r in rows if math.isfinite(_f(r, "cpu_temp_c"))]

    # Battery trend per record (negative slope = discharging).
    slope = 0.0
    if len(batteries) > 10:
        xs = range(len(batteries))
        mean_x = statistics.fmean(xs)
        mean_y = statistics.fmean(batteries)
        denom = sum((x - mean_x) ** 2 for x in xs) or 1
        slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, batteries, strict=True)) / denom

    degradation = min(1.0, 0.6 * fault_density + 0.6 * vib_burden + max(0.0, -slope * 1000.0))
    records_to_20pct = None
    if slope < -1e-9 and batteries:
        records_to_20pct = int(max(0.0, (batteries[-1] - 20.0) / abs(slope)))

    hot = sum(1 for v in cpu if v > 80.0) / max(len(cpu), 1)
    if degradation > 0.3 or hot > 0.1:
        advice = "schedule inspection: repeated faults or thermal stress"
    elif degradation > 0.05:
        advice = "monitor: minor vibration/fault activity"
    else:
        advice = "no action indicated"
    return {
        "degradation_score": round(degradation, 4),
        "battery_slope_pct_per_record": round(slope, 6),
        "records_to_20pct_battery": records_to_20pct,
        "thermal_stress_fraction": round(hot, 4),
        "advice": advice,
        "method": "linear battery trend + fault/vibration density (heuristic)",
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("csv_path")
    ap.add_argument("--output", help="write JSON report here (default stdout)")
    args = ap.parse_args(argv)
    import csv

    with open(args.csv_path, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    report = analyse(rows)
    text = json.dumps(report, indent=2)
    if args.output:
        os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        print(
            json.dumps(
                {
                    "findings": report["finding_count"],
                    "drift": report["drift"].get("status"),
                    "degradation": report["maintenance"]["degradation_score"],
                    "backends": report["model"]["backends_available"],
                }
            )
        )
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
