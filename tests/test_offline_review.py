"""Release checks for the file-only telemetry reviewer."""

import base64
import contextlib
import csv
from contextlib import redirect_stderr, redirect_stdout
import hashlib
from html.parser import HTMLParser
import inspect
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import vinograd_offline as review  # noqa: E402
import report as report_module  # noqa: E402

MALICIOUS_TITLE = "</script><script>alert(1)</script>"
MALICIOUS_LABEL = "<!--<script>alert(2)//"
MALICIOUS_NOTE = "<img src=x onerror=alert(3)> & --> ]]>"
DEMO_BUDGET_BYTES = 2_000_000
SCRIPT_BLOCK = re.compile(r"<script\b([^>]*)>(.*?)</script\s*>", re.IGNORECASE | re.DOTALL)
STYLE_BLOCK = re.compile(r"<style\b[^>]*>(.*?)</style\s*>", re.IGNORECASE | re.DOTALL)


def sha256_source(text):
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode() + "'"


class StartTags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


def start_tags(html):
    parser = StartTags()
    parser.feed(html)
    parser.close()
    return parser.tags


def csp_directives(html):
    head = start_tags(html)[2]
    policy = head[1]["content"]
    return head, {
        directive.split()[0]: directive.split()[1:]
        for directive in (part.strip() for part in policy.split(";"))
        if directive
    }


def node_playwright():
    """Return (node, env) when Node can load Playwright and launch its Chromium, else None."""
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


BROWSER_CHECK = r"""
const { chromium } = require("playwright");
const [page, probeUrl] = process.argv.slice(1);
(async () => {
  const browser = await chromium.launch();
  try {
    const tab = await browser.newPage({ colorScheme: "dark" });
    const pageErrors = [];
    tab.on("pageerror", error => pageErrors.push(String(error)));
    await tab.addInitScript(() => {
      window.__violations = [];
      window.__alerts = 0;
      window.alert = () => { window.__alerts++; };
      document.addEventListener("securitypolicyviolation",
        event => window.__violations.push(event.violatedDirective + " " + event.blockedURI));
    });
    await tab.goto("file://" + page);
    await tab.waitForFunction(() => performance.getEntriesByName("offline-first-frame").length > 0,
      null, { timeout: 30000 });
    const loaded = await tab.evaluate(() => {
      const chart = document.querySelector("#chart-list canvas");
      const { data } = chart.getContext("2d").getImageData(0, 0, chart.width, chart.height);
      let traced = 0;
      for (let i = 0; i < data.length; i += 4) {
        // The trace colour is mint (#a7e8be); the chart background is transparent.
        if (data[i + 3] > 0 && data[i + 1] > 180 && data[i] < 200) traced++;
      }
      return {
        violations: [...window.__violations],
        alerts: window.__alerts,
        scripts: document.scripts.length,
        title: document.getElementById("review-title").textContent,
        firstPlot: performance.getEntriesByName("offline-first-plot").length,
        traced,
      };
    });
    const fetchResult = await tab.evaluate(async url => {
      try { await fetch(url); return "allowed"; } catch (error) { return "blocked: " + error.name; }
    }, probeUrl);
    await tab.waitForFunction(() => window.__violations.length > 0, null, { timeout: 5000 }).catch(() => {});
    const after = await tab.evaluate(() => [...window.__violations]);
    console.log(JSON.stringify({ ...loaded, fetchResult, violationsAfterFetch: after, pageErrors }));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
"""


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
        self.write_json(
            "events.json",
            [
                {"timestamp_us": 4_000_000, "label": "Later"},
                {"timestamp_us": 2_000_000, "label": "First"},
                {"timestamp_us": 2_000_000, "label": "Second"},
            ],
        )
        self.write_json(
            "status.json",
            [
                {"timestamp_us": 1_000_000, "source": "Mock A", "status": "Available"},
                {"timestamp_us": 4_500_000, "source": "Mock A", "status": "Unavailable"},
                {"timestamp_us": 4_500_000, "source": "Mock A", "status": "Unavailable"},
                {"timestamp_us": "bad", "source": "Mock A", "status": "Invalid"},
            ],
        )
        self.write_json(
            "track.geojson",
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"timestamps_us": [1_000_000, 2_000_000, 4_000_000, 5_000_000]},
                        "geometry": {
                            "type": "LineString",
                            "coordinates": [[179, 2, 0], [179.5, 2, 1], [-179.5, 2, 1], [-179, 2, 0]],
                        },
                    }
                ],
            },
        )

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

    def test_streamed_digest_matches_canonical_json(self):
        recording = review.load_bundle(self.recording)
        values = {"z": [], "a": {}, "text": ["\u00e9", '"', None, True, -0.0, 1e300], "nested": [[[1, 2, 3]], []]}
        for batch in (1, 2, 3, review.DIGEST_BATCH):
            for data in (recording, values):
                with self.subTest(batch=batch, keys=sorted(data)), patch.object(review, "DIGEST_BATCH", batch):
                    payload, digest = review.content_digest(data)
                    self.assertEqual("".join(review.canonical_chunks(data)), payload)
                    self.assertEqual(review.content_sha256(data), digest)
        with self.assertRaises(ValueError):
            review.content_sha256({"samples": [float("nan")]})

    def test_summary_extremes_report_the_first_occurrence(self):
        data = {
            "times": [0.0, 1.0, 2.0, 3.0, 4.0],
            "channels": [
                {"key": "mach", "label": "Mach", "unit": "1", "samples": [None, 2.0, 1.0, 1.0, 2.0]},
                {"key": "roll_deg", "label": "Roll", "unit": "deg", "samples": [None] * 5},
            ],
        }
        _, _, count, (mach, roll) = review.summarize(data, 2.0, None, "m/s")
        self.assertEqual(count, 3)
        self.assertEqual((mach["min"], mach["min_time_s"]), (1.0, 2.0))
        self.assertEqual((mach["max"], mach["max_time_s"]), (2.0, 4.0))
        self.assertEqual((mach["valid"], mach["missing"]), (3, 0))
        self.assertEqual((roll["valid"], roll["missing"], roll["min"], roll["mean"]), (0, 3, None, None))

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
        args = (
            "export",
            str(self.recording),
            "--output",
            str(out),
            "--start",
            "0",
            "--end",
            "3",
            "--speed-unit",
            "km/h",
        )
        self.assertEqual(self.cli(*args)[0], 0)
        first = {file.name: file.read_bytes() for file in out.iterdir()}
        self.assertEqual(set(first), {"report.json", "report.csv", "report.md", "report.pdf"})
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

    def export(self, name, *extra, epoch=None, source=None):
        out = self.root / name
        environment = {} if epoch is None else {"SOURCE_DATE_EPOCH": str(epoch)}
        with patch.dict(os.environ, environment):
            if epoch is None:
                os.environ.pop("SOURCE_DATE_EPOCH", None)
            code, _, stderr = self.cli("export", str(source or self.recording), "--output", str(out), *extra)
        self.assertEqual((code, stderr), (0, ""))
        return out

    def hashes(self, directory):
        return {file.name: hashlib.sha256(file.read_bytes()).hexdigest() for file in directory.iterdir()}

    def generations(self, name="report"):
        return sorted(path.name for path in self.root.glob(f".{name}-export-*"))

    def test_report_json_is_sorted_and_matches_the_published_schema(self):
        out = self.export("report")
        text = (out / "report.json").read_text(encoding="utf-8")
        report = json.loads(text)
        self.assertEqual(text, json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        published = json.loads((ROOT / "schemas" / "report.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(published, report_module.REPORT_SCHEMA)
        report_module.validate_schema(report, published)
        self.assertEqual(report["records"], 4)
        self.assertEqual([event["label"] for event in report["events"]], ["First", "Second", "Later"])

        for broken in (
            report | {"records": True},
            report | {"records": -1},
            report | {"extra": 1},
            report | {"content_sha256": report["content_sha256"] + "\n"},
            report | {"events": [{}]},
            report | {"airspeed": 0},
            {key: value for key, value in report.items() if key != "title"},
        ):
            with self.assertRaises(ValueError):
                report_module.validate_schema(broken, published)
        with self.assertRaisesRegex(ValueError, "unsupported schema keywords"):
            report_module.validate_schema("", {"maxLength": 1})

    def test_renderers_use_only_the_report_object(self):
        out = self.export("report")
        report = json.loads((out / "report.json").read_text(encoding="utf-8"))
        expected = {name: (out / name).read_bytes() for name in ("report.csv", "report.md", "report.pdf")}
        for renderer in (review.render_csv, review.render_markdown, review.render_pdf):
            self.assertEqual(next(iter(inspect.signature(renderer).parameters)), "report")
        self.assertEqual(list(inspect.signature(review.render_csv).parameters), ["report"])
        self.assertEqual(list(inspect.signature(review.render_markdown).parameters), ["report"])
        self.assertEqual(list(inspect.signature(review.render_pdf).parameters), ["report", "target"])

        shutil.rmtree(self.recording)
        forbidden = AssertionError("a renderer read the recording")
        with (
            patch.object(review, "load_bundle", side_effect=forbidden),
            patch.object(review, "read_json", side_effect=forbidden),
            patch.object(Path, "open", side_effect=forbidden),
            patch("builtins.open", side_effect=forbidden),
        ):
            table = review.render_csv(report)
            markdown = review.render_markdown(report)
        self.assertEqual(table.encode("utf-8"), expected["report.csv"])
        self.assertEqual(markdown.encode("utf-8"), expected["report.md"])
        target = self.root / "again.pdf"
        review.render_pdf(report, target)  # writes its target; the recording no longer exists
        self.assertEqual(target.read_bytes(), expected["report.pdf"])

    def test_exports_are_byte_identical_across_directories(self):
        for epoch in (None, 1_700_000_000):
            with self.subTest(epoch=epoch):
                first = self.export(f"one-{epoch}", epoch=epoch)
                copy = self.root / f"copy-{epoch}" / "recording"
                shutil.copytree(self.recording, copy)
                second = self.export(f"nested-{epoch}/two", epoch=epoch, source=copy)
                self.assertEqual(len(self.hashes(first)), 4)
                self.assertEqual(self.hashes(first), self.hashes(second))

    def test_exports_are_identical_across_processes_and_time_zones(self):
        results = []
        for seed, zone in (("1", "UTC"), ("2", "Pacific/Kiritimati")):
            environment = {**os.environ, "PYTHONHASHSEED": seed, "TZ": zone}
            environment.pop("SOURCE_DATE_EPOCH", None)
            out = self.root / f"process-{seed}"
            subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "tools" / "vinograd_offline.py"),
                    "export",
                    str(ROOT / "examples" / "offline"),
                    "--output",
                    str(out),
                ],
                env=environment,
                capture_output=True,
                timeout=30,
                check=True,
            )
            results.append(self.hashes(out))
        self.assertEqual(results[0], results[1])

    def test_unreadable_artifact_warning_does_not_depend_on_bundle_location(self):
        (self.recording / "status.json").unlink()
        copy = self.root / "elsewhere" / "recording"
        shutil.copytree(self.recording, copy)
        first = self.export("one")
        self.assertEqual(self.hashes(first), self.hashes(self.export("two", source=copy)))
        self.assertNotIn(str(self.root), (first / "report.json").read_text(encoding="utf-8"))

    def test_source_date_epoch_changes_only_the_date_fields(self):
        early = self.export("early", epoch=0)
        late = self.export("late", epoch=1_700_000_000)
        self.assertEqual((early / "report.csv").read_bytes(), (late / "report.csv").read_bytes())

        first, second = (json.loads((out / "report.json").read_text(encoding="utf-8")) for out in (early, late))
        self.assertEqual(first["generated"], {"utc": "1970-01-01T00:00:00Z", "basis": "source_date_epoch"})
        self.assertEqual(second.pop("generated")["utc"], "2023-11-14T22:13:20Z")
        first.pop("generated")
        self.assertEqual(first, second)

        def changed(name):
            old, new = (out.joinpath(name).read_bytes().split(b"\n") for out in (early, late))
            self.assertEqual(len(old), len(new))
            return [line for before, line in zip(old, new, strict=True) if before != line]

        self.assertEqual(changed("report.md"), ["- Generated (UTC) — 2023-11-14T22:13:20Z".encode()])
        visible, info, trailer = changed("report.pdf")
        self.assertEqual(visible, rb"(Generated \(UTC\) - 2023-11-14T22:13:20Z) Tj T*")
        self.assertEqual(info, b"<< /CreationDate (D:20231114221320Z) /ModDate (D:20231114221320Z) >>")
        self.assertRegex(trailer, rb"/Info \d+ 0 R /ID \[<([0-9a-f]{32})> <\1>\]")

    def test_date_without_source_date_epoch_is_a_labelled_content_placeholder(self):
        report = json.loads((self.export("one") / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["generated"]["basis"], "content_hash")
        self.assertTrue("2000" <= report["generated"]["utc"][:4] <= "2020")
        self.assertIn("not the export time", (self.root / "one" / "report.md").read_text(encoding="utf-8"))
        self.manifest["title"] = "Another recording"
        self.write_manifest()
        other = json.loads((self.export("two") / "report.json").read_text(encoding="utf-8"))
        self.assertNotEqual(report["generated"]["utc"], other["generated"]["utc"])

    def test_invalid_source_date_epoch_is_refused(self):
        for value in ("-1", "1.5", "soon", " 1", "253402300800"):
            with self.subTest(value=value), patch.dict(os.environ, {"SOURCE_DATE_EPOCH": value}):
                code, _, stderr = self.cli("export", str(self.recording), "--output", str(self.root / "out"))
                self.assertEqual(code, 1)
                self.assertIn("SOURCE_DATE_EPOCH", stderr)
                self.assertFalse((self.root / "out").exists())
                self.assertEqual(self.generations("out"), [])

    def test_retention_keeps_the_newest_generations(self):
        published = []
        for _ in range(5):
            out = self.export("report")
            published.append(os.readlink(out))
        self.assertEqual(self.generations(), sorted(published[-3:]))
        self.assertEqual(os.readlink(out), published[-1])
        self.export("report", "--keep", "1")
        self.assertEqual(self.generations(), [os.readlink(out)])
        self.assertEqual(len(self.hashes(out)), 4)

    def test_failed_export_keeps_the_previous_one_and_prunes_nothing(self):
        for _ in range(3):
            out = self.export("report")
        before = (self.generations(), os.readlink(out), self.hashes(out))
        with patch.object(review, "write_pdf_lines", side_effect=OSError("test PDF failure")):
            code, _, stderr = self.cli("export", str(self.recording), "--output", str(out), "--keep", "1")
        self.assertEqual(code, 1)
        self.assertIn("test PDF failure", stderr)
        self.assertEqual((self.generations(), os.readlink(out), self.hashes(out)), before)

    def test_retention_deletes_only_vinograd_generations_and_follows_no_links(self):
        outside = self.root / "outside"
        outside.mkdir()
        for name in ("report.csv", "report.md", "report.pdf"):
            (outside / name).write_text("keep me", encoding="utf-8")
        lookalikes = {
            ".report-export-notes": ["report.csv", "report.md", "report.pdf"],  # not a generated name
            ".report-export-aaaaaaaa": ["report.csv", "report.md", "report.pdf", "mine.txt"],
            ".report-export-bbbbbbbb": [],  # incomplete, perhaps another export still writing
            ".report-export-x-export-cccccccc": ["report.csv", "report.md", "report.pdf"],
        }
        for directory, names in lookalikes.items():
            (self.root / directory).mkdir()
            for name in names:
                (self.root / directory / name).write_text("keep me", encoding="utf-8")
        (self.root / ".report-export-dddddddd").symlink_to(outside, target_is_directory=True)
        linked = self.root / ".report-export-eeeeeeee"
        linked.mkdir()
        for name in ("report.csv", "report.md", "report.pdf"):
            (linked / name).symlink_to(outside / name)
        legacy = self.root / ".report-export-ffffffff"
        shutil.copytree(outside, legacy)

        for _ in range(2):
            out = self.export("report", "--keep", "1")

        self.assertFalse(legacy.exists(), "a generation from before retention is removed")
        self.assertEqual(
            self.generations(),
            sorted([*lookalikes, ".report-export-dddddddd", linked.name, os.readlink(out)]),
        )
        self.assertEqual(sorted(path.name for path in outside.iterdir()), ["report.csv", "report.md", "report.pdf"])
        for directory, names in lookalikes.items():
            self.assertEqual(sorted(path.name for path in (self.root / directory).iterdir()), sorted(names))

    def test_retention_error_is_a_warning_after_a_successful_export(self):
        self.export("report")
        with patch.object(Path, "rmdir", side_effect=OSError("busy")):
            code, stdout, _ = self.cli(
                "export", str(self.recording), "--output", str(self.root / "report"), "--keep", "1"
            )
        self.assertEqual(code, 0)
        self.assertTrue(any("was not removed" in warning for warning in json.loads(stdout)["warnings"]))

    def test_keep_below_one_is_rejected(self):
        with self.assertRaises(SystemExit), redirect_stderr(StringIO()):
            review.main(["export", str(self.recording), "--output", str(self.root / "out"), "--keep", "0"])
        self.assertFalse((self.root / "out").exists())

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

    def write_malicious_bundle(self):
        self.manifest["title"] = MALICIOUS_TITLE
        self.manifest["provenance"] = MALICIOUS_LABEL
        self.write_manifest()
        self.write_json("events.json", [{"timestamp_us": 2_000_000, "label": MALICIOUS_LABEL}])
        self.write_json(
            "status.json",
            [
                {"timestamp_us": 1_000_000, "source": MALICIOUS_TITLE, "status": "Available", "note": MALICIOUS_NOTE},
            ],
        )

    def test_csp_meta_is_first_in_head_and_hashes_match_inline_code(self):
        html = review.render_view(review.load_bundle(self.recording))
        tags = start_tags(html)
        self.assertEqual([tag for tag, _ in tags[:2]], ["html", "head"])
        head, policy = csp_directives(html)
        self.assertEqual(head[0], "meta")
        self.assertEqual(head[1]["http-equiv"], "Content-Security-Policy")

        scripts = [body for attrs, body in SCRIPT_BLOCK.findall(html) if "application/json" not in attrs]
        styles = STYLE_BLOCK.findall(html)
        self.assertEqual((len(scripts), len(styles)), (1, 1))
        self.assertEqual(policy["script-src"], [sha256_source(scripts[0])])
        self.assertEqual(policy["style-src"], [sha256_source(styles[0])])
        self.assertEqual(policy["default-src"], ["'none'"])
        self.assertEqual(policy["connect-src"], ["'none'"])
        self.assertEqual(policy["base-uri"], ["'none'"])
        self.assertEqual(policy["form-action"], ["'none'"])
        self.assertEqual(policy["img-src"], ["data:"])
        self.assertEqual(policy["font-src"], ["data:"])
        self.assertNotIn("unsafe-inline", head[1]["content"])
        self.assertNotIn("'self'", head[1]["content"])

        # The policy is computed from the written page, so a written file must agree too.
        destination = self.root / "review.html"
        self.assertEqual(self.cli("view", str(self.recording), "--output", str(destination))[0], 0)
        self.assertEqual(destination.read_bytes(), html.encode("utf-8"))

    def test_output_has_no_inline_event_handler_or_style_attributes(self):
        html = review.render_view(review.load_bundle(self.recording))
        self.assertIsNone(re.search(r"\son[a-z]+=", html))
        self.assertIsNone(re.search(r"\sstyle=", html))
        for tag, attrs in start_tags(html):
            self.assertFalse([name for name in attrs if name.startswith("on") or name == "style"], tag)

    def test_template_with_inline_handler_is_rejected(self):
        template = review.TEMPLATE.read_text(encoding="utf-8")
        for injected in ('<button type="button" onclick="go()">', '<p style="color: red">'):
            broken = self.root / "viewer.html"
            broken.write_text(template.replace("<main>", "<main>" + injected, 1), encoding="utf-8")
            with patch.object(review, "TEMPLATE", broken), self.assertRaises(review.ReviewError):
                review.render_view(review.load_bundle(self.recording))

    def test_malicious_bundle_strings_stay_inert(self):
        self.write_malicious_bundle()
        data = review.load_bundle(self.recording)
        html = review.render_view(data)
        self.assertEqual(html.lower().count("<script"), 2)
        self.assertEqual(html.lower().count("</script"), 2)
        self.assertNotIn(MALICIOUS_TITLE, html)
        self.assertNotIn("<!--", html)
        self.assertNotIn("<img", html)
        blocks = SCRIPT_BLOCK.findall(html)
        embedded = json.loads(next(body for attrs, body in blocks if "application/json" in attrs))
        self.assertEqual(embedded["title"], MALICIOUS_TITLE)
        self.assertEqual(embedded["events"][0]["label"], MALICIOUS_LABEL)
        self.assertEqual(embedded["status"][0]["note"], MALICIOUS_NOTE)
        # The executable script is the template's own, so its hash does not depend on the data.
        self.assertEqual(
            csp_directives(html)[1]["script-src"],
            csp_directives(review.render_view(review.load_bundle(self.telemetry)))[1]["script-src"],
        )

    def test_demo_page_fits_size_budget(self):
        html = review.render_view(review.load_bundle(ROOT / "examples" / "offline"))
        self.assertLessEqual(len(html.encode("utf-8")), DEMO_BUDGET_BYTES)

    def embedded(self, html):
        return json.loads(next(body for attrs, body in SCRIPT_BLOCK.findall(html) if "application/json" in attrs))

    def test_small_page_embeds_raw_samples_and_raw_summaries(self):
        data = review.load_bundle(self.recording)
        html, info = review.build_view(data)
        self.assertEqual((info["raw_embedded"], info["levels"]), (True, [{"method": "raw", "bins": None}]))
        page = self.embedded(html)
        self.assertEqual(page["page_version"], 2)
        self.assertEqual(page["timeline"], {"t": [0, 1, 3, 4], "sequences": [1, 2, 4, 5], "gaps": [2]})
        self.assertEqual(page["gap_spans"], [[1, 3]])
        self.assertEqual((page["records"], page["start_s"], page["end_s"]), (4, 0, 4))
        exported = review.build_report(data, None, None, "m/s")["channels"]
        for channel, row in zip(page["channels"], exported, strict=True):
            self.assertEqual(channel["summary"], {key: row[key] for key in review.SUMMARY_KEYS})
        thrust = next(channel for channel in page["channels"] if channel["key"] == "thrust_n")
        self.assertEqual(thrust["levels"], [{"v": [0.0, None, 12.0, 0.0]}])
        self.assertEqual((thrust["summary"]["max"], thrust["summary"]["max_time_s"]), (12.0, 3))

    def write_long_recording(self, rows):
        lines = ["timestamp_us,seq,altitude_m,thrust_n,mass_kg"]
        for index in range(rows):
            seq = index + (10 if index >= rows // 2 else 0)
            thrust = "" if rows // 4 <= index < rows // 4 + 50 else f"{1000 + (index * 7919) % 997:.1f}"
            lines.append(f"{1_000_000 + index * 10_000},{seq},{(index * 104729) % 5003 / 10:.1f},{thrust},2")
        self.telemetry.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_budget_decides_whether_raw_samples_are_embedded(self):
        rows = 20_000
        self.write_long_recording(rows)
        default = self.root / "default.html"
        code, stdout, stderr = self.cli("view", str(self.recording), "--output", str(default))
        self.assertEqual((code, stderr), (0, ""))
        info = json.loads(stdout)["page"]
        self.assertTrue(info["raw_embedded"])
        self.assertEqual(info["levels"], [{"method": "m4", "bins": 2000}, {"method": "raw", "bins": None}])
        self.assertEqual(info["page_bytes"], default.stat().st_size)

        reduced = self.root / "reduced.html"
        code, stdout, _ = self.cli("view", str(self.recording), "--output", str(reduced), "--budget-mb", "0.6")
        self.assertEqual(code, 0)
        info = json.loads(stdout)["page"]
        self.assertFalse(info["raw_embedded"])
        self.assertLessEqual(reduced.stat().st_size, 600_000)
        page = self.embedded(reduced.read_text(encoding="utf-8"))
        self.assertIsNone(page["timeline"])
        self.assertEqual(page["records"], rows)
        self.assertEqual(len(page["gap_spans"]), 1)
        data = review.load_bundle(self.recording)
        thrust = next(channel for channel in page["channels"] if channel["key"] == "thrust_n")
        raw = next(channel["samples"] for channel in data["channels"] if channel["key"] == "thrust_n")
        valid = [value for value in raw if value is not None]
        self.assertEqual((thrust["summary"]["valid"], thrust["summary"]["missing"]), (rows - 50, 50))
        self.assertEqual(thrust["summary"]["max"], max(valid))
        level = thrust["levels"][0]
        # Two breaks: the missing run and the sequence gap. No kept point is a missing value.
        self.assertEqual(len(level["gaps"]), 2)
        self.assertNotIn(None, level["v"])
        self.assertEqual(page["notes"], [])

    def test_page_over_budget_is_written_with_a_note(self):
        self.write_long_recording(20_000)
        html, info = review.build_view(review.load_bundle(self.recording), budget_mb=0.05)
        self.assertFalse(info["raw_embedded"])
        self.assertGreater(info["page_bytes"], info["budget_bytes"])
        self.assertIn("over the 0.05 MB budget", self.embedded(html)["notes"][0])

    def test_invalid_budget_is_rejected(self):
        for value in ("0", "-1", "nan", "inf"):
            with self.subTest(value=value), self.assertRaises(SystemExit), redirect_stderr(StringIO()):
                review.main(["view", str(self.recording), "--output", str(self.root / "x.html"), "--budget-mb", value])
        with self.assertRaises(review.ReviewError):
            review.build_view(review.load_bundle(self.recording), budget_mb=0)

    def test_browser_enforces_csp_and_draws_charts(self):
        runtime = node_playwright()
        if runtime is None:
            self.skipTest("Node with the playwright package and its Chromium is not available")
        node, env = runtime
        self.write_malicious_bundle()
        page = self.root / "review.html"
        self.assertEqual(self.cli("view", str(self.recording), "--output", str(page))[0], 0)

        requests = []

        class Probe(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path)
                self.send_response(200)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Probe)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        probe = f"http://127.0.0.1:{server.server_address[1]}/probe"

        result = subprocess.run(
            [node, "-e", BROWSER_CHECK, str(page.resolve()), probe],
            capture_output=True,
            text=True,
            timeout=120,
            env=env,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        outcome = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(outcome["pageErrors"], [])
        self.assertEqual(outcome["violations"], [], "the page itself must load without CSP violations")
        self.assertEqual(outcome["firstPlot"], 1)
        self.assertGreater(outcome["traced"], 50, "the first chart has no drawn trace")
        self.assertEqual(outcome["title"], MALICIOUS_TITLE)
        self.assertEqual((outcome["alerts"], outcome["scripts"]), (0, 2))
        self.assertTrue(outcome["fetchResult"].startswith("blocked"), outcome["fetchResult"])
        self.assertEqual(requests, [], "connect-src 'none' must stop the request before it leaves the page")
        self.assertTrue(
            any(entry.startswith("connect-src") for entry in outcome["violationsAfterFetch"]),
            outcome["violationsAfterFetch"],
        )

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

    def test_offline_package_runs_the_demo(self):
        make = shutil.which("make") or "make"
        with tempfile.TemporaryDirectory() as tmp:
            package = Path(tmp) / "package"
            stage = subprocess.run(
                [make, "offline-package", f"DEST={package}"],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            self.assertEqual(stage.returncode, 0, stage.stderr)
            self.assertTrue((package / "VERSION").is_file())
            demo = subprocess.run(
                [make, "-C", str(package), "offline-demo"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(demo.returncode, 0, demo.stderr + demo.stdout)
            out = package / "build" / "offline-demo"
            self.assertTrue((out / "review.html").is_file())
            self.assertTrue((out / "report" / "report.json").is_file())
            report = json.loads((out / "report" / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["app_version"], (ROOT / "VERSION").read_text(encoding="utf-8").strip())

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
        result = subprocess.run(
            [sys.executable, "-c", script, str(ROOT / "examples" / "offline"), str(output)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((output / "review.html").is_file())
        self.assertTrue((output / "report" / "report.pdf").is_file())


if __name__ == "__main__":
    unittest.main()
