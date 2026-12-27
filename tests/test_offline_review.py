"""Release checks for the file-only telemetry reviewer."""

import base64
import contextlib
import csv
from contextlib import redirect_stderr, redirect_stdout
import hashlib
from html.parser import HTMLParser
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
        for directive in (part.strip() for part in policy.split(";")) if directive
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
        capture_output=True, text=True, timeout=60, env=env, check=False,
    )
    return (node, env) if probe.returncode == 0 else None


BROWSER_CHECK = r"""
const { chromium } = require("playwright");
const [page, probeUrl] = process.argv.slice(1);
(async () => {
  const browser = await chromium.launch();
  try {
    const tab = await browser.newPage();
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

    def write_malicious_bundle(self):
        self.manifest["title"] = MALICIOUS_TITLE
        self.manifest["provenance"] = MALICIOUS_LABEL
        self.write_manifest()
        self.write_json("events.json", [{"timestamp_us": 2_000_000, "label": MALICIOUS_LABEL}])
        self.write_json("status.json", [
            {"timestamp_us": 1_000_000, "source": MALICIOUS_TITLE, "status": "Available", "note": MALICIOUS_NOTE},
        ])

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
        self.assertEqual(csp_directives(html)[1]["script-src"],
                         csp_directives(review.render_view(review.load_bundle(self.telemetry)))[1]["script-src"])

    def test_demo_page_fits_size_budget(self):
        html = review.render_view(review.load_bundle(ROOT / "examples" / "offline"))
        self.assertLessEqual(len(html.encode("utf-8")), DEMO_BUDGET_BYTES)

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
            capture_output=True, text=True, timeout=120, env=env, check=False,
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
        self.assertTrue(any(entry.startswith("connect-src") for entry in outcome["violationsAfterFetch"]),
                        outcome["violationsAfterFetch"])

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
