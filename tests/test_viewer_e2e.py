"""Browser checks for the built offline review page, driven over the Chrome DevTools Protocol.

Needs a Chromium binary: set VINOGRAD_CHROME, or have Playwright installed so
`require("playwright").chromium.executablePath()` resolves. Tests skip cleanly
when neither is available.
"""
from contextlib import redirect_stdout
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import vinograd_offline as review  # noqa: E402

HELPER = ROOT / "tools" / "offline_review" / "cdp_smoke.mjs"
AXE = ROOT / "tools" / "offline_review" / "node_modules" / "axe-core" / "axe.min.js"
NODE = shutil.which("node") or "node"


def find_chrome() -> str | None:
    explicit = os.environ.get("VINOGRAD_CHROME")
    if explicit and Path(explicit).exists():
        return explicit
    node = shutil.which("node")
    if not node:
        return None
    env = dict(os.environ)
    npm = shutil.which("npm")
    if npm:
        root = subprocess.run([npm, "root", "-g"], capture_output=True, text=True, timeout=30).stdout.strip()
        env["NODE_PATH"] = os.pathsep.join(filter(None, [env.get("NODE_PATH"), root]))
    probe = subprocess.run(
        [node, "-e", "console.log(require('playwright').chromium.executablePath())"],
        capture_output=True, text=True, timeout=30, env=env, check=False,
    )
    candidate = probe.stdout.strip()
    return candidate if probe.returncode == 0 and Path(candidate).exists() else None


CHROME = find_chrome()


def write_bundle(directory: Path, rows: int) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    lines = ["timestamp_us,seq,altitude_m,thrust_n"]
    for index in range(rows):
        altitude = 100.0 + (index % 97) * 0.05
        if index == rows * 2 // 3:
            altitude += 5000.0
        thrust = "" if index == rows // 2 else f"{1000 + (index % 11):.2f}"
        lines.append(f"{1_700_000_000_000_000 + index * 10_000},{index},{altitude:.4f},{thrust}")
    (directory / "telemetry.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (directory / "manifest.json").write_text(json.dumps({
        "version": 1, "telemetry_schema": "4.0", "telemetry": "telemetry.csv", "title": f"Rows {rows}",
    }), encoding="utf-8")
    return directory


def run_view(*args: str) -> None:
    with redirect_stdout(StringIO()):
        code = review.main(list(args))
    assert code == 0, code


@unittest.skipUnless(CHROME, "no Chromium binary for browser checks (set VINOGRAD_CHROME)")
class ViewerE2ETest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.root = Path(cls.directory.name)
        demo = ROOT / "examples" / "offline"

        cls.demo = cls.root / "demo.html"
        run_view("view", str(demo), "--output", str(cls.demo))

        other = write_bundle(cls.root / "other", 60)
        cls.compare = cls.root / "compare.html"
        run_view("view", str(demo), "--compare", str(other), "--output", str(cls.compare))

        cls.stripped = cls.root / "stripped.html"
        run_view("view", str(demo), "--strip-location", "--output", str(cls.stripped))

        verified = cls.root / "verified"
        shutil.copytree(demo, verified)
        manifest_path = verified / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        files = {}
        for name in ("telemetry.csv", "events.json", "status.json", "track.geojson"):
            path = verified / name
            if path.exists():
                files[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        manifest["files"] = files
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        cls.verified = cls.root / "verified.html"
        run_view("view", str(verified), "--output", str(cls.verified))

        with (verified / "telemetry.csv").open("a", encoding="utf-8") as handle:
            handle.write("\n")
        cls.mismatch = cls.root / "mismatch.html"
        run_view("view", str(verified), "--output", str(cls.mismatch))

        big = write_bundle(cls.root / "big", 25_000)
        cls.reduced = cls.root / "reduced.html"
        run_view("view", str(big), "--output", str(cls.reduced))

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def run_page(self, page: Path | str, expression: str, extra_env: dict[str, str] | None = None) -> dict:
        env = dict(os.environ)
        env.update(extra_env or {})
        result = subprocess.run(
            [NODE, str(HELPER), CHROME, str(page), expression],
            capture_output=True, text=True, timeout=120, check=False, env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        return json.loads(lines[-1])

    def test_demo_initial_render_and_accessibility(self):
        page = self.run_page(self.demo, """(() => {
          const charts = document.querySelectorAll("#chart-list canvas");
          const chart = charts[0];
          const { data } = chart.getContext("2d").getImageData(0, 0, chart.width, chart.height);
          let traced = 0;
          for (let i = 0; i < data.length; i += 4) if (data[i + 3] > 0 && data[i + 1] > 180 && data[i] < 200) traced++;
          const tables = [...document.querySelectorAll("#chart-list table")];
          return JSON.stringify({
            title: document.getElementById("review-title").textContent,
            banner: document.getElementById("integrity-banner").textContent,
            traced,
            charts: charts.length,
            summaries: document.querySelectorAll(".chart-summary").length,
            described: [...charts].every(canvas => document.getElementById(canvas.getAttribute("aria-describedby"))?.textContent.length > 20),
            captions: tables.every(table => table.querySelector("caption")?.textContent.length > 0),
            scopes: tables.every(table => table.querySelectorAll("thead th[scope=col]").length === 2),
            tabbable: [...charts].every(canvas => canvas.tabIndex === 0),
            quality: document.querySelectorAll("#quality-list li").length,
            qualitySummary: document.getElementById("quality-summary").textContent,
            firstPlot: performance.getEntriesByName("offline-first-plot").length,
            firstFrame: performance.getEntriesByName("offline-first-frame").length,
            scripts: document.scripts.length,
            violations: window.__violations,
            alerts: window.__alerts,
          });
        })()""")
        self.assertEqual(page["title"], "Fictional telemetry review")
        self.assertIn("Unverified bundle", page["banner"])
        self.assertGreater(page["traced"], 0)
        self.assertEqual(page["charts"], 10)
        self.assertEqual(page["summaries"], page["charts"])
        self.assertTrue(page["described"])
        self.assertTrue(page["captions"])
        self.assertTrue(page["scopes"])
        self.assertTrue(page["tabbable"])
        self.assertGreaterEqual(page["quality"], 5)
        self.assertIn("Integrity status: unverified", page["qualitySummary"])
        self.assertEqual(page["firstPlot"], 1)
        self.assertEqual(page["firstFrame"], 1)
        self.assertEqual(page["scripts"], 2)
        self.assertEqual(page["violations"], [])
        self.assertEqual(page["alerts"], 0)

    @unittest.skipUnless(AXE.exists(), "axe-core not installed (npm ci --prefix tools/offline_review)")
    def test_axe_has_no_wcag_violations(self):
        expression = """(async () => {
          if (typeof axe === "undefined") return JSON.stringify({ error: "axe not loaded" });
          const result = await axe.run(document, {
            runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"] },
          });
          return JSON.stringify({
            violations: result.violations.map(v => ({
              id: v.id, impact: v.impact, nodes: v.nodes.length, help: v.help,
              targets: v.nodes.slice(0, 3).map(n => n.target.join(" ")),
            })),
            passes: result.passes.length,
            tested: document.querySelectorAll("*").length,
          });
        })()"""
        for page in (self.demo, self.reduced):
            report = self.run_page(page, expression, {"VINOGRAD_AXE": str(AXE)})
            self.assertNotIn("error", report, report)
            self.assertGreater(report["passes"], 5, report)
            self.assertEqual(report["violations"], [], f"{page}: {report['violations']}")

    def test_keyboard_search_layouts_and_links(self):
        page = self.run_page(self.demo, """(async () => {
          const out = {};
          const press = (key, shiftKey = false) => document.dispatchEvent(new KeyboardEvent("keydown", { key, shiftKey, bubbles: true }));
          const submitSearch = value => {
            document.getElementById("search-input").value = value;
            document.getElementById("search-form").dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
          };
          out.before = document.getElementById("selected-time").textContent;
          press("ArrowRight");
          out.afterRight = document.getElementById("selected-time").textContent;
          press("ArrowLeft");
          out.afterLeft = document.getElementById("selected-time").textContent;
          submitSearch("t=2");
          out.afterTimeSearch = document.getElementById("selected-time").textContent;
          submitSearch("no-such-event");
          out.searchError = document.getElementById("search-error").textContent;
          const layout = JSON.stringify({ version: 1, channels: ["altitude_m"], start: 1, end: 3, speedUnit: "km/h", map: { track: true, events: false } });
          const transfer = new DataTransfer();
          transfer.items.add(new File([layout], "layout.json", { type: "application/json" }));
          document.dispatchEvent(new DragEvent("drop", { dataTransfer: transfer, bubbles: true, cancelable: true }));
          await new Promise(resolve => setTimeout(resolve, 400));
          out.checked = [...document.querySelectorAll("#channel-picker input")].filter(input => input.checked).length;
          out.speedUnit = document.getElementById("speed-unit").value;
          out.start = document.getElementById("start").value;
          out.end = document.getElementById("end").value;
          out.layoutStatus = document.getElementById("layout-status").textContent;
          out.stored = localStorage.getItem("vinograd.layout.v1:Fictional telemetry review") !== null;
          out.hash = location.hash;
          const sortValue = document.querySelector("#chart-list th:nth-child(2) button");
          sortValue.click();
          out.ariaSort = sortValue.closest("th").getAttribute("aria-sort");
          document.getElementById("copy-link").click();
          await new Promise(resolve => setTimeout(resolve, 200));
          out.linkShown = !document.getElementById("link-output").hidden && document.getElementById("link-output").value.includes("#t=");
          out.violations = window.__violations;
          return JSON.stringify(out);
        })()""")
        self.assertEqual(page["before"], "0 s")
        self.assertEqual(page["afterRight"], "0.25 s")
        self.assertEqual(page["afterLeft"], "0 s")
        self.assertEqual(page["afterTimeSearch"], "2 s")
        self.assertIn("No recorded event or status matches", page["searchError"])
        self.assertEqual(page["checked"], 1)
        self.assertEqual(page["speedUnit"], "km/h")
        self.assertEqual(page["start"], "1")
        self.assertEqual(page["end"], "3")
        self.assertIn("Layout applied from file layout.json", page["layoutStatus"])
        self.assertTrue(page["stored"])
        self.assertIn("t=2", page["hash"])
        self.assertIn("ch=altitude_m", page["hash"])
        self.assertIn("start=1", page["hash"])
        self.assertIn(page["ariaSort"], ("ascending", "descending"))
        self.assertTrue(page["linkShown"])
        self.assertEqual(page["violations"], [])

    def test_deep_link_restores_cursor_window_and_channels(self):
        data = self.run_page(f"file://{self.demo}#t=2&ch=altitude_m&start=1&end=3", """(() => JSON.stringify({
          time: document.getElementById("selected-time").textContent,
          checked: [...document.querySelectorAll("#channel-picker input")].filter(input => input.checked).length,
          checkedKey: [...document.querySelectorAll("#channel-picker label")].filter(label => label.querySelector("input").checked).map(label => label.textContent.trim()),
          start: document.getElementById("start").value,
          end: document.getElementById("end").value,
          hash: location.hash,
          violations: window.__violations,
        }))()""")
        self.assertEqual(data["time"], "2 s")
        self.assertEqual(data["checked"], 1)
        self.assertIn("Recorded altitude (reference unspecified)", data["checkedKey"][0])
        self.assertEqual(data["start"], "1")
        self.assertEqual(data["end"], "3")
        self.assertIn("t=2", data["hash"])
        self.assertEqual(data["violations"], [])

    def test_checksum_banners(self):
        verified = self.run_page(self.verified, """(() => JSON.stringify({
          className: document.getElementById("integrity-banner").className,
          text: document.getElementById("integrity-banner").textContent,
          checks: document.querySelectorAll("#quality-list li").length,
        }))()""")
        self.assertEqual(verified["className"], "banner ok")
        self.assertIn("Integrity verified", verified["text"])
        mismatch = self.run_page(self.mismatch, """(() => JSON.stringify({
          className: document.getElementById("integrity-banner").className,
          text: document.getElementById("integrity-banner").textContent,
        }))()""")
        self.assertEqual(mismatch["className"], "banner warn")
        self.assertIn("Integrity mismatch", mismatch["text"])

    def test_reduced_page_uses_levels_and_raw_summaries(self):
        page = self.run_page(self.reduced, """(() => {
          const chart = document.querySelector("#chart-list canvas");
          const { data } = chart.getContext("2d").getImageData(0, 0, chart.width, chart.height);
          let traced = 0;
          for (let i = 0; i < data.length; i += 4) if (data[i + 3] > 0 && data[i + 1] > 180 && data[i] < 200) traced++;
          const rows = [...document.querySelectorAll("#chart-list tbody")].map(body => body.rows.length);
          return JSON.stringify({
            traced,
            summary: document.querySelector(".chart-summary").textContent,
            quality: document.getElementById("quality-summary").textContent,
            maxRows: Math.max(...rows),
            charts: document.querySelectorAll("#chart-list canvas").length,
            violations: window.__violations,
          });
        })()""")
        self.assertGreater(page["traced"], 0)
        self.assertGreaterEqual(page["charts"], 2)
        self.assertIn("summary from recorded samples", page["summary"])
        self.assertIn("5,10", page["summary"])
        self.assertIn("reduced traces", page["quality"])
        self.assertLessEqual(page["maxRows"], 251)
        self.assertEqual(page["violations"], [])

    def test_compare_panel_renders_two_runs(self):
        page = self.run_page(self.compare, """(() => {
          const panel = document.getElementById("compare-panel");
          const canvases = [...document.querySelectorAll("#compare-list canvas")];
          const drawn = canvases.map(canvas => {
            const { data } = canvas.getContext("2d").getImageData(0, 0, canvas.width, canvas.height);
            let pixels = 0;
            for (let i = 0; i < data.length; i += 4) if (data[i + 3] > 0) pixels++;
            return pixels;
          });
          return JSON.stringify({
            hidden: panel.hidden,
            cards: document.querySelectorAll(".compare-card").length,
            drawn,
            text: document.getElementById("compare-list").textContent,
            violations: window.__violations,
          });
        })()""")
        self.assertFalse(page["hidden"])
        self.assertGreaterEqual(page["cards"], 2)
        self.assertTrue(all(count > 0 for count in page["drawn"]), page["drawn"])
        self.assertIn("Rows 60", page["text"])
        self.assertIn("dashed blue", page["text"])
        self.assertEqual(page["violations"], [])

    def test_stripped_page_has_no_map(self):
        page = self.run_page(self.stripped, """(() => JSON.stringify({
          noTrackHidden: document.getElementById("no-track").hidden,
          mapHidden: document.getElementById("map-view").hidden,
          banner: document.getElementById("integrity-banner").textContent,
          html: document.documentElement.outerHTML.includes("Latitude stripped"),
          violations: window.__violations,
        }))()""")
        self.assertFalse(page["noTrackHidden"])
        self.assertTrue(page["mapHidden"])
        self.assertIn("Unverified bundle", page["banner"])
        self.assertEqual(page["violations"], [])


if __name__ == "__main__":
    unittest.main()
