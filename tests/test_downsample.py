"""Export-time downsampling (tools/downsample.py) and the page levels built from it (ADR 0001)."""

import json
import math
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import downsample as ds  # noqa: E402
import vinograd_offline as review  # noqa: E402
import viewer_spike as spike  # noqa: E402

SCHEMA_UNITS = {
    field["name"]: field["unit"]
    for field in json.loads((ROOT / "schemas" / "telemetry.fields.json").read_text(encoding="utf-8"))["fields"]
}
MISMATCH_LIMIT = 0.05  # ADR 0001 / critique E10: at most 5% of line pixels may differ
ACCEPTANCE_COLUMNS = 2000
ACCEPTANCE_ROWS = 100_000


def drawn_across_gap(t, v, reduction, breaks=()):
    """Positions p where the reduced line from indices[p-1] to indices[p] crosses a gap but p is not in gaps."""
    bad = []
    cut = set(breaks)
    for position in range(1, len(reduction.indices)):
        if position in reduction.gaps:
            continue
        a, b = reduction.indices[position - 1], reduction.indices[position]
        if any(ds.is_missing(v[index]) for index in range(a, b + 1)) or any(a < index <= b for index in cut):
            bad.append(position)
    return bad


def noisy_channel(name, rows, seed=7):
    """One spike-tool channel (sine plus Gaussian noise at 4 decimals) on a 100 Hz timeline."""
    offset, amplitude, cycles, noise = spike.CHANNELS[name]
    rng = random.Random(seed)  # noqa: S311 - reproducible synthetic data
    values = [
        round(offset + amplitude * math.sin(2 * math.pi * cycles * index / (rows - 1)) + rng.gauss(0, noise), 4)
        for index in range(rows)
    ]
    if name == "altitude_m":
        values[rows * 2 // 3] += 3000
    return [index * 0.01 for index in range(rows)], values


def synthetic_data(rows, seed=11):
    """A load_bundle()-shaped recording built in memory: ten channels, one sequence gap, missing runs."""
    rng = random.Random(seed)  # noqa: S311 - reproducible synthetic data
    origin = spike.ORIGIN_US
    gap_at = rows // 2
    stamps = [origin + index * spike.PERIOD_US + (5_000_000 if index >= gap_at else 0) for index in range(rows)]
    times = [(stamp - origin) / 1_000_000 for stamp in stamps]
    sequences = [index + (500 if index >= gap_at else 0) for index in range(rows)]
    channels = []
    for position, (key, label) in enumerate(review.CHANNELS):
        offset, amplitude, cycles, noise = spike.CHANNELS[key]
        samples = [
            round(offset + amplitude * math.sin(2 * math.pi * cycles * index / rows) + noise * (rng.random() - 0.5), 4)
            for index in range(rows)
        ]
        # A run of missing values in some channels; the gap must not be bridged by any level.
        if position % 3 == 0:
            begin = rows // 5 + position
            samples[begin : begin + rows // 100] = [None] * (rows // 100)
        channels.append({"key": key, "label": label, "unit": SCHEMA_UNITS[key], "samples": samples})
    return {
        "title": f"In-memory synthetic recording ({rows} rows)",
        "provenance": "Generated in tests/test_downsample.py",
        "track_attribution": "Local coordinate grid",
        "telemetry_schema": "4.0",
        "bundle_version": 1,
        "origin_us": str(origin),
        "timestamps_us": [str(stamp) for stamp in stamps],
        "times": times,
        "sequences": sequences,
        "gaps": [index == gap_at for index in range(rows)],
        "channels": channels,
        "warnings": ["Sequence discontinuities occur before 1 recorded samples."],
        "artifacts": {"telemetry": "Imported recording", "events": "Absent", "status": "Absent", "track": "Absent"},
        "integrity": {"status": "unverified", "message": "In-memory recording; no checksums.", "files": []},
        "events": [{"time": times[rows // 4], "timestamp_us": str(stamps[rows // 4]), "label": "Synthetic mark"}],
        "status": None,
        "track": None,
    }


def embedded_page(html):
    blocks = review.SCRIPT_BLOCK.findall(html)
    return json.loads(next(body for attrs, body in blocks if "application/json" in attrs))


class BinCountTest(unittest.TestCase):
    def test_bins_are_css_width_times_device_pixel_ratio_rounded_up(self):
        self.assertEqual(ds.DESIGN_BINS, 2000)
        self.assertEqual(ds.bin_count(652, 1), 652)
        self.assertEqual(ds.bin_count(652.5, 1.5), 979)
        self.assertEqual(ds.bin_count(0.2, 1), 1)
        for width, ratio in ((0, 1), (-5, 2), (100, 0), (math.nan, 1), (100, math.inf)):
            with self.assertRaises(ds.ReviewError):
                ds.bin_count(width, ratio)


class DownsampleEdgeCaseTest(unittest.TestCase):
    METHODS = (("minmaxlttb", 1), ("minmaxlttb", 2), ("m4", 1))

    def reduce_all(self, t, v, bins, breaks=()):
        return {
            f"{method}x{multiplier}": ds.reduce(t, v, bins, method, multiplier, breaks)
            for method, multiplier in self.METHODS
        }

    def test_short_series_is_returned_whole(self):
        t = [0.0, 0.5, 1.0, 2.0, 3.5]
        v = [1.0, 3.0, -2.0, 4.0, 0.0]
        for name, reduction in self.reduce_all(t, v, 5).items():
            self.assertEqual(reduction.indices, [0, 1, 2, 3, 4], name)
            self.assertEqual(reduction.gaps, [], name)
        self.assertEqual(ds.minmax_lttb(t, v, 50).indices, [0, 1, 2, 3, 4])

    def test_empty_single_point_and_all_missing(self):
        for name, reduction in self.reduce_all([], [], 10).items():
            self.assertEqual((reduction.indices, reduction.gaps), ([], []), name)
        for name, reduction in self.reduce_all([4.0], [7.5], 10).items():
            self.assertEqual((reduction.indices, reduction.gaps), ([0], []), name)
        for name, reduction in self.reduce_all([0.0, 1.0, 2.0], [None, math.nan, None], 1).items():
            self.assertEqual((reduction.indices, reduction.gaps), ([], []), name)

    def test_all_equal_values_reduce_to_first_and_last(self):
        t = [index * 0.1 for index in range(10_000)]
        v = [5.0] * len(t)
        lttb = ds.minmax_lttb(t, v, 100)
        self.assertEqual((lttb.indices[0], lttb.indices[-1]), (0, len(t) - 1))
        self.assertLessEqual(len(lttb.indices), 100)
        self.assertEqual(sorted(set(lttb.indices)), lttb.indices)
        # M4 collapses first/min/max/last to at most 2 distinct points per column when all are equal.
        m4 = ds.m4(t, v, 100)
        self.assertLessEqual(len(m4.indices), 200)
        self.assertEqual({v[index] for index in m4.indices}, {5.0})

    def test_output_is_sorted_keeps_ends_and_respects_size(self):
        t, v = noisy_channel("gyro_z", 20_000)
        for name, reduction in self.reduce_all(t, v, 500).items():
            indices = reduction.indices
            self.assertEqual(indices, sorted(set(indices)), name)
            self.assertEqual((indices[0], indices[-1]), (0, len(t) - 1), name)
        self.assertEqual(len(ds.minmax_lttb(t, v, 500).indices), 500)
        self.assertEqual(len(ds.minmax_lttb(t, v, 500, ratio=1).indices), 500)
        m4 = ds.m4(t, v, 500)
        columns = ds.column_index(t, 500)
        per_column = {}
        for index in m4.indices:
            per_column[columns[index]] = per_column.get(columns[index], 0) + 1
        self.assertLessEqual(max(per_column.values()), 4)
        self.assertEqual(len(per_column), 500)
        # M4 always keeps the extremes.
        self.assertEqual(max(v[index] for index in m4.indices), max(v))
        self.assertEqual(min(v[index] for index in m4.indices), min(v))

    def test_missing_values_are_gap_boundaries_and_never_bridged(self):
        t, v = noisy_channel("pitch_deg", 12_000)
        v = list(v)
        v[3000:3400] = [None] * 400
        v[7000] = math.nan
        v[9001] = None
        breaks = [5000, 5001, 10_500]  # recording gaps reported by the caller (seq discontinuities)
        runs = ds.segments(t, v, breaks)
        self.assertEqual(
            runs, [(0, 3000), (3400, 5000), (5000, 5001), (5001, 7000), (7001, 9001), (9002, 10_500), (10_500, 12_000)]
        )
        for name, reduction in self.reduce_all(t, v, 300, breaks).items():
            self.assertEqual(drawn_across_gap(t, v, reduction, breaks), [], name)
            self.assertEqual(len(reduction.gaps), len(runs) - 1, name)
            kept = reduction.indices
            self.assertFalse(any(ds.is_missing(v[index]) for index in kept), name)
            # The isolated point between two breaks survives as a segment of its own.
            self.assertIn(5000, kept, name)

    def test_never_interpolates_values_or_times(self):
        t, v = noisy_channel("mass_kg", 5000)
        for name, reduction in self.reduce_all(t, v, 100).items():
            self.assertTrue(all(0 <= index < len(t) for index in reduction.indices), name)

    def test_non_monotonic_or_non_finite_time_is_rejected(self):
        for t in (
            [0.0, 1.0, 1.0],
            [0.0, 2.0, 1.0],
            [0.0, math.nan, 2.0],
            [0.0, math.inf, 2.0],
            [0.0, "1", 2.0],
            [0.0, True, 2.0],
        ):
            for method, multiplier in self.METHODS:
                with self.subTest(t=t, method=method), self.assertRaises(ds.ReviewError):
                    ds.reduce(t, [1.0, 2.0, 3.0], 2, method, multiplier)
        with self.assertRaisesRegex(ds.ReviewError, "position 2"):
            ds.check_times([0.0, 2.0, 1.0])

    def test_invalid_arguments_are_rejected(self):
        with self.assertRaises(ds.ReviewError):
            ds.reduce([0.0, 1.0], [1.0], 2, "m4")
        with self.assertRaises(ds.ReviewError):
            ds.reduce([0.0, 1.0], [1.0, 2.0], 2, "stride")
        with self.assertRaises(ds.ReviewError):
            ds.minmax_lttb([0.0, 1.0], [1.0, 2.0], 0)
        with self.assertRaises(ds.ReviewError):
            ds.m4([0.0, 1.0], [1.0, 2.0], 0)
        self.assertIs(review.ReviewError, ds.ReviewError)

    def test_tiny_output_sizes(self):
        t = [float(index) for index in range(10)]
        v = [float(index % 3) for index in range(10)]
        self.assertEqual(ds.minmax_lttb(t, v, 1).indices, [0])
        self.assertEqual(ds.minmax_lttb(t, v, 2).indices, [0, 9])
        self.assertEqual(ds.m4(t, v, 1).indices, [0, 2, 9])  # first = min, max, last


class SummaryFromRawTest(unittest.TestCase):
    """E11: summaries come from raw samples, even when the downsampled level drops the maximum."""

    def test_summary_max_survives_a_downsampler_that_drops_it(self):
        rows = 6000
        data = synthetic_data(rows)
        gyro = next(channel for channel in data["channels"] if channel["key"] == "gyro_z")
        # A flat series with the maximum beside a deeper minimum: LTTB keeps the larger triangle
        # (the minimum) and drops the maximum from its bucket.
        gyro["samples"] = [0.0] * rows
        gyro["samples"][1000] = 10.0
        gyro["samples"][1001] = -11.0
        raw_max = max(gyro["samples"])

        html, info = review.build_view(data, budget_mb=0.4, method="minmaxlttb", multiplier=1)
        self.assertFalse(info["raw_embedded"])
        page = embedded_page(html)
        channel = next(channel for channel in page["channels"] if channel["key"] == "gyro_z")
        downsampled_max = max(value for level in channel["levels"] for value in level["v"] if value is not None)
        # The test can fail: the reduced data alone would report the wrong maximum.
        self.assertNotEqual(downsampled_max, raw_max)
        self.assertEqual(channel["summary"]["max"], raw_max)
        self.assertEqual(channel["summary"]["max_time_s"], data["times"][1000])
        self.assertEqual(channel["summary"]["min"], -11.0)
        # And the summary agrees with the export path, which reads the same raw samples.
        exported = review.build_report(data, None, None, "m/s")["channels"]
        self.assertEqual(next(row for row in exported if row["key"] == "gyro_z")["max"], raw_max)


class PixelMismatchAcceptanceTest(unittest.TestCase):
    """ADR 0001 open item: choose the bin multiplier from measured line-pixel mismatch.

    One covered span per pixel column (tools/viewer_spike.py raster_spans) on a 200 px raster,
    10^5 rows, 2000 columns. The ADR's order: MinMaxLTTB at 1 x bins, then 2 x bins, then M4.
    """

    def test_page_method_is_the_first_that_meets_the_limit(self):
        candidates = (("minmaxlttb", 1), ("minmaxlttb", 2), ("m4", 1))
        measured = {}
        for name in ("altitude_m", "gyro_z", "mass_kg"):
            t, v = noisy_channel(name, ACCEPTANCE_ROWS)
            low, high = min(v), max(v)
            reference = spike.raster_spans(t, v, ACCEPTANCE_COLUMNS, low, high)
            for method, multiplier in candidates:
                kept = ds.reduce(t, v, ACCEPTANCE_COLUMNS, method, multiplier).indices
                reduced = spike.raster_spans([t[i] for i in kept], [v[i] for i in kept], ACCEPTANCE_COLUMNS, low, high)
                measured[(name, method, multiplier)] = spike.raster_mismatch(reference, reduced)
        worst = {
            candidate: max(error for (_, *key), error in measured.items() if tuple(key) == candidate)
            for candidate in candidates
        }
        chosen = next(candidate for candidate in candidates if worst[candidate] <= MISMATCH_LIMIT)
        report = ", ".join(
            f"{method} x{multiplier}: {worst[(method, multiplier)]:.1%}" for method, multiplier in candidates
        )
        self.assertEqual((review.PAGE_METHOD, review.PAGE_MULTIPLIER), chosen, report)
        self.assertGreater(worst[("minmaxlttb", 1)], MISMATCH_LIMIT, report)
        self.assertEqual(worst[("m4", 1)], 0.0, report)


def node_playwright():
    node = shutil.which("node")
    if not node:
        return None
    env = dict(os.environ)
    npm = shutil.which("npm")
    if npm:
        root = subprocess.run([npm, "root", "-g"], capture_output=True, text=True, timeout=30).stdout.strip()
        env["NODE_PATH"] = os.pathsep.join(filter(None, [env.get("NODE_PATH"), root]))
    probe = subprocess.run(
        [node, "-e", "require('playwright').chromium.launch().then(b => b.close())"],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        check=False,
    )
    return (node, env) if probe.returncode == 0 else None


DRAW_CHECK = r"""
const { chromium } = require("playwright");
const page = process.argv[1];
(async () => {
  const browser = await chromium.launch();
  try {
    const context = await browser.newContext(
      { viewport: { width: 1280, height: 900 }, deviceScaleFactor: 2, colorScheme: "dark" });
    const tab = await context.newPage();
    const pageErrors = [];
    tab.on("pageerror", error => pageErrors.push(String(error)));
    await tab.addInitScript(() => {
      window.__violations = [];
      document.addEventListener("securitypolicyviolation", event => window.__violations.push(event.violatedDirective));
    });
    await tab.goto("file://" + page, { timeout: 120000 });
    await tab.waitForFunction(() => performance.getEntriesByName("offline-first-frame").length > 0,
      null, { timeout: 120000 });
    const traced = () => [...document.querySelectorAll("#chart-list article:not([hidden]) canvas")].map(chart => {
      const { data } = chart.getContext("2d").getImageData(0, 0, chart.width, chart.height);
      let count = 0;
      for (let i = 0; i < data.length; i += 4) if (data[i + 3] > 0 && data[i + 1] > 180 && data[i] < 200) count++;
      return count;
    });
    const first = await tab.evaluate(traced);
    const firstPlot = await tab.evaluate(() => performance.getEntriesByName("offline-first-plot")[0].startTime);
    const meta = await tab.evaluate(() => document.querySelector(".plot-meta").textContent);
    await tab.evaluate(() => document.getElementById("zoom-event").click());
    const zoomedMeta = await tab.evaluate(() => document.querySelector(".plot-meta").textContent);
    const zoomed = await tab.evaluate(traced);
    const violations = await tab.evaluate(() => window.__violations);
    console.log(JSON.stringify({ first, zoomed, firstPlot, meta, zoomedMeta, violations, pageErrors }));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
"""


class LargePageTest(unittest.TestCase):
    def test_synthetic_data_matches_the_importer_shape(self):
        bundle = review.load_bundle(ROOT / "examples" / "offline")
        data = synthetic_data(50)
        self.assertEqual(set(data), set(bundle))
        self.assertEqual(
            [set(channel) for channel in data["channels"]], [set(channel) for channel in bundle["channels"]]
        )

    def test_million_row_page_fits_budget_and_draws(self):
        rows = 1_000_000
        data = synthetic_data(rows)
        started = time.perf_counter()
        html, info = review.build_view(data)
        elapsed = time.perf_counter() - started
        size = len(html.encode("utf-8"))
        self.assertLessEqual(size, 16 * review.MEGABYTE)
        self.assertEqual(size, info["page_bytes"])
        self.assertFalse(info["raw_embedded"])
        self.assertEqual([level["bins"] for level in info["levels"]][:2], [2000, 8000])
        page = embedded_page(html)
        self.assertIsNone(page["timeline"])
        self.assertEqual(page["records"], rows)
        self.assertEqual(len(page["gap_spans"]), 1)
        position = {stamp: index for index, stamp in enumerate(data["times"])}
        breaks = [index for index, gap in enumerate(data["gaps"]) if gap]
        for raw, channel in zip(data["channels"], page["channels"], strict=True):
            valid = [value for value in raw["samples"] if value is not None]
            self.assertEqual(channel["summary"]["valid"], len(valid))
            self.assertEqual(channel["summary"]["max"], max(valid))
            for level in channel["levels"]:
                # Every kept point is a recorded sample at its recorded time, and no line crosses a gap.
                indices = [position[stamp] for stamp in level["t"]]
                self.assertEqual(level["v"], [raw["samples"][index] for index in indices])
                reduction = ds.Reduction(indices, level["gaps"])
                self.assertEqual(drawn_across_gap(data["times"], raw["samples"], reduction, breaks), [], raw["key"])
        print(f"\n10^6 rows: page {size / 1e6:.2f} MB, build {elapsed:.1f} s, levels {info['levels']}", file=sys.stderr)

        runtime = node_playwright()
        if runtime is None:
            self.skipTest("Node with the playwright package and its Chromium is not available")
        node, env = runtime
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "review.html"
            target.write_bytes(html.encode("utf-8"))
            result = subprocess.run(
                [node, "-e", DRAW_CHECK, str(target)], capture_output=True, text=True, timeout=300, env=env, check=False
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        outcome = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(outcome["pageErrors"], [])
        self.assertEqual(outcome["violations"], [])
        self.assertGreater(min(outcome["first"]), 50, "a chart has no drawn trace")
        self.assertGreater(min(outcome["zoomed"]), 50, "a chart has no drawn trace after zooming")
        self.assertIn("Drawn from M4 2000 columns", outcome["meta"])
        self.assertIn("Drawn from M4 8000 columns", outcome["zoomedMeta"])
        print(f"10^6 rows: first plot {outcome['firstPlot']:.0f} ms", file=sys.stderr)


if __name__ == "__main__":
    unittest.main()
