"""Checks for the single-file offline review page build."""

import os
from pathlib import Path
import re
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
REVIEW = ROOT / "tools" / "offline_review"
NODE = shutil.which("node")
ESBUILD = (REVIEW / "node_modules" / "esbuild").exists()
SCRIPT_BLOCK = re.compile(r"<script\b([^>]*)>(.*?)</script\s*>", re.IGNORECASE | re.DOTALL)
NEEDS_BUILD = "viewer build needs node and tools/offline_review/node_modules (npm ci --prefix tools/offline_review)"


def esbuild_missing() -> bool:
    return not (NODE and ESBUILD)


@unittest.skipIf(esbuild_missing(), NEEDS_BUILD)
class ViewerBuildTest(unittest.TestCase):
    def test_template_and_sources_stay_modular(self):
        template = (REVIEW / "template.html").read_text(encoding="utf-8")
        for marker in ("__VINOGRAD_CSP__", "__VINOGRAD_DATA__", "/*__VINOGRAD_SCRIPT__*/"):
            self.assertEqual(template.count(marker), 1, marker)
        self.assertNotRegex(template, r"\son[a-z]+\s*=")
        self.assertNotRegex(template, r"\sstyle\s*=")
        self.assertIn('name="third-party-licenses"', template)
        for name in ("format.ts", "data.ts", "viewer.ts", "unit.test.ts"):
            self.assertTrue((REVIEW / "src" / name).is_file(), name)
        source = (REVIEW / "src" / "viewer.ts").read_text(encoding="utf-8")
        source = source.replace("https://esbuild.github.io/", "")
        for forbidden in ("http://", "https://"):
            self.assertNotIn(forbidden, source)

    def test_committed_page_matches_the_build(self):
        committed = (REVIEW / "viewer.html").read_text(encoding="utf-8")
        result = subprocess.run(
            [NODE, str(ROOT / "tools" / "build_viewer.mjs")],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        built = (REVIEW / "viewer.html").read_text(encoding="utf-8")
        self.assertEqual(built, committed, "viewer.html is stale: run node tools/build_viewer.mjs")
        self.assertIn('name="third-party-licenses"', built)
        self.assertIn("Third-party licenses", built)
        self.assertNotIn("<!--", built)
        blocks = SCRIPT_BLOCK.findall(built)
        self.assertEqual(len(blocks), 2)
        self.assertIn("application/json", blocks[0][0])
        self.assertGreater(len(blocks[1][1]), 10000)

    def test_unit_modules_pass(self):
        env = dict(os.environ)
        result = subprocess.run(
            [NODE, str(ROOT / "tools" / "build_viewer.mjs"), "--test"],
            capture_output=True,
            text=True,
            timeout=120,
            env=env,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        run = subprocess.run(
            [NODE, "--test", str(ROOT / "build" / "viewer-unit.mjs")],
            capture_output=True,
            text=True,
            timeout=120,
            env=env,
            check=False,
        )
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertRegex(run.stdout, r"pass [1-9]")
        self.assertRegex(run.stdout, r"fail 0")


if __name__ == "__main__":
    unittest.main()
