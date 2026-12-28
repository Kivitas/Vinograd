"""Offline benchmark tool: output shape and the 10^5-row regression gate."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import vinograd_offline_benchmark as bench  # noqa: E402

SCRIPT = ROOT / "tools" / "vinograd_offline_benchmark.py"


def case(records: int, elapsed: float) -> dict:
    return {"records": records, **{stage: {"elapsed_seconds": elapsed} for stage in bench.STAGES}}


class BenchmarkTest(unittest.TestCase):
    def test_regression_gate_only_applies_at_100k_rows(self):
        baseline = {"cases": [case(1000, 0.01), case(100_000, 1.0), case(10_000_000, 100.0)]}
        current = [case(1000, 5.0), case(100_000, 1.19), case(10_000_000, 500.0)]
        self.assertEqual(bench.regressions(current, baseline, 0.20), [])
        slower = [case(1000, 0.01), case(100_000, 1.30), case(10_000_000, 100.0)]
        problems = bench.regressions(slower, baseline, 0.20)
        self.assertEqual(len(problems), 3)
        self.assertTrue(all("100000 rows regressed" in problem for problem in problems))
        self.assertTrue(all("30.0%" in problem for problem in problems))
        # A baseline without the gate size, or an empty baseline, never fails.
        self.assertEqual(bench.regressions(slower, {"cases": [case(1000, 0.01)]}, 0.20), [])
        self.assertEqual(bench.regressions(slower, {}, 0.20), [])

    def test_small_run_writes_measurements(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "bench.json"
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "--sizes", "120", "--output", str(output)],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(len(data["cases"]), 1)
            measured = data["cases"][0]
            self.assertEqual(measured["records"], 120)
            self.assertGreater(measured["html_bytes"], 0)
            self.assertGreater(measured["fixture_bytes"], 0)
            for stage in bench.STAGES:
                self.assertGreater(measured[stage]["elapsed_seconds"], 0)
                self.assertIsNotNone(measured[stage]["peak_rss_bytes"])
            self.assertIsNotNone(measured["import"]["tracemalloc_peak_bytes"])
            self.assertIsNone(measured["view"]["tracemalloc_peak_bytes"])
            self.assertIsNone(measured["first_plot_ms"])
            self.assertEqual(data["regression_gate"]["records"], 100_000)
            self.assertEqual(data["regression_gate"]["problems"], [])
            baseline = Path(tmp) / "baseline.json"
            baseline.write_text(json.dumps({"cases": [case(100_000, 0.001)]}), encoding="utf-8")
            command = [
                sys.executable,
                str(SCRIPT),
                "--sizes",
                "120",
                "--baseline",
                str(baseline),
                "--output",
                str(output),
            ]
            gated = subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
            self.assertEqual(gated.returncode, 0, gated.stderr)
            written = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(written["regression_gate"]["baseline"], str(baseline))

    def test_size_parser_rejects_bad_input(self):
        self.assertEqual(bench.parse_sizes("1000, 100000,1000"), (1000, 100000))
        for bad in ("", "0", "abc", "1,,x"):
            with self.assertRaises(argparse.ArgumentTypeError):
                bench.parse_sizes(bad)


if __name__ == "__main__":
    unittest.main()
