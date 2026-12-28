"""Review features of the offline page: layouts, deep links, data quality and run comparison."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))
import vinograd_offline as review  # noqa: E402
from test_offline_accessibility import write_recording  # noqa: E402
from test_offline_review import csp_directives, node_playwright, sha256_source  # noqa: E402

BUNDLES = ROOT / "tests" / "fixtures" / "bundles"
DEMO = ROOT / "examples" / "offline"
REVIEW_SOURCES = ROOT / "tools" / "offline_review"
ESBUILD = REVIEW_SOURCES / "node_modules" / "esbuild"
DATA_BLOCK = re.compile(r'<script type="application/json" id="review-data">(.*?)</script>', re.DOTALL)
CODE_BLOCK = re.compile(r"<script>(.*?)</script>", re.DOTALL)
KEYS = ["altitude_m", "roll_deg", "mach"]
HOSTILE = "<img src=x onerror=alert(1)>"


def layout(**changes):
    data = {
        "format": "vinograd-layout",
        "version": 1,
        "channels": [{"key": "roll_deg", "shown": True}, {"key": "altitude_m", "shown": False}],
        "window": {"start_s": 0.5, "end_s": 2},
    }
    data.update(changes)
    return json.dumps({key: value for key, value in data.items() if value is not ...})


def quality(name):
    return {item["key"]: item for item in review.data_quality(review.load_bundle(BUNDLES / name))}


def embedded(page):
    return json.loads(DATA_BLOCK.search(page).group(1))


@unittest.skipUnless(
    shutil.which("node") and ESBUILD.exists(), "Node and esbuild are needed (npm ci --prefix tools/offline_review)"
)
class ViewerFunctionTest(unittest.TestCase):
    """The layout and fragment parsers, run in Node straight from the viewer source (src/format.ts)."""

    def call(self, function, arguments):
        program = (
            "const { buildSync } = require(process.argv[1]);\n"
            "const [bundle] = buildSync({ entryPoints: [process.argv[2]], bundle: true, format: 'cjs',"
            " platform: 'node', write: false, logLevel: 'error' }).outputFiles;\n"
            "const module = { exports: {} };\n"
            "new Function('module', 'exports', bundle.text)(module, module.exports);\n"
            "const calls = JSON.parse(require('fs').readFileSync(0, 'utf8'));\n"
            f"console.log(JSON.stringify(calls.map(args => module.exports.{function}(...args))));\n"
        )
        result = subprocess.run(
            [shutil.which("node"), "-e", program, str(ESBUILD), str(REVIEW_SOURCES / "src" / "format.ts")],
            input=json.dumps(arguments),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_valid_layout_is_accepted(self):
        [result] = self.call("parseLayout", [[layout()]])
        self.assertEqual(result["layout"], json.loads(layout()))

    def test_unknown_versions_are_refused_by_name(self):
        results = self.call("parseLayout", [[layout(version=value)] for value in (2, 0, "1", 1.5, None, ...)])
        for result in results:
            self.assertNotIn("layout", result)
            self.assertIn("Unsupported layout version", result["error"])

    def test_anything_but_the_documented_shape_is_refused(self):
        item = {"key": "mach", "shown": True}
        texts = [
            "",
            "nonsense",
            "null",
            "[]",
            "1",
            '"vinograd-layout"',
            "{}",
            layout(format="other"),
            layout(extra=1),
            layout(channels=...),
            layout(window=...),
            layout(channels={}),
            layout(channels=[None]),
            layout(channels=[item, item]),
            layout(channels=[{**item, "shown": 1}]),
            layout(channels=[{**item, "extra": 1}]),
            layout(channels=[{"key": HOSTILE, "shown": True}]),
            layout(channels=[{"key": f"c{n}", "shown": True} for n in range(201)]),
            layout(window={"start_s": 2, "end_s": 1}),
            layout(window={"start_s": "0", "end_s": 1}),
            layout(window={"start_s": 0}),
            layout(window={"start_s": 0, "end_s": 1, "x": 1}),
            layout().replace("0.5", "-1e999"),
            layout() + " " * 70_000,
        ]
        for text, result in zip(texts, self.call("parseLayout", [[text] for text in texts]), strict=True):
            with self.subTest(text=text[:80]):
                self.assertEqual(list(result), ["error"])

    def parse(self, *fragments):
        return self.call("parseFragment", [[fragment, KEYS, 0, 10] for fragment in fragments])

    def test_fragment_round_trip(self):
        view = {"start": 0.25, "end": 9.5, "cursor": 1e-7, "channels": ["roll_deg", "mach"]}
        [text] = self.call("formatFragment", [[view]])
        self.assertEqual(text, "#t0=0.25&t1=9.5&c=1e-7&ch=roll_deg,mach")
        self.assertEqual(self.parse(text), [view])

    def test_fragment_values_are_clamped_and_partial_views_allowed(self):
        self.assertEqual(
            self.parse("#t0=-5&t1=99&c=12", "#c=3", "#ch=", "#t0=1"),
            [{"start": 0, "end": 10, "cursor": 10}, {"cursor": 3}, {"channels": []}, None],
        )

    def test_hostile_fragments_yield_only_numbers_and_known_keys(self):
        fragments = [
            "",
            "#",
            "#timeline-section",
            f"#{HOSTILE}",
            f"#ch={HOSTILE}",
            f"#t0={HOSTILE}&t1=2&c=alert(1)",
            "#t0=1e999&t1=2&c=NaN",
            "#t0=0x10&t1=Infinity&c=1_0",
            "#t0=3&t1=1",
            "#ch=__proto__,constructor,toString",
            "#__proto__=1&constructor=2",
            "#c=%3Cimg%3E",
            "#c=" + "9" * 5000,
            "t0=1&t1=2",
            f"#ch=mach,{HOSTILE},mach&x={HOSTILE}",
            "#c=1&c=" + HOSTILE,
        ]
        results = self.parse(*fragments)
        self.assertEqual(results[:-2], [None] * (len(fragments) - 2))
        self.assertEqual(results[-2:], [{"channels": ["mach"]}, {"cursor": 1}])

    def test_only_the_fragment_of_the_url_is_read(self):
        code = CODE_BLOCK.search(review.TEMPLATE.read_text(encoding="utf-8")).group(1)
        # location.href is only copied (Copy link) and shown, never parsed into page state.
        self.assertEqual(set(re.findall(r"\blocation\b(?:\.\w+)?", code)), {"location.hash", "location.href"})
        self.assertEqual(len(re.findall(r"\blocation\.href\b", code)), 1)
        for forbidden in ("innerHTML", "insertAdjacentHTML", "document.URL", "documentURI", "eval("):
            self.assertNotIn(forbidden, code)


class DataQualityTest(unittest.TestCase):
    def test_gap_missing_values_and_rate_of_the_current_fixture(self):
        channels = quality("current")
        altitude = channels["altitude_m"]
        self.assertEqual((altitude["samples"], altitude["missing"], altitude["first_missing_s"]), (7, 0, None))
        self.assertEqual(altitude["sequence_gaps"], 1)
        gap = altitude["longest_gap"]
        self.assertEqual((gap["start_s"], gap["end_s"], gap["skipped"]), (1.05, 2.75, 2))
        self.assertAlmostEqual(gap["duration_s"], 1.7)
        self.assertAlmostEqual(altitude["rate_hz"], 6 / 4)
        self.assertAlmostEqual(altitude["jitter_ms"], statistics.pstdev([250, 550, 250, 1700, 700, 550]))
        self.assertEqual((altitude["timestamp_regressions"], altitude["timestamp_duplicates"]), (0, 0))
        self.assertEqual((channels["thrust_n"]["missing"], channels["thrust_n"]["first_missing_s"]), (1, 0.8))
        gyro = channels["gyro_x"]
        self.assertEqual((gyro["samples"], gyro["missing"], gyro["first_missing_s"]), (6, 1, 2.75))
        self.assertAlmostEqual(gyro["rate_hz"], 5 / 4)
        self.assertAlmostEqual(gyro["jitter_ms"], statistics.pstdev([250, 550, 250, 2400, 550]))

    def test_blank_and_absent_values_are_missing(self):
        channels = quality("telemetry-only")
        altitude = channels["altitude_m"]
        self.assertEqual((altitude["samples"], altitude["missing"], altitude["first_missing_s"]), (2, 1, 0.25))
        self.assertAlmostEqual(altitude["rate_hz"], 2)
        self.assertEqual(altitude["jitter_ms"], 0)
        absent = channels["mach"]
        self.assertEqual(
            (absent["samples"], absent["missing"], absent["rate_hz"], absent["jitter_ms"]), (0, 3, None, None)
        )
        self.assertEqual((altitude["sequence_gaps"], altitude["longest_gap"]), (0, None))

    def test_nonfinite_values_count_as_missing_and_no_sequence_is_not_zero_gaps(self):
        gyro = quality("float-edges")["gyro_x"]
        self.assertEqual((gyro["samples"], gyro["missing"]), (6, 7))
        self.assertIsNone(gyro["sequence_gaps"])

    def test_regressions_duplicates_and_longest_gap(self):
        found = review.record_quality([0, 1, 1, 0.5, 2, 9, 10], [0, 1, 2, 3, 5, "20", None])
        self.assertEqual((found["timestamp_regressions"], found["timestamp_duplicates"]), (1, 1))
        self.assertEqual(found["first_timestamp_problem_s"], 1)
        self.assertEqual(found["sequence_gaps"], 2)
        self.assertEqual(found["longest_gap"], {"start_s": 2, "end_s": 9, "duration_s": 7, "skipped": 14})

    def test_figures_come_from_raw_samples_when_the_page_is_reduced(self):
        with tempfile.TemporaryDirectory() as temporary:
            write_recording(Path(temporary), 20_000)
            data = review.load_bundle(Path(temporary))
        page, info = review.build_view(data, 0.5)
        self.assertFalse(info["raw_embedded"])
        altitude = embedded(page)["quality"][0]
        self.assertEqual((altitude["samples"], altitude["sequence_gaps"]), (20_000, 1))


class CompareTest(unittest.TestCase):
    def test_page_holds_both_runs_and_their_differences(self):
        first, second = (review.load_bundle(BUNDLES / name) for name in ("current", "telemetry-only"))
        page, info = review.build_compare_view(first, second)
        data = embedded(page)
        self.assertEqual(data["compare"]["title"], second["title"])
        self.assertEqual(data["compare"]["start_s"], 0)
        self.assertEqual((data["compare"]["events"], data["compare"]["track"]), ([], None))
        altitude = data["comparison"][0]
        self.assertEqual((altitude["a"]["max"], altitude["b"]["max"]), (13, 12))
        self.assertEqual((altitude["delta"]["max"], altitude["delta"]["min"], altitude["delta"]["valid"]), (-1, 0, -5))
        self.assertAlmostEqual(altitude["delta"]["mean"], 11 - 82 / 7)
        mach = next(row for row in data["comparison"] if row["key"] == "mach")
        self.assertIsNone(mach["delta"]["mean"])
        self.assertTrue(info["compare"]["raw_embedded"])
        _, directives = csp_directives(page)
        self.assertEqual(directives["script-src"], [sha256_source(CODE_BLOCK.search(page).group(1))])
        self.assertEqual(directives["connect-src"], ["'none'"])

    def test_both_runs_share_the_budget(self):
        with tempfile.TemporaryDirectory() as temporary:
            write_recording(Path(temporary), 40_000)
            data = review.load_bundle(Path(temporary))
        alone = review.build_view(data, 3)[1]
        page, info = review.build_compare_view(data, data, 3)
        self.assertTrue(alone["raw_embedded"])
        self.assertLessEqual(len(page.encode("utf-8")), 3_000_000)
        self.assertEqual((info["raw_embedded"], info["compare"]["raw_embedded"]), (False, False))
        self.assertEqual(info["levels"], info["compare"]["levels"])
        self.assertTrue(
            all(row["delta"]["mean"] == 0 for row in embedded(page)["comparison"] if row["delta"]["mean"] is not None)
        )
        small = embedded(review.build_compare_view(data, data, 0.01)[0])
        self.assertIn("over the 0.01 MB budget", small["notes"][0])

    def test_command_line(self):
        def run(*arguments):
            out, err = StringIO(), StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = review.main(["view", str(DEMO), *arguments])
            return code, out.getvalue(), err.getvalue()

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            other = root / "other"
            shutil.copytree(BUNDLES / "current", other)
            manifest = json.loads((other / "manifest.json").read_text(encoding="utf-8"))
            manifest["title"] = "</script><script>alert(1)</script>"
            (other / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            code, out, err = run("--compare", str(other), "--output", str(root / "page.html"))
            self.assertEqual(code, 0, err)
            result = json.loads(out)
            self.assertIn("compare", result["page"])
            self.assertTrue(any(warning.startswith("Run B: ") for warning in result["warnings"]))
            page = (root / "page.html").read_text(encoding="utf-8")
            self.assertNotIn("<script>alert(1)", page)
            self.assertEqual(embedded(page)["compare"]["title"], manifest["title"])
            code, _, err = run("--compare", str(root / "absent"), "--output", str(root / "page.html"))
            self.assertEqual(code, 1)
            self.assertIn("import comparison recording", err)
            code, _, err = run("--compare", str(other), "--output", str(other / "page.html"))
            self.assertEqual(code, 1)
            self.assertIn("outside the imported recording", err)


BROWSER_FEATURES = r"""
const { chromium } = require("playwright");
const [page, compared, hostile] = process.argv.slice(1);
(async () => {
  const browser = await chromium.launch();
  try {
    const context = await browser.newContext();
    await context.addInitScript(() => {
      window.__violations = [];
      window.__alerts = 0;
      window.alert = () => { window.__alerts++; };
      document.addEventListener("securitypolicyviolation", event => window.__violations.push(event.violatedDirective));
    });
    const errors = [];
    const tab = await context.newPage();
    tab.on("pageerror", error => errors.push(String(error)));
    const ready = () => tab.waitForFunction(() => performance.getEntriesByName("offline-first-frame").length > 0);
    const open = async url => {
      await tab.goto("about:blank");
      await tab.goto(url);
      await ready();
    };
    const view = () => tab.evaluate(() => ({
      start: Number(document.getElementById("start").value),
      end: Number(document.getElementById("end").value),
      cursor: Number(document.getElementById("timeline").value),
      shown: [...document.querySelectorAll("#chart-list article:not([hidden]) h3")].map(node => node.textContent),
      hash: location.hash,
      images: document.querySelectorAll("img").length,
      elements: document.querySelectorAll("*").length,
      violations: window.__violations.length,
      alerts: window.__alerts,
    }));
    const settle = () => tab.waitForTimeout(800);
    const result = {};
    const url = "file://" + page;

    await open(url);
    await settle();
    result.initial = await view();
    await open(url + "#t0=1&t1=3&c=2&ch=roll_deg,altitude_m");
    result.linked = await view();
    await tab.click("#zoom-out");
    await settle();
    result.changed = await view();
    result.history = await tab.evaluate(() => history.length);
    await open(url);
    result.restored = await view();

    for (const payload of hostile.split("\n")) {
      await open(url + payload);
      result.hostile = [...(result.hostile ?? []), await view()];
      await tab.evaluate(value => { location.hash = value; }, payload);
      await tab.waitForTimeout(50);
    }
    const stored = { recording: "x", layout: { format: "vinograd-layout", version: "<img src=x>" } };
    await tab.evaluate(value => localStorage.setItem("vinograd.layout", value), JSON.stringify(stored));
    await open(url);
    result.badStorage = await view();
    await tab.locator("#layout-file").setInputFiles({
      name: "x.json", mimeType: "application/json",
      buffer: Buffer.from(JSON.stringify({ format: "vinograd-layout", version: "<img src=x onerror=alert(1)>" })),
    });
    await tab.waitForFunction(() => document.getElementById("layout-status").textContent !== "");
    result.badFile = await view();
    result.message = await tab.locator("#layout-status").textContent();

    await context.addInitScript(() => {
      Object.defineProperty(window, "localStorage", { get() { throw new DOMException("blocked", "SecurityError"); } });
    });
    await open(url);
    await tab.click("#zoom-in");
    await settle();
    result.noStorage = await view();

    await open("file://" + compared + "#c=4");
    result.compare = await tab.evaluate(() => ({
      note: document.getElementById("compare-note").textContent,
      rows: document.querySelectorAll("#compare-rows tr").length,
      quality: document.querySelectorAll("#quality-rows tr").length,
      meta: document.querySelector("#chart-list .plot-meta").textContent,
      selected: document.querySelector("#chart-list output").textContent,
      sample: document.getElementById("sample-time").textContent,
      violations: window.__violations.length,
    }));
    result.errors = errors;
    console.log(JSON.stringify(result));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
"""


class BrowserFeatureTest(unittest.TestCase):
    def test_links_layouts_hostile_input_and_comparison(self):
        runtime = node_playwright()
        if runtime is None:
            self.skipTest("Node with the playwright package and its Chromium is not available")
        node, env = runtime
        hostile = [
            f"#ch={HOSTILE}",
            f"#t0={HOSTILE}&t1={HOSTILE}&c={HOSTILE}",
            "#%E0%A4%A",
            "#ch=__proto__&c=1e999",
            f"#{HOSTILE}",
        ]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            data = review.load_bundle(DEMO)
            review.write_view(data, root / "page.html")
            review.write_view(data, root / "compare.html", compare=review.load_bundle(BUNDLES / "telemetry-only"))
            result = subprocess.run(
                [
                    node,
                    "-e",
                    BROWSER_FEATURES,
                    str((root / "page.html").resolve()),
                    str((root / "compare.html").resolve()),
                    "\n".join(hostile),
                ],
                capture_output=True,
                text=True,
                timeout=180,
                env=env,
                check=False,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        seen = json.loads(result.stdout)
        self.assertEqual(seen["errors"], [])
        initial, linked, changed, restored = (seen[name] for name in ("initial", "linked", "changed", "restored"))
        self.assertEqual(initial["hash"], "", "loading the page must not write a link")
        self.assertEqual((linked["start"], linked["end"], linked["cursor"]), (1, 3, 2))
        self.assertEqual(linked["shown"], ["Roll", "Recorded altitude (reference unspecified)"])
        self.assertTrue(changed["hash"].startswith("#t0=0&t1="), changed["hash"])
        self.assertTrue(changed["hash"].endswith("&c=2&ch=roll_deg,altitude_m"), changed["hash"])
        self.assertLessEqual(seen["history"], 4, "state changes must replace, not add, history entries")
        for key in ("start", "end", "shown"):
            self.assertEqual(restored[key], changed[key], key)
        # Hostile fragments leave the stored view; a hostile stored layout leaves the defaults.
        for outcomes, expected in ((seen["hostile"], restored), ([seen["badStorage"], seen["badFile"]], initial)):
            for outcome in outcomes:
                self.assertEqual((outcome["images"], outcome["alerts"], outcome["violations"]), (0, 0, 0))
                self.assertEqual(outcome["elements"], initial["elements"])
                self.assertEqual(outcome["shown"], expected["shown"])
        self.assertIn("Unsupported layout version", seen["message"])
        self.assertLess(seen["noStorage"]["end"] - seen["noStorage"]["start"], initial["end"])
        compare = seen["compare"]
        self.assertIn("run B (dashed line)", compare["note"])
        self.assertEqual((compare["rows"], compare["quality"]), (10, 20))
        self.assertIn("Run B (dashed)", compare["meta"])
        self.assertRegex(compare["selected"], r"^A .+ · B Unavailable$")
        self.assertIn("Run B has no data here", compare["sample"])
        self.assertEqual(compare["violations"], 0)


if __name__ == "__main__":
    unittest.main()
