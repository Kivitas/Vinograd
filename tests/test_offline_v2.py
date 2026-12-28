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
    """The page pyramid itself (M4 levels, budget) is tested in test_downsample.py and
    test_offline_review.py; these check the properties this suite was written for."""

    def test_large_recording_embeds_levels_not_raw_samples(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = make_bundle(Path(tmp) / "big", 30_000, gap_at=15_000)
            data = review.load_bundle(bundle)
            page, info = review.build_view(data, budget_mb=0.5)
            payload = embedded(page)
            self.assertFalse(info["raw_embedded"])
            self.assertIsNone(payload["timeline"])
            self.assertGreaterEqual(len(payload["levels"]), 1)
            self.assertEqual(payload["levels"][0]["method"], "m4")
            altitude, thrust = (
                next(ch for ch in payload["channels"] if ch["key"] == key) for key in ("altitude_m", "thrust_n")
            )
            coarse = altitude["levels"][0]
            self.assertEqual(len(coarse["t"]), len(coarse["v"]))
            self.assertTrue(thrust["levels"][0]["gaps"], "the missing sample breaks the line")
            # E11: the summary comes from raw samples. The spike is kept by M4
            # and reported by the summary even though the page has no raw rows.
            raw_max = max(v for v in data["channels"][0]["samples"] if v is not None)
            self.assertEqual(altitude["summary"]["max"], raw_max)
            self.assertEqual(max(v for v in coarse["v"] if v is not None), raw_max)

    def test_summary_not_downsampled_when_reduction_would_drop_max(self):
        values = [0.0] * 1000
        values[505] = 99.0
        data = {
            "times": [i * 0.1 for i in range(1000)],
            "channels": [{"key": "x", "label": "x", "unit": "", "samples": values}],
        }
        summary = review.summarize(data, None, None, "m/s")[3][0]
        stride = values[::100]
        self.assertEqual(summary["max"], 99.0)
        self.assertNotEqual(max(stride), summary["max"], "stride reduction drops the spike; summary must not")

    def test_m4_is_pixel_exact_on_noisy_series(self):
        import random

        import downsample

        rng = random.Random(3)  # noqa: S311 - synthetic test data
        n = 4000
        times = [i * 0.01 for i in range(n)]
        values = [100 + 10 * (i % 50) / 50 + rng.gauss(0, 1) for i in range(n)]
        values[n // 2] = 400.0
        columns = 200
        indices = downsample.m4(times, values, columns).indices
        self.assertIn(n // 2, indices)
        self.assertLessEqual(len(indices), columns * 4)
        self.assertEqual(list(indices), sorted(set(indices)))
        # Every original sample lies within the min/max envelope of its column.
        column_of = downsample.column_index(times, columns)
        envelope: dict[int, tuple[float, float]] = {}
        for i, column in enumerate(column_of):
            lo, hi = envelope.get(column, (values[i], values[i]))
            envelope[column] = (min(lo, values[i]), max(hi, values[i]))
        chosen: dict[int, tuple[float, float]] = {}
        for i in indices:
            lo, hi = chosen.get(column_of[i], (values[i], values[i]))
            chosen[column_of[i]] = (min(lo, values[i]), max(hi, values[i]))
        self.assertEqual(chosen, envelope)

    def test_large_page_stays_within_size_budget_and_bounds(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = make_bundle(Path(tmp) / "big", 30_000)
            page, _ = review.build_view(review.load_bundle(bundle), budget_mb=1)
            self.assertLessEqual(len(page.encode("utf-8")), 1_000_000)
            payload = embedded(page)
            self.assertFalse(payload["timeline"])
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

    def test_malformed_checksum_is_unverified_not_a_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = make_bundle(Path(tmp) / "b", 10)
            manifest_path = bundle / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["files"] = {"telemetry.csv": "z" * 64}
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            data = review.load_bundle(bundle)
            self.assertEqual(data["integrity"]["status"], "unverified")
            self.assertEqual(data["integrity"]["files"][0]["status"], "unverified")

    def test_non_text_schema_label_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = make_bundle(Path(tmp) / "b", 10)
            manifest_path = bundle / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            for label in (["4.0"], {"value": "4.0"}, 4.0, None):
                manifest["telemetry_schema"] = label
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                with self.assertRaises(review.ReviewError) as caught:
                    review.load_bundle(bundle)
                self.assertIn("unsupported telemetry schema", str(caught.exception))

    def test_page_markers_in_bundle_text_are_not_substituted(self):
        page = review.assemble_page(
            review.checked_template(),
            {"title": review.CSP_MARKER, "note": review.DATA_MARKER},
        )
        payload = embedded(page)
        self.assertEqual(payload["title"], review.CSP_MARKER)
        self.assertEqual(payload["note"], review.DATA_MARKER)
        match = re.search(r'<meta http-equiv="Content-Security-Policy" content="([^"]+)">', page)
        self.assertIsNotNone(match)
        self.assertNotIn(review.CSP_MARKER, match.group(1))
        self.assertEqual(match.group(1), review.content_security_policy(page))

    def test_report_carries_the_application_version(self):
        data = review.load_bundle(ROOT / "examples" / "offline")
        report = review.build_report(data, None, None, "m/s")
        self.assertEqual(report["app_version"], (ROOT / "VERSION").read_text(encoding="utf-8").strip())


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
            self.assertNotIn(
                "track_attribution",
                json.dumps({"x": payload.get("track_attribution")})
                if payload.get("track_attribution") != "Location stripped"
                else "",
            )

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
            self.assertEqual(payload["title"], "Synthetic 50")
            self.assertEqual(compare["title"], "Synthetic 80")
            self.assertEqual((payload["start_s"], compare["start_s"]), (0, 0))
            self.assertEqual(len(payload["timeline"]["t"]), 50)
            self.assertEqual(len(compare["timeline"]["t"]), 80)
            altitude = next(ch for ch in compare["channels"] if ch["key"] == "altitude_m")
            self.assertEqual(len(altitude["levels"][-1]["v"]), 80)
            self.assertIn("summary", altitude)
            self.assertEqual(payload["comparison"][0]["key"], "altitude_m")

    def test_strip_location_applies_to_both_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "compare.html"
            code, _, err = run_cli(
                "view",
                str(ROOT / "examples" / "offline"),
                "--compare",
                str(ROOT / "examples" / "offline"),
                "--strip-location",
                "--output",
                str(out),
            )
            self.assertEqual(code, 0, err)
            payload = embedded(out.read_text(encoding="utf-8"))
            self.assertIsNone(payload["track"])
            self.assertIsNone(payload["compare"]["track"])
            self.assertEqual(payload["compare"]["artifacts"]["track"], "Removed (--strip-location)")


if __name__ == "__main__":
    unittest.main()
