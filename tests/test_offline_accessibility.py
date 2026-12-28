"""Accessibility checks for the standalone review page (WCAG 2.2 AA)."""

import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))
import vinograd_offline as review  # noqa: E402
from test_offline_review import node_playwright  # noqa: E402

VENDOR = ROOT / "tools" / "offline_review" / "vendor"
WALKTHROUGH = ROOT / "tests" / "offline_a11y.js"
ROWS = 100_000


def write_recording(directory, rows):
    """A synthetic bundle with every artifact, one gap and `rows` samples 10 ms apart."""
    lines = ["timestamp_us,seq,altitude_m,vertical_speed_mps,thrust_n"]
    for index in range(rows):
        sequence = index + (500 if index >= rows // 2 else 0)
        lines.append(f"{1_000_000 + index * 10_000},{sequence},{index % 5003 / 10},{index % 41 - 20},{index % 997}")
    (directory / "telemetry.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    end = 1_000_000 + (rows - 1) * 10_000
    artifacts = {
        "manifest.json": {
            "version": 1,
            "telemetry_schema": "4.0",
            "title": "Synthetic long recording",
            "telemetry": "telemetry.csv",
            "events": "events.json",
            "status": "status.json",
            "track": "track.geojson",
        },
        "events.json": [
            {"timestamp_us": 1_000_000 + step * (end - 1_000_000) // 20, "label": f"Event {step}"} for step in range(20)
        ],
        "status.json": [{"timestamp_us": 1_000_000, "source": "Mock A", "status": "Available"}],
        "track.geojson": {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"timestamps_us": [1_000_000, end // 2, end]},
                    "geometry": {
                        "type": "LineString",
                        "coordinates": [[10, 50, 0], [10.01, 50.005, 5], [10.02, 50.001, 0]],
                    },
                }
            ],
        },
    }
    for name, content in artifacts.items():
        (directory / name).write_text(json.dumps(content), encoding="utf-8")


class AccessibilityTest(unittest.TestCase):
    def test_vendored_axe_matches_its_recorded_checksum(self):
        recorded = re.search(r"SHA-256 \| `([0-9a-f]{64})`", (VENDOR / "README.md").read_text(encoding="utf-8"))
        self.assertIsNotNone(recorded)
        self.assertEqual(hashlib.sha256((VENDOR / "axe.min.js").read_bytes()).hexdigest(), recorded.group(1))
        self.assertIn("Mozilla Public License", (VENDOR / "LICENSE").read_text(encoding="utf-8"))

    def test_axe_and_keyboard_walkthrough_in_browser(self):
        runtime = node_playwright()
        if runtime is None:
            self.skipTest("Node with the playwright package and its Chromium is not available")
        node, env = runtime
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            recording = root / "long"
            recording.mkdir()
            write_recording(recording, ROWS)
            pages = []
            for name, source in (("demo.html", ROOT / "examples" / "offline"), ("long.html", recording)):
                page = root / name
                page.write_bytes(review.render_view(review.load_bundle(source)).encode("utf-8"))
                pages.append(str(page.resolve()))
            compared = root / "compare.html"
            review.write_view(
                review.load_bundle(ROOT / "examples" / "offline"),
                compared,
                compare=review.load_bundle(ROOT / "tests" / "fixtures" / "bundles" / "telemetry-only"),
            )
            pages.append(str(compared.resolve()))
            result = subprocess.run(
                [node, str(WALKTHROUGH), str(VENDOR / "axe.min.js"), *pages],
                capture_output=True,
                text=True,
                timeout=600,
                env=env,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        outcomes = [json.loads(line) for line in result.stdout.strip().splitlines()]
        self.assertEqual([outcome["page"] for outcome in outcomes], ["demo.html", "long.html", "compare.html"])
        for outcome in outcomes:
            with self.subTest(page=outcome["page"]):
                self.assertEqual(outcome["scans"], 12)
                self.assertEqual(outcome["axe"], [], "serious or critical axe violations")
                self.assertEqual(outcome["problems"], [])


if __name__ == "__main__":
    unittest.main()
