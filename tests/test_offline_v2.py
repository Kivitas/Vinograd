"""Export-time pyramid, summaries, integrity, privacy and compare for the offline reviewer."""
import contextlib
import csv
import hashlib
from io import StringIO
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import vinograd_offline as review  # noqa: E402

SCRIPT_BLOCK = re.compile(r"<script\b([^>]*)>(.*?)</script\s*>", re.IGNORECASE | re.DOTALL)


def embedded(page):
    blocks = SCRIPT_BLOCK.findall(page)
    body = next(text for attrs, text in blocks if "application/json" in attrs)
    return json.loads(body)


def make_bundle(directory: Path, rows: int, *, seed: int = 7, gap_at: int | None = None) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "telemetry.csv").open("w", newline="", encoding="utf-8") as target:
        writer = csv.writer(target)
        writer.writerow(["timestamp_us", "seq", "altitude_m", "thrust_n"])
        for index in range(rows):
            altitude = 100.0 + (index % 97) * 0.05 + ((index % 13) * 0.01)
            if index == rows * 2 // 3:
                altitude += 5000.0  # a spike a stride reduction would drop
            thrust = "" if gap_at is not None and index == gap_at else f"{1000 + (index % 11):.2f}"
            writer.writerow([1_700_000_000_000_000 + index * 10_000, index, f"{altitude:.4f}", thrust])
    manifest = {
        "version": 1,
        "telemetry_schema": "4.0",
        "telemetry": "telemetry.csv",
        "title": f"Synthetic {rows}",
    }
    (directory / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return directory


def write_checksums(directory: Path) -> dict:
    manifest_path = directory / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = {}
    for name in ("telemetry.csv", "events.json", "status.json", "track.geojson"):
        path = directory / name
        if path.exists():
            files[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest["files"] = files
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return files


def run_cli(*args: str) -> tuple[int, str, str]:
    out, err = StringIO(), StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = review.main(list(args))
    return code, out.getvalue(), err.getvalue()


class PyramidTest(unittest.TestCase):
    def test_large_recording_embeds_levels_not_raw_samples(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = make_bundle(Path(tmp) / "big", 30_000, gap_at=15_000)
            data = review.load_bundle(bundle)
            payload = review.view_payload(data)
            self.assertFalse(payload["raw_embedded"])
            self.assertEqual(payload["times"], [])
            self.assertEqual(payload["channels"][0]["samples"], [])
            self.assertGreaterEqual(len(payload["levels"]), 1)
            coarse = payload["levels"][0]
            self.assertEqual(coarse["columns"], 1000)
            altitude = coarse["channels"]["altitude_m"]
            self.assertIn(None, coarse["channels"]["thrust_n"]["v"], "gap stored explicitly")
            self.assertEqual(len(altitude["t"]), len(altitude["v"]))
            # E11: the summary comes from raw samples. The spike is kept by M4
            # and reported by the summary even though the page has no raw rows.
            raw_max = max(v for v in data["channels"][0]["samples"] if v is not None)
            self.assertEqual(payload["summary"]["altitude_m"]["max"], raw_max)
            self.assertEqual(max(v for v in altitude["v"] if v is not None), raw_max)

    def test_summary_not_downsampled_when_reduction_would_drop_max(self):
        values = [0.0] * 1000
        values[505] = 99.0
        times = [i * 0.1 for i in range(1000)]
        summary = review.channel_summary(times, {"samples": values})
        stride = values[::100]
        self.assertEqual(summary["max"], 99.0)
        self.assertNotEqual(max(stride), summary["max"], "stride reduction drops the spike; summary must not")

    def test_m4_is_pixel_exact_on_noisy_series(self):
        import random
        rng = random.Random(3)  # noqa: S311 - synthetic test data
        n = 4000
        times = [i * 0.01 for i in range(n)]
        values = [100 + 10 * (i % 50) / 50 + rng.gauss(0, 1) for i in range(n)]
        values[n // 2] = 400.0
        columns = 200
        indices = review.m4_indices(times, values, columns)
        self.assertIn(n // 2, indices)
        self.assertLessEqual(len(indices), columns * 4)
        self.assertEqual([i for i in indices], sorted(set(indices)))
        # Every original sample lies within the min/max envelope of its column.
        envelope = {}
        for i, t in enumerate(times):
            column = round((t - times[0]) * (columns - 1) / (times[-1] - times[0]))
            lo, hi = envelope.get(column, (values[i], values[i]))
            envelope[column] = (min(lo, values[i]), max(hi, values[i]))
        chosen_columns = {}
        for i in indices:
            column = round((times[i] - times[0]) * (columns - 1) / (times[-1] - times[0]))
            lo, hi = chosen_columns.get(column, (values[i], values[i]))
            chosen_columns[column] = (min(lo, values[i]), max(hi, values[i]))
        for column, (lo, hi) in envelope.items():
            self.assertEqual(chosen_columns[column], (lo, hi), f"column {column}")

    def test_large_page_stays_within_size_budget_and_bounds(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = make_bundle(Path(tmp) / "big", 30_000)
            page = review.render_view(review.load_bundle(bundle))
            self.assertLessEqual(len(page.encode("utf-8")), 16_000_000)
            payload = embedded(page)
            self.assertFalse(payload["raw_embedded"])
            self.assertTrue(payload["levels"])


class IntegrityTest(unittest.TestCase):
    def test_checksum_verified_mismatch_and_unverified(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = make_bundle(Path(tmp) / "b", 10)
            data = review.load_bundle(bundle)
            self.assertEqual(data["integrity"]["status"], "unverified")
            write_checksums(bundle)
            data = review.load_bundle(bundle)
            self.assertEqual(data["integrity"]["status"], "verified", data["integrity"])
            # Tamper with the telemetry after checksums were written.
            with (bundle / "telemetry.csv").open("a", encoding="utf-8") as handle:
                handle.write("1700000000099000,99,1.0,1000.0\n")
            data = review.load_bundle(bundle)
            self.assertEqual(data["integrity"]["status"], "mismatch")
            page = review.render_view(data)
            payload = embedded(page)
            self.assertEqual(payload["integrity"]["status"], "mismatch")

    def test_bare_csv_is_unverified(self):
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "t.csv"
            csv_path.write_text("timestamp_us,altitude_m\n1000000,5\n", encoding="utf-8")
            data = review.load_bundle(csv_path)
            self.assertEqual(data["integrity"]["status"], "unverified")


class PrivacyTest(unittest.TestCase):
    def test_strip_location_removes_track_from_page_and_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "bundle"
            shutil.copytree(ROOT / "examples" / "offline", bundle)
            out = Path(tmp) / "share.html"
            code, _, err = run_cli("view", str(bundle), "--strip-location", "--output", str(out))
            self.assertEqual(code, 0, err)
            payload = embedded(out.read_text(encoding="utf-8"))
            self.assertIsNone(payload["track"])
            self.assertEqual(payload["artifacts"]["track"], "Removed (--strip-location)")
            self.assertNotIn("coordinates", json.dumps(payload["track"]))
            self.assertNotIn("track_attribution", json.dumps({"x": payload.get("track_attribution")})
                             if payload.get("track_attribution") != "Location stripped" else "")

            report_dir = Path(tmp) / "report"
            code, _, err = run_cli("export", str(bundle), "--strip-location", "--output", str(report_dir))
            self.assertEqual(code, 0, err)
            report = json.loads((report_dir / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["artifacts"]["track"], "Removed (--strip-location)")


class CompareTest(unittest.TestCase):
    def test_compare_emits_both_runs_aligned_at_t0(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = make_bundle(Path(tmp) / "base", 50)
            other = make_bundle(Path(tmp) / "other", 80)
            out = Path(tmp) / "compare.html"
            code, _, err = run_cli("view", str(base), "--compare", str(other), "--output", str(out))
            self.assertEqual(code, 0, err)
            payload = embedded(out.read_text(encoding="utf-8"))
            compare = payload["compare"]
            self.assertEqual(compare["alignment"], "t0")
            self.assertEqual(len(compare["runs"]), 2)
            first, second = compare["runs"]
            self.assertEqual(first["title"], "Synthetic 50")
            self.assertEqual(second["title"], "Synthetic 80")
            self.assertEqual(len(first["channels"]["altitude_m"]["t"]), 50)
            self.assertEqual(len(second["channels"]["altitude_m"]["v"]), 80)
            self.assertIn("summary", first)


if __name__ == "__main__":
    unittest.main()
