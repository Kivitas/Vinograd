"""Release checks for the file-only telemetry reviewer."""

import contextlib
import csv
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import vinograd_offline as review  # noqa: E402


class OfflineReviewTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.recording = self.root / "recording"
        self.recording.mkdir()
        self.telemetry = self.recording / "telemetry.csv"
        self.telemetry.write_text(
            "timestamp_us,seq,vertical_speed_mps,thrust_n,mass_kg\n"
            "1000000,1,-2,0,3\n"
            "2000000,2,0,,3\n"
            "4000000,4,3,12,2\n"
            "5000000,5,1,0,2\n",
            encoding="utf-8",
        )
        self.manifest = {
            "version": 1,
            "telemetry_schema": "4.0",
            "telemetry": "telemetry.csv",
            "events": "events.json",
            "status": "status.json",
            "track": "track.geojson",
            "title": "Synthetic example",
        }
        self.write_manifest()
        self.write_json("events.json", [
            {"timestamp_us": 4_000_000, "label": "Later"},
            {"timestamp_us": 2_000_000, "label": "First"},
            {"timestamp_us": 2_000_000, "label": "Second"},
        ])
        self.write_json("status.json", [
            {"timestamp_us": 1_000_000, "source": "Mock A", "status": "Available"},
            {"timestamp_us": 4_500_000, "source": "Mock A", "status": "Unavailable"},
            {"timestamp_us": 4_500_000, "source": "Mock A", "status": "Unavailable"},
            {"timestamp_us": "bad", "source": "Mock A", "status": "Invalid"},
        ])
        self.write_json("track.geojson", {
            "type": "FeatureCollection",
            "features": [{
                "type": "Feature",
                "properties": {"timestamps_us": [1_000_000, 2_000_000, 4_000_000, 5_000_000]},
                "geometry": {
                    "type": "LineString",
                    "coordinates": [[179, 2, 0], [179.5, 2, 1], [-179.5, 2, 1], [-179, 2, 0]],
                },
            }],
        })

    def write_json(self, filename, data):
        (self.recording / filename).write_text(json.dumps(data), encoding="utf-8")

    def write_manifest(self):
        self.write_json("manifest.json", self.manifest)

    def cli(self, *args):
        standard_out = StringIO()
        standard_error = StringIO()
        with redirect_stdout(standard_out), redirect_stderr(standard_error):
            code = review.main(args)
        return code, standard_out.getvalue(), standard_error.getvalue()

    def test_shared_timeline_and_legacy_fallback(self):
        data = review.load_bundle(self.recording)
        self.assertEqual(data["times"], [0, 1, 3, 4])
        self.assertEqual(data["timestamps_us"][-1], "5000000")
        self.assertEqual(data["gaps"], [False, False, True, False])
        self.assertEqual([event["label"] for event in data["events"]], ["First", "Second", "Later"])
        self.assertEqual(data["status"][1]["time"], 3.5)
        self.assertEqual(len(data["status"]), 3)
        self.assertTrue(any("duplicate entries retained" in warning for warning in data["warnings"]))
        self.assertTrue(any("entry 4" in warning for warning in data["warnings"]))
        self.assertEqual([len(segment) for segment in data["track"][0]["segments"]], [2, 2])
        self.assertEqual(data["track"][0]["segments"][1][0]["lon"], -179.5)

        legacy = review.load_bundle(self.telemetry)
        self.assertIsNone(legacy["status"])
        self.assertIsNone(legacy["track"])
        self.assertEqual(legacy["events"], [])
        self.assertEqual(data["channels"], legacy["channels"])

    def test_invalid_input_is_reported_with_source_line(self):
        self.telemetry.write_text("timestamp_us,thrust_n\n30,nan\n30,0\n", encoding="utf-8")
        code, stdout, stderr = self.cli("export", str(self.telemetry), "--output", str(self.root / "out"))
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("telemetry.csv:3", stderr)
        self.assertFalse((self.root / "out").exists())

    def test_unreadable_optional_file_allows_export(self):
        (self.recording / "status.json").write_text("incomplete", encoding="utf-8")
        self.telemetry.write_text(
            "timestamp_us,thrust_n\n1000000,0\n2000000,NaN\n",
            encoding="utf-8",
        )
        out = self.root / "report"
        code, _, error = self.cli("export", str(self.recording), "--output", str(out))
        self.assertEqual((code, error), (0, ""))
        markdown = (out / "report.md").read_text(encoding="utf-8")
        self.assertIn("Optional status artifact unreadable", markdown)
        self.assertIn("Simulated thrust | N | 1 | 1 | 0 |", markdown)
        self.assertIn("Modeled total mass | kg | 0 | 2 | Unavailable", markdown)

    def test_export_selection_is_reproducible_and_failed_retry_keeps_previous(self):
        out = self.root / "report"
        args = ("export", str(self.recording), "--output", str(out), "--start", "0",
                "--end", "3", "--speed-unit", "km/h")
        self.assertEqual(self.cli(*args)[0], 0)
        first = {file.name: file.read_bytes() for file in out.iterdir()}
        self.assertEqual(set(first), {"report.csv", "report.md", "report.pdf"})
        with (out / "report.csv").open(encoding="utf-8") as source:
            speed = next(row for row in csv.DictReader(source) if row["metric"].startswith("Vertical speed"))
        self.assertEqual(speed["unit"], "km/h")
        self.assertEqual((speed["min"], speed["max"], speed["max_time_s"]), ("-7.2", "10.8", "3"))
        self.assertEqual(speed["window_end_s"], "3")
        self.assertTrue(first["report.pdf"].endswith(b"%%EOF\n"))
        self.assertEqual(self.cli(*args)[0], 0)
        self.assertEqual(first, {file.name: file.read_bytes() for file in out.iterdir()})

        with patch.object(review, "write_pdf_lines", side_effect=OSError("test PDF failure")):
            code, stdout, stderr = self.cli(*args)
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("export report: test PDF failure", stderr)
        self.assertEqual(first, {file.name: file.read_bytes() for file in out.iterdir()})

    def test_view_embeds_recording_without_mutating_sources(self):
        self.manifest["title"] = "Simulated chart <day one>"
        self.write_manifest()
        before = {file.name: file.read_bytes() for file in self.recording.iterdir()}
        destination = self.root / "review.html"
        code, _, stderr = self.cli("view", str(self.recording), "--output", str(destination))
        self.assertEqual((code, stderr), (0, ""))
        html = destination.read_text(encoding="utf-8")
        self.assertIn('id="review-data"', html)
        self.assertNotIn("__VINOGRAD_DATA__", html)
        self.assertNotIn("<day one>", html)
        self.assertEqual(before, {file.name: file.read_bytes() for file in self.recording.iterdir()})

    def test_archive_import_deduplicates_and_bad_retry_leaves_recording_committed(self):
        database = self.root / "archive.sqlite"
        args = ("import", str(self.recording), "--database", str(database))
        first = self.cli(*args)
        self.assertEqual(first[0], 0)
        self.assertEqual(first, self.cli(*args))

        self.telemetry.write_text("timestamp_us,thrust_n\n1000000,0\n1000000,0\n", encoding="utf-8")
        self.assertEqual(self.cli(*args)[0], 1)
        with contextlib.closing(sqlite3.connect(database)) as connection:
            stored = connection.execute("SELECT digest, payload FROM offline_runs").fetchall()
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0][0], json.loads(first[1])["digest"])
        self.assertEqual(json.loads(stored[0][1])["timestamps_us"][-1], "5000000")

    def test_bundled_recording(self):
        data = review.load_bundle(ROOT / "examples" / "offline")
        self.assertTrue(data["events"])
        self.assertTrue(data["status"])
        self.assertTrue(data["track"])
        self.assertTrue(any(data["gaps"]))

    def test_demo_does_not_open_devices_launch_subprocesses_or_use_sockets(self):
        output = self.root / "isolated"
        script = """
import os
import sys

def isolate(event, args):
    if event.startswith(("socket.", "subprocess.")):
        raise AssertionError(f"Offline reviewer attempted {event}")
    if event == "open" and isinstance(args[0], (str, bytes)):
        path = os.path.realpath(os.fsdecode(args[0]))
        if path.startswith(("/dev/", "/sys/", "/proc/")):
            raise AssertionError(f"Offline reviewer attempted to open {path}")

sys.addaudithook(isolate)
sys.path.insert(0, "tools")
from vinograd_offline import main

source, output = sys.argv[1:]
for command, name in (("view", "review.html"), ("export", "report")):
    if main([command, source, "--output", f"{output}/{name}"]):
        raise SystemExit(1)
"""
        result = subprocess.run(  # noqa: S603 (argv list, no shell)
            [sys.executable, "-c", script, str(ROOT / "examples" / "offline"), str(output)],
            cwd=ROOT, capture_output=True, text=True, timeout=10, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((output / "review.html").is_file())
        self.assertTrue((output / "report" / "report.pdf").is_file())


if __name__ == "__main__":
    unittest.main()
