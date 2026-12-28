"""Measure the offline reviewer with generated presentation-only records.

Three synthetic sizes: 10^3, 10^5 and 10^7 rows. For each size the tool records
parse time (import), peak RSS (resource), traced Python heap peak for the parse
(tracemalloc), view time and page size, report export time, and optionally the
browser time to first plot (Playwright Chromium, --browser). The synthetic
telemetry is presentation-only benchmark input, not a telemetry fixture.

With --baseline, a regression gate applies to the 10^5-row case only and only
to elapsed times: any stage more than 20% slower (--threshold) fails the run
with exit status 1. Smaller sizes are too noisy; the 10^7 case is informational.
Results are written as JSON for CI artifact storage.
"""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import csv
from io import StringIO
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
from time import perf_counter
from typing import Any

DEFAULT_SIZES = (1_000, 100_000, 10_000_000)
GATE_RECORDS = 100_000
STAGES = ("import", "view", "export")
SCRIPT = Path(__file__).resolve()


def write_fixture(path: Path, count: int) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["timestamp_us", "seq", "altitude_m", "vertical_speed_mps"])
        for index in range(count):
            altitude = "" if index % 211 == 0 else index % 17
            writer.writerow([1_000_000 + 10_000 * index, index, altitude, index % 7 - 3])


def run_worker(stage: str, source: Path, output: Path) -> None:
    from vinograd_offline import load_bundle, main as review_main

    import tracemalloc

    if stage == "import":
        tracemalloc.start()
    started = perf_counter()
    if stage == "import":
        load_bundle(source)
    else:
        with redirect_stdout(StringIO()):
            status = review_main([stage, str(source), "--output", str(output)])
        if status:
            raise SystemExit(status)
    elapsed_seconds = perf_counter() - started
    traced_peak_bytes: int | None = None
    if stage == "import":
        traced_peak_bytes = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()

    try:
        import resource
    except ImportError:
        peak_rss_bytes = None
    else:
        peak_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        peak_rss_bytes = peak_rss if sys.platform == "darwin" else peak_rss * 1024
    print(
        json.dumps(
            {
                "elapsed_seconds": elapsed_seconds,
                "peak_rss_bytes": peak_rss_bytes,
                "tracemalloc_peak_bytes": traced_peak_bytes,
            }
        )
    )


def measure_stage(stage: str, source: Path, output: Path, timeout_seconds: int = 1200) -> dict[str, Any]:
    command = [sys.executable, str(SCRIPT), "--worker", stage, str(source), str(output)]
    process = subprocess.run(  # noqa: S603 (argv list, no shell)
        command,
        check=True,
        stdout=subprocess.PIPE,
        text=True,
        timeout=timeout_seconds,
    )
    lines = [line for line in process.stdout.splitlines() if line.strip()]
    measured: dict[str, Any] = json.loads(lines[-1])
    return measured


def measure_first_plot(browser: str, page: Path) -> float:
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError as error:
        raise ValueError("--browser requires the Python playwright package") from error

    try:
        with sync_playwright() as playwright:
            chromium = playwright.chromium.launch(executable_path=browser, timeout=20_000)
            tab = chromium.new_page(offline=True)
            # Use the generated local page directly in a fresh, offline browser tab.
            # The start mark isolates page loading and chart drawing from browser startup.
            tab.evaluate("performance.mark('offline-benchmark-start')")
            tab.set_content(page.read_text(encoding="utf-8"), timeout=20_000)
            elapsed = tab.evaluate("""() => {
                const start = performance.getEntriesByName('offline-benchmark-start')[0];
                const plot = performance.getEntriesByName('offline-first-plot')[0];
                return start && plot ? plot.startTime - start.startTime : null;
            }""")
            chromium.close()
    except Error as error:
        raise ValueError(f"Chromium first-plot measurement failed: {error}") from error
    if elapsed is None:
        raise ValueError("Chromium completed without observing the first plot timing mark")
    return elapsed


def parse_sizes(text: str) -> tuple[int, ...]:
    sizes: list[int] = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            value = int(part)
        except ValueError as error:
            raise argparse.ArgumentTypeError(f"not an integer size: {part!r}") from error
        if value < 1:
            raise argparse.ArgumentTypeError("sizes must be positive")
        sizes.append(value)
    if not sizes:
        raise argparse.ArgumentTypeError("at least one size is required")
    return tuple(dict.fromkeys(sizes))


def regressions(
    current: list[dict[str, Any]],
    baseline: dict[str, Any],
    threshold: float,
    gate_records: int = GATE_RECORDS,
) -> list[str]:
    """Elapsed-time regressions over threshold at the gate size only; other sizes are informational."""
    baseline_cases = {case.get("records"): case for case in baseline.get("cases", [])}
    problems: list[str] = []
    for case in current:
        if case.get("records") != gate_records:
            continue
        old = baseline_cases.get(gate_records)
        if not old:
            continue
        for stage in STAGES:
            new_time = case.get(stage, {}).get("elapsed_seconds")
            old_time = old.get(stage, {}).get("elapsed_seconds")
            if not new_time or not old_time:
                continue
            if new_time > old_time * (1 + threshold):
                percent = (new_time / old_time - 1) * 100
                problems.append(
                    f"{stage} at {gate_records} rows regressed {percent:.1f}% "
                    f"({old_time:.3f}s -> {new_time:.3f}s, threshold {threshold * 100:.0f}%)"
                )
    return problems


def main() -> None:
    if len(sys.argv) == 5 and sys.argv[1] == "--worker" and sys.argv[2] in STAGES:
        run_worker(sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]))
        return
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--browser", help="Chromium executable for optional first-plot timing")
    parser.add_argument(
        "--sizes",
        type=parse_sizes,
        default=DEFAULT_SIZES,
        help="comma-separated row counts (default: 1000,100000,10000000)",
    )
    parser.add_argument("--baseline", type=Path, help="earlier benchmark JSON to compare against")
    parser.add_argument(
        "--threshold", type=float, default=0.20, help="allowed elapsed-time regression at 100000 rows (default: 0.20)"
    )
    args = parser.parse_args()
    browser = shutil.which(args.browser) if args.browser else None
    if args.browser and not browser:
        parser.error(f"Chromium executable not found: {args.browser}")
    baseline: dict[str, Any] | None = None
    if args.baseline:
        try:
            baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            parser.exit(1, f"Cannot read baseline {args.baseline}: {error}\n")

    results: list[dict[str, Any]] = []
    try:
        with tempfile.TemporaryDirectory(prefix="vinograd-offline-benchmark-") as directory:
            for count in args.sizes:
                case = Path(directory) / str(count)
                case.mkdir()
                source = case / "telemetry.csv"
                page = case / "review.html"
                write_fixture(source, count)
                imported = measure_stage("import", source, case)
                viewed = measure_stage("view", source, page)
                exported = measure_stage("export", source, case / "report")
                results.append(
                    {
                        "records": count,
                        "import": imported,
                        "view": viewed,
                        "export": exported,
                        "html_bytes": page.stat().st_size if page.exists() else None,
                        "fixture_bytes": source.stat().st_size,
                        "first_plot_ms": measure_first_plot(browser, page) if browser else None,
                    }
                )
    except subprocess.CalledProcessError as error:
        parser.exit(1, f"Benchmark command failed with status {error.returncode}: {error.stderr or ''}\n")
    except (ValueError, OSError, subprocess.TimeoutExpired) as error:
        parser.exit(1, f"Benchmark failed: {error}\n")

    problems = regressions(results, baseline, args.threshold) if baseline is not None else []
    output = {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "cpu_count": os.cpu_count(),
        "first_plot_timing": "Offline page load to initial chart draw" if browser else "Not measured",
        "browser": browser,
        "regression_gate": {
            "records": GATE_RECORDS,
            "threshold": args.threshold,
            "baseline": str(args.baseline) if args.baseline else None,
            "problems": problems,
        },
        "cases": results,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, indent=2) + "\n", encoding="utf-8")
    print(args.output)
    if problems:
        for problem in problems:
            print("regression: " + problem, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
