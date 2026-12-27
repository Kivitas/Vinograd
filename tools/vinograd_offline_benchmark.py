"""Measure the offline reviewer with generated presentation-only records."""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import csv
from io import StringIO
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
from time import perf_counter


RECORD_COUNTS = (1_000, 10_000, 100_000)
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

    started = perf_counter()
    if stage == "import":
        load_bundle(source)
    else:
        with redirect_stdout(StringIO()):
            status = review_main([stage, str(source), "--output", str(output)])
        if status:
            raise SystemExit(status)
    elapsed_seconds = perf_counter() - started

    try:
        import resource
    except ImportError:
        peak_rss_bytes = None
    else:
        peak_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        peak_rss_bytes = peak_rss if sys.platform == "darwin" else peak_rss * 1024
    print(json.dumps({"elapsed_seconds": elapsed_seconds, "peak_rss_bytes": peak_rss_bytes}))


def measure_stage(stage: str, source: Path, output: Path) -> dict:
    command = [sys.executable, str(SCRIPT), "--worker", stage, str(source), str(output)]
    process = subprocess.run(command, check=True, stdout=subprocess.PIPE, text=True, timeout=120)  # noqa: S603 (argv list, no shell)
    return json.loads(process.stdout)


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


def main() -> None:
    if len(sys.argv) == 5 and sys.argv[1] == "--worker" and sys.argv[2] in STAGES:
        run_worker(sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--browser", help="Chromium executable for optional first-plot timing")
    args = parser.parse_args()
    browser = shutil.which(args.browser) if args.browser else None
    if args.browser and not browser:
        parser.error(f"Chromium executable not found: {args.browser}")

    results = []
    try:
        with tempfile.TemporaryDirectory(prefix="vinograd-offline-benchmark-") as directory:
            for count in RECORD_COUNTS:
                case = Path(directory) / str(count)
                case.mkdir()
                source = case / "telemetry.csv"
                page = case / "review.html"
                write_fixture(source, count)
                results.append({
                    "records": count,
                    "import": measure_stage("import", source, case),
                    "view": measure_stage("view", source, page),
                    "export": measure_stage("export", source, case / "report"),
                    "first_plot_ms": measure_first_plot(browser, page) if browser else None,
                })
    except subprocess.CalledProcessError as error:
        parser.exit(1, f"Benchmark command failed with status {error.returncode}: {error.stderr or ''}\n")
    except (ValueError, OSError, subprocess.TimeoutExpired) as error:
        parser.exit(1, f"Benchmark failed: {error}\n")

    output = {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "first_plot_timing": "Offline page load to initial chart draw" if browser else "Not measured",
        "browser": browser,
        "cases": results,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, indent=2) + "\n", encoding="utf-8")
    print(args.output)


if __name__ == "__main__":
    main()
