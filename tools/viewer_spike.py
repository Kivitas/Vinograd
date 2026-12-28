#!/usr/bin/env python3
"""Viewer data-pipeline spike: how far does the single-file review page scale?

Generates synthetic bundles (sine and noise channels, a few events, no coordinates), builds
review.html for each with the production generator, and measures generation time, peak memory,
HTML size and Chromium time-to-first-chart-draw over file://. It also builds an export-time
MinMaxLTTB reduction of the larger bundles, sized from chart width x devicePixelRatio, and
reports how closely its rasterized trace matches the full-resolution trace.

The results feed docs/adr/0001-viewer-data-pipeline.md. This is a measurement tool, not part
of the release pipeline:

    python3 tools/viewer_spike.py --output build/viewer-spike
    python3 tools/viewer_spike.py --rows 1000,100000 --runs 1   # quicker

Browser timing needs Node with the `playwright` package and its Chromium; without them the
browser columns are reported as not measured.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
from pathlib import Path
import random
import shutil
import statistics
import subprocess
import sys
from time import perf_counter

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

ORIGIN_US = 1_700_000_000_000_000
PERIOD_US = 10_000  # 100 Hz
CHANNELS = {
    # name: (offset, amplitude, cycles over the recording, noise)
    "altitude_m": (1200.0, 900.0, 1.0, 4.0),
    "pitch_deg": (0.0, 40.0, 3.0, 1.5),
    "roll_deg": (0.0, 150.0, 7.0, 3.0),
    "gyro_x": (0.0, 120.0, 11.0, 8.0),
    "gyro_y": (0.0, 90.0, 13.0, 8.0),
    "gyro_z": (0.0, 60.0, 17.0, 8.0),
    "vertical_speed_mps": (0.0, 80.0, 1.0, 2.0),
    "mach": (0.8, 0.6, 2.0, 0.01),
    "thrust_n": (9000.0, 6000.0, 2.0, 150.0),
    "mass_kg": (400.0, 100.0, 0.5, 0.2),
}
EVENTS = ("Synthetic start", "Synthetic phase A", "Synthetic phase B", "Synthetic spike", "Synthetic end")

# Chart geometry for the reduction. The widest chart in the current layout is measured by the
# browser run (see the report); 1000 CSS px x devicePixelRatio 2 covers it with headroom.
CHART_CSS_WIDTH = 1000
DEVICE_PIXEL_RATIO = 2
MINMAX_RATIO = 4
RASTER_HEIGHT = 200

BROWSER_SCRIPT = r"""
const { chromium } = require("playwright");
const [page, runs] = [process.argv[1], Number(process.argv[2])];
(async () => {
  const browser = await chromium.launch({ args: ["--enable-precise-memory-info"] });
  const results = [];
  try {
    for (let run = 0; run < runs; run++) {
      const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 1 });
      const tab = await context.newPage();
      const errors = [];
      tab.on("pageerror", error => errors.push(String(error)));
      await tab.addInitScript(() => {
        window.__cspViolations = [];
        document.addEventListener("securitypolicyviolation", e => window.__cspViolations.push(e.violatedDirective));
      });
      const started = Date.now();
      await tab.goto("file://" + page, { waitUntil: "commit", timeout: 600000 });
      await tab.waitForFunction(() => performance.getEntriesByName("offline-first-frame").length > 0
, null, { timeout: 600000, polling: 50 });
      const wall = Date.now() - started;
      const metrics = await tab.evaluate(() => {
        const mark = name => performance.getEntriesByName(name)[0]?.startTime ?? null;
        const nav = performance.getEntriesByType("navigation")[0];
        const chart = document.querySelector("#chart-list canvas");
        return {
          first_plot_ms: mark("offline-first-plot"),
          first_frame_ms: mark("offline-first-frame"),
          dom_content_loaded_ms: nav ? nav.domContentLoadedEventEnd : null,
          js_heap_bytes: performance.memory ? performance.memory.usedJSHeapSize : null,
          chart_css_width: chart ? chart.getBoundingClientRect().width : null,
          csp_violations: window.__cspViolations.length,
        };
      });
      // Full re-layout and redraw of every visible chart, as after a zoom or resize.
      metrics.redraw_ms = await tab.evaluate(() => {
        const started = performance.now();
        document.getElementById("reset").click();
        return performance.now() - started;
      });
      results.push({ ...metrics, wall_ms: wall, errors });
      await context.close();
    }
  } finally {
    await browser.close();
  }
  console.log(JSON.stringify(results));
})().catch(error => { console.error(error); process.exit(1); });
"""


def write_bundle(directory: Path, rows: int, seed: int = 7) -> None:
    """Write a synthetic bundle with all ten reviewed channels and a few events."""
    directory.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)  # noqa: S311 - reproducible synthetic data, not security
    names = list(CHANNELS)
    with (directory / "telemetry.csv").open("w", newline="", encoding="utf-8") as target:
        writer = csv.writer(target)
        writer.writerow(["timestamp_us", "seq", *names])
        for index in range(rows):
            phase = index / max(rows - 1, 1)
            values = []
            for offset, amplitude, cycles, noise in CHANNELS.values():
                value = offset + amplitude * math.sin(2 * math.pi * cycles * phase) + rng.gauss(0, noise)
                values.append(f"{value:.4f}")
            # One short synthetic spike so reductions have an extreme worth keeping.
            if index == rows * 2 // 3:
                values[0] = f"{float(values[0]) + 3000:.4f}"
            writer.writerow([ORIGIN_US + index * PERIOD_US, index, *values])
    last = rows - 1
    marks = (0, last // 4, last // 2, rows * 2 // 3, last)
    events = [
        {"timestamp_us": ORIGIN_US + index * PERIOD_US, "label": label}
        for index, label in zip(marks, EVENTS, strict=True)
    ]
    (directory / "events.json").write_text(json.dumps(events), encoding="utf-8")
    manifest = {
        "version": 1,
        "telemetry_schema": "4.0",
        "time_reference": "utc_epoch_us",
        "title": f"Synthetic spike bundle ({rows} rows)",
        "provenance": "Generated sine and noise values; no coordinates",
        "telemetry": "telemetry.csv",
        "events": "events.json",
    }
    (directory / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def read_columns(bundle: Path) -> tuple[list[int], dict[str, list[float]]]:
    with (bundle / "telemetry.csv").open(newline="", encoding="utf-8") as source:
        reader = csv.reader(source)
        header = next(reader)
        stamps: list[int] = []
        columns: dict[str, list[float]] = {name: [] for name in header[2:]}
        keys = list(columns)
        for row in reader:
            stamps.append(int(row[0]))
            for key, value in zip(keys, row[2:], strict=True):
                columns[key].append(float(value))
    return stamps, columns


def minmax_lttb(x: list[float], y: list[float], n_out: int, ratio: int = MINMAX_RATIO) -> list[int]:
    """Return indices chosen by MinMaxLTTB (min/max preselection, then LTTB).

    Guards: n_out >= n returns every index; first and last points are always kept; equal values
    collapse to one candidate per bucket. Callers pass strictly increasing x without NaNs (the
    importer already rejects non-monotonic time and maps non-finite values to missing).
    """
    n = len(x)
    if n_out >= n or n <= 2:
        return list(range(n))
    n_out = max(n_out, 3)
    # 1. Min/max preselection over equal-count buckets of the interior points.
    buckets = min(n - 2, n_out * ratio // 2)
    candidates = [0]
    for bucket in range(buckets):
        start = 1 + (n - 2) * bucket // buckets
        stop = 1 + (n - 2) * (bucket + 1) // buckets
        if start >= stop:
            continue
        low = high = start
        for index in range(start + 1, stop):
            if y[index] < y[low]:
                low = index
            elif y[index] > y[high]:
                high = index
        candidates.extend(sorted({low, high}))
    candidates.append(n - 1)
    if n_out >= len(candidates):
        return candidates
    # 2. Largest-triangle-three-buckets over the candidates.
    m = len(candidates)
    selected = [candidates[0]]
    width = (m - 2) / (n_out - 2)
    previous = candidates[0]
    for bucket in range(n_out - 2):
        start = int(bucket * width) + 1
        stop = int((bucket + 1) * width) + 1
        next_start, next_stop = stop, min(int((bucket + 2) * width) + 1, m)
        if next_start >= next_stop:
            next_start, next_stop = m - 1, m
        span = candidates[next_start:next_stop]
        mean_x = sum(x[i] for i in span) / len(span)
        mean_y = sum(y[i] for i in span) / len(span)
        best, best_area = candidates[start], -1.0
        for i in candidates[start:stop]:
            area = abs((x[previous] - mean_x) * (y[i] - y[previous]) - (x[previous] - x[i]) * (mean_y - y[previous]))
            if area > best_area:
                best, best_area = i, area
        selected.append(best)
        previous = best
    selected.append(candidates[-1])
    return selected


def m4(x: list[float], y: list[float], columns: int) -> list[int]:
    """Return M4 indices (first, min, max, last per pixel column): pixel-exact, ~4 points per column."""
    chosen: list[int] = []
    x0, x1 = x[0], x[-1]
    scale = (columns - 1) / (x1 - x0) if x1 > x0 else 0
    start = 0
    while start < len(x):
        column = round((x[start] - x0) * scale)
        stop = start
        low = high = start
        while stop < len(x) and round((x[stop] - x0) * scale) == column:
            if y[stop] < y[low]:
                low = stop
            if y[stop] > y[high]:
                high = stop
            stop += 1
        chosen.extend(sorted({start, low, high, stop - 1}))
        start = stop
    return chosen


def raster_spans(x: list[float], y: list[float], columns: int, lo: float, hi: float) -> list[tuple[int, int] | None]:
    """Approximate a 1 px polyline raster as one covered [top, bottom] span per pixel column."""
    x0, x1 = x[0], x[-1]
    scale_x = (columns - 1) / (x1 - x0) if x1 > x0 else 0
    scale_y = (RASTER_HEIGHT - 1) / (hi - lo) if hi > lo else 0
    spans: list[list[int] | None] = [None] * columns
    px = [(t - x0) * scale_x for t in x]
    py = [(v - lo) * scale_y for v in y]

    def cover(column: int, a: float, b: float) -> None:
        top, bottom = round(min(a, b)), round(max(a, b))
        span = spans[column]
        if span is None:
            spans[column] = [top, bottom]
        else:
            span[0] = min(span[0], top)
            span[1] = max(span[1], bottom)

    for index in range(len(px)):
        cx = round(px[index])
        cover(cx, py[index], py[index])
        if index:
            ax, ay, bx, by = px[index - 1], py[index - 1], px[index], py[index]
            first, last = round(ax), cx
            for column in range(first, last + 1):
                # Segment's y range inside this pixel column.
                left = max(ax, column - 0.5)
                right = min(bx, column + 0.5)
                if right < left or bx == ax:
                    continue
                ya = ay + (by - ay) * (left - ax) / (bx - ax)
                yb = ay + (by - ay) * (right - ax) / (bx - ax)
                cover(column, ya, yb)
    return [tuple(span) if span else None for span in spans]


def raster_mismatch(reference: list, candidate: list) -> float:
    """Fraction of reference line pixels that differ (symmetric difference / reference pixels)."""
    differ = total = 0
    for ref, cand in zip(reference, candidate, strict=True):
        ref_pixels = set(range(ref[0], ref[1] + 1)) if ref else set()
        cand_pixels = set(range(cand[0], cand[1] + 1)) if cand else set()
        differ += len(ref_pixels ^ cand_pixels)
        total += len(ref_pixels)
    return differ / total if total else 0.0


def write_reduced_bundle(source: Path, target: Path, n_out: int) -> dict:
    """Write an export-time reduction: union of per-channel MinMaxLTTB rows at n_out bins."""
    started = perf_counter()
    stamps, columns = read_columns(source)
    x = [float(stamp - stamps[0]) for stamp in stamps]
    keep: set[int] = set()
    per_channel = {}
    for name, values in columns.items():
        chosen = minmax_lttb(x, values, n_out)
        per_channel[name] = chosen
        keep.update(chosen)
    rows = sorted(keep)
    target.mkdir(parents=True, exist_ok=True)
    with (target / "telemetry.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        # No seq column: the reduced rows are deliberately non-contiguous, so seq-derived gap
        # detection would mark every dropped row as a gap. A real level must carry gaps explicitly.
        writer.writerow(["timestamp_us", *columns])
        for index in rows:
            writer.writerow([stamps[index], *(f"{columns[name][index]:.4f}" for name in columns)])
    shutil.copy(source / "events.json", target / "events.json")
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    manifest["title"] += f" - MinMaxLTTB {n_out} bins/channel"
    (target / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    reduce_seconds = perf_counter() - started

    # Fidelity for one channel with a deliberate spike, rasterized at the bin count (one output
    # point per device pixel, the worst case) and at the CSS width (devicePixelRatio 1 display).
    name = "altitude_m"
    values = columns[name]
    lo, hi = min(values), max(values)
    chosen = per_channel[name]
    stride_step = max(1, len(x) // n_out)
    stride = list(range(0, len(x), stride_step))
    m4_points = m4(x, values, n_out)
    fidelity = {}
    for label, width in (("device_px", n_out), ("css_px", n_out // DEVICE_PIXEL_RATIO)):
        reference = raster_spans(x, values, width, lo, hi)
        for method, indices in (("minmaxlttb", chosen), ("stride", stride), ("m4", m4_points)):
            reduced = raster_spans([x[i] for i in indices], [values[i] for i in indices], width, lo, hi)
            fidelity[f"{method}_{label}"] = raster_mismatch(reference, reduced)
    # Bin-multiplier sweep (ADR open item): MinMaxLTTB at 1x, 2x, 4x bins on three channels.
    sweep = {}
    for sweep_name in ("altitude_m", "gyro_z", "mass_kg"):
        series = columns[sweep_name]
        low, high = min(series), max(series)
        reference = raster_spans(x, series, n_out, low, high)
        for multiplier in (1, 2, 4):
            indices = minmax_lttb(x, series, n_out * multiplier)
            reduced = raster_spans([x[i] for i in indices], [series[i] for i in indices], n_out, low, high)
            sweep[f"{sweep_name}_x{multiplier}"] = raster_mismatch(reference, reduced)
    per_channel_json = json.dumps(
        {
            name: {"t": [round(x[i] / 1e6, 6) for i in chosen], "v": [columns[name][i] for i in chosen]}
            for name, chosen in per_channel.items()
        },
        separators=(",", ":"),
    )
    return {
        "rows_kept": len(rows),
        "reduce_seconds": reduce_seconds,
        "points_per_channel": {name: len(chosen) for name, chosen in per_channel.items()},
        "m4_points_altitude": len(m4_points),
        "max_preserved": max(values[i] for i in chosen) == hi,
        "per_channel_json_bytes": len(per_channel_json),
        "pixel_mismatch": fidelity,
        "minmaxlttb_multiplier_sweep_device_px": sweep,
    }


def generate_worker(bundle: Path, output: Path) -> None:
    """Run load + render + write in a fresh process so peak RSS belongs to one page."""
    import resource

    from vinograd_offline import load_bundle, render_view

    started = perf_counter()
    data = load_bundle(bundle)
    loaded = perf_counter()
    page = render_view(data).encode("utf-8")
    rendered = perf_counter()
    output.write_bytes(page)
    finished = perf_counter()
    # VmHWM is reset by exec; ru_maxrss on Linux can carry the parent's high-water mark.
    try:
        status = Path("/proc/self/status").read_text(encoding="ascii")
        peak_bytes = next(int(line.split()[1]) * 1024 for line in status.splitlines() if line.startswith("VmHWM:"))
    except (OSError, StopIteration, ValueError):
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        peak_bytes = peak if sys.platform == "darwin" else peak * 1024
    print(
        json.dumps(
            {
                "load_seconds": loaded - started,
                "render_seconds": rendered - loaded,
                "generate_seconds": finished - started,
                "peak_rss_bytes": peak_bytes,
            }
        )
    )


def measure_generation(bundle: Path, output: Path) -> dict:
    process = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--worker", str(bundle), str(output)],
        check=True,
        capture_output=True,
        text=True,
        timeout=1800,
    )
    return json.loads(process.stdout)


def node_environment() -> dict:
    """Let `require("playwright")` find a globally installed package."""
    env = dict(os.environ)
    npm = shutil.which("npm")
    try:
        root = ""
        if npm:
            root = subprocess.run([npm, "root", "-g"], capture_output=True, text=True, timeout=30).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        root = ""
    env["NODE_PATH"] = os.pathsep.join(filter(None, [env.get("NODE_PATH"), root]))
    return env


def measure_browser(page: Path, runs: int) -> dict | None:
    node = shutil.which("node")
    if not node:
        return None
    process = subprocess.run(
        [node, "-e", BROWSER_SCRIPT, str(page.resolve()), str(runs)],
        capture_output=True,
        text=True,
        timeout=3600,
        env=node_environment(),
        check=False,
    )
    if process.returncode:
        print(f"browser measurement failed for {page}: {process.stderr[-2000:]}", file=sys.stderr)
        return None
    samples = json.loads(process.stdout.strip().splitlines()[-1])

    def median(key):
        values = [sample[key] for sample in samples if sample.get(key) is not None]
        return statistics.median(values) if values else None

    return {
        "runs": len(samples),
        "first_plot_ms": median("first_plot_ms"),
        "first_frame_ms": median("first_frame_ms"),
        "dom_content_loaded_ms": median("dom_content_loaded_ms"),
        "wall_ms": median("wall_ms"),
        "redraw_ms": median("redraw_ms"),
        "js_heap_bytes": median("js_heap_bytes"),
        "chart_css_width": median("chart_css_width"),
        "csp_violations": max(sample["csp_violations"] for sample in samples),
        "errors": sorted({error for sample in samples for error in sample["errors"]}),
    }


def markdown_table(cases: list[dict]) -> str:
    def number(value, digits=0, scale=1.0):
        return "n/m" if value is None else f"{value / scale:,.{digits}f}"

    lines = [
        "| Case | Rows in page | Generate (s) | Peak RSS (MB) | HTML (MB) | First plot (ms) "
        "| First frame (ms) | Redraw (ms) | JS heap (MB) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for case in cases:
        browser = case.get("browser") or {}
        lines.append(
            " | ".join(
                [
                    f"| {case['case']}",
                    f"{case['rows_in_page']:,}",
                    number(case["generation"]["generate_seconds"], 2),
                    number(case["generation"]["peak_rss_bytes"], 0, 1e6),
                    number(case["html_bytes"], 2, 1e6),
                    number(browser.get("first_plot_ms")),
                    number(browser.get("first_frame_ms")),
                    number(browser.get("redraw_ms")),
                    number(browser.get("js_heap_bytes"), 0, 1e6) + " |",
                ]
            )
        )
    return "\n".join(lines)


def main() -> None:
    if len(sys.argv) == 4 and sys.argv[1] == "--worker":
        generate_worker(Path(sys.argv[2]), Path(sys.argv[3]))
        return
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, default=Path("build/viewer-spike"))
    parser.add_argument("--rows", default="1000,100000,1000000", help="comma-separated row counts")
    parser.add_argument(
        "--reduce-from",
        type=int,
        default=100_000,
        help="also build a MinMaxLTTB reduction for bundles with at least this many rows",
    )
    parser.add_argument("--runs", type=int, default=3, help="browser runs per page (median reported)")
    args = parser.parse_args()
    counts = [int(value) for value in args.rows.split(",") if value]
    n_out = CHART_CSS_WIDTH * DEVICE_PIXEL_RATIO
    args.output.mkdir(parents=True, exist_ok=True)

    cases = []
    for rows in counts:
        bundle = args.output / f"bundle-{rows}"
        if bundle.exists():
            shutil.rmtree(bundle)
        started = perf_counter()
        write_bundle(bundle, rows)
        print(f"{rows} rows: bundle written in {perf_counter() - started:.1f}s", file=sys.stderr)
        variants = [(f"raw {rows:,}", bundle, rows, None)]
        if rows >= args.reduce_from:
            reduced = args.output / f"bundle-{rows}-minmaxlttb"
            if reduced.exists():
                shutil.rmtree(reduced)
            reduction = write_reduced_bundle(bundle, reduced, n_out)
            variants.append((f"{rows:,} -> MinMaxLTTB {n_out}", reduced, reduction["rows_kept"], reduction))
        for name, source, rows_in_page, reduction in variants:
            page = source / "review.html"
            generation = measure_generation(source, page)
            print(f"{name}: generated in {generation['generate_seconds']:.1f}s", file=sys.stderr)
            browser = measure_browser(page, args.runs)
            cases.append(
                {
                    "case": name,
                    "source_rows": rows,
                    "rows_in_page": rows_in_page,
                    "generation": generation,
                    "html_bytes": page.stat().st_size,
                    "browser": browser,
                    "reduction": reduction,
                }
            )
            print(json.dumps(cases[-1]), file=sys.stderr)

    try:
        chromium = (
            subprocess.run(
                [
                    shutil.which("node") or "node",
                    "-e",
                    "require('playwright').chromium.launch()"
                    ".then(async b => { console.log(b.version()); await b.close(); })",
                ],
                capture_output=True,
                text=True,
                timeout=60,
                env=node_environment(),
            ).stdout.strip()
            or None
        )
    except OSError:
        chromium = None
    result = {
        "python": sys.version.split()[0],
        "cpu_count": os.cpu_count(),
        "chromium": chromium,
        "viewport": "1280x900 CSS px, deviceScaleFactor 1, file://",
        "reduction_bins": n_out,
        "cases": cases,
    }
    (args.output / "results.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(markdown_table(cases))
    print(args.output / "results.json")


if __name__ == "__main__":
    main()
