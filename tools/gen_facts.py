#!/usr/bin/env python3
"""Regenerate (or verify) the project facts from real test runs.

    make facts        rewrite docs/generated/facts.md and the manifest
    make facts-check  fail if any version, count or skip is out of step

VERSION (application) and SCHEMA_VERSION (telemetry schema) are the two
version sources; they are independent. Counts come from running the test
suites, so the binaries must be built first (both make targets do that).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FACTS = ROOT / "docs" / "generated" / "facts.md"
MANIFEST = ROOT / "project-manifest.json"
ENGINE = ROOT / "build" / "bin" / "sim-engine"


# Skips tolerated by the check: test name -> condition under which it is expected.
def _playwright_available() -> bool:
    """True when node can launch Playwright's Chromium (browser E2E tests)."""
    node = shutil.which("node")
    if not node:
        return False
    try:
        npm_root = subprocess.run(  # noqa: S603 (argv list, no shell)
            [shutil.which("npm") or "npm", "root", "-g"],
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout.strip()
        env = dict(os.environ)
        env["NODE_PATH"] = os.pathsep.join(filter(None, [env.get("NODE_PATH"), npm_root]))
        probe = subprocess.run(  # noqa: S603
            [node, "-e", "require('playwright').chromium.launch().then(async b => { await b.close(); })"],
            capture_output=True,
            text=True,
            timeout=60,
            env=env,
        )
        return probe.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _pyarrow_available() -> bool:
    """True when the optional pyarrow package is installed (Parquet export test)."""
    return importlib.util.find_spec("pyarrow") is not None


def _esbuild_available() -> bool:
    """True when the viewer build can run (node plus the local esbuild dev dependency)."""
    return bool(shutil.which("node")) and (ROOT / "tools" / "offline_review" / "node_modules" / "esbuild").exists()


def _chrome_available() -> bool:
    """True when a Chromium binary can be found for the CDP browser checks."""
    explicit = os.environ.get("VINOGRAD_CHROME")
    if explicit and Path(explicit).exists():
        return True
    node = shutil.which("node")
    if not node:
        return False
    try:
        npm_root = subprocess.run(  # noqa: S603 (argv list, no shell)
            [shutil.which("npm") or "npm", "root", "-g"],
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout.strip()
        env = dict(os.environ)
        env["NODE_PATH"] = os.pathsep.join(filter(None, [env.get("NODE_PATH"), npm_root]))
        probe = subprocess.run(  # noqa: S603
            [node, "-e", "console.log(require('playwright').chromium.executablePath())"],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )
        return probe.returncode == 0 and Path(probe.stdout.strip()).exists()
    except (OSError, subprocess.TimeoutExpired):
        return False


# Skips tolerated by the check: test name -> condition under which it is expected.
def _no_engine() -> bool:
    return not (ROOT / "build" / "bin" / "sim-engine").exists()


def _no_rust_guard() -> bool:
    return not (ROOT / "build" / "bin" / "rust-guard").exists()


ALLOWED_SKIPS = {
    # Node Playwright browser tests (test_offline_review, test_offline_features,
    # test_offline_accessibility and test_downsample).
    **{
        name: (lambda: not _playwright_available())
        for name in (
            "test_browser_enforces_csp_and_draws_charts",
            "test_million_row_page_fits_budget_and_draws",
            "test_axe_and_keyboard_walkthrough_in_browser",
            "test_links_layouts_hostile_input_and_comparison",
        )
    },
    # Chromium DevTools Protocol tests in tests/test_viewer_e2e.py.
    **{
        name: (lambda: not _chrome_available())
        for name in (
            "test_demo_initial_render_and_accessibility",
            "test_keyboard_search_layouts_and_links",
            "test_deep_link_restores_cursor_window_and_channels",
            "test_checksum_banners",
            "test_reduced_page_uses_levels_and_raw_summaries",
            "test_compare_overlays_run_b_on_the_charts",
            "test_stripped_page_has_no_map",
        )
    },
    # Rust envelope tests need the compiled rust-guard binary.
    **{
        name: _no_rust_guard
        for name in (
            "test_seal_writes_aead_envelope_and_open_roundtrips",
            "test_tampering_is_rejected_with_exit_3",
            "test_structural_errors_and_unknown_version_exit_2",
            "test_wrong_key_and_bad_key_file",
        )
    },
    # Engine boundary tests need the compiled sim-engine binary.
    **{
        name: _no_engine
        for name in (
            "test_no_hardware_symbols_in_static_or_dynamic_tables",
            "test_no_hardware_paths_in_strings",
            "test_no_serial_or_gpio_libraries_linked",
            "test_non_null_backend_exits_ex_config",
            "test_null_backend_still_runs",
            "test_scenario_cannot_disable_interlocks",
            "test_hardware_output_from_panel_fails_closed_without_opt_in",
        )
    },
    # Viewer build tests need node and the local esbuild dev dependency.
    **{
        name: (lambda: not _esbuild_available())
        for name in (
            "test_template_and_sources_stay_modular",
            "test_committed_page_matches_the_build",
            "test_unit_modules_pass",
        )
    },
    # Optional extras are not in requirements-dev.txt, so CI skips these two.
    "test_optional_mcap_python_package_reads_the_file": lambda: importlib.util.find_spec("mcap") is None,
    "test_parquet_export_with_pyarrow": lambda: not _pyarrow_available(),
}


class FactsError(Exception):
    pass


def read_text(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8").strip()


def read_json(name: str) -> dict:
    return json.loads(read_text(name))


def run(argv: list[str], env: dict[str, str] | None = None) -> str:
    proc = subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, text=True)  # noqa: S603 (fixed argv)
    if proc.returncode:
        raise FactsError(f"{' '.join(argv)} exited {proc.returncode}:\n{proc.stdout[-4000:]}{proc.stderr[-4000:]}")
    return proc.stdout


def selftest_checks(argv: list[str]) -> int:
    lines = [line for line in run(argv).splitlines() if line.startswith("{")]
    if not lines:
        raise FactsError(f"{' '.join(argv)} printed no JSON result")
    return int(json.loads(lines[-1])["checks"])


def python_results() -> tuple[int, list[str]]:
    """Return (passed count, names of skipped tests) from a pytest JUnit report."""
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "junit.xml"
        run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={report}"])
        cases = list(ET.parse(report).getroot().iter("testcase"))  # noqa: S314 (file we just wrote)
    skipped = [case.get("name", "?") for case in cases if case.find("skipped") is not None]
    return len(cases) - len(skipped), skipped


def rust_passed() -> int:
    env = dict(os.environ, CARGO_TARGET_DIR=str(ROOT / "build" / "cargo"))
    out = run(["cargo", "test", "--manifest-path", "firmware-core/rust-guard/Cargo.toml"], env=env)
    results = re.findall(r"^test result: ok\. (\d+) passed; 0 failed; (\d+) ignored", out, re.M)
    if not results:
        raise FactsError("cargo test printed no result line")
    if any(int(ignored) for _, ignored in results):
        raise FactsError("cargo test reports ignored tests; none are allowed")
    return sum(int(passed) for passed, _ in results)


def collect() -> dict:
    passed, skipped = python_results()
    unexpected = [name for name in skipped if not ALLOWED_SKIPS.get(name, lambda: False)()]
    if unexpected:
        raise FactsError("Python tests skipped outside the allow-list: " + ", ".join(unexpected))
    return {
        "app_version": read_text("VERSION"),
        "schema_version": read_text("SCHEMA_VERSION"),
        "python_passed": passed,
        "python_skipped": len(skipped),
        "rust_passed": rust_passed(),
        "engine_checks": selftest_checks([str(ENGINE), "selftest"]),
        "java_checks": selftest_checks([str(ROOT / "build" / "bin" / "java-selftest")]),
        "telemetry_fields": len(read_json("schemas/telemetry.fields.json")["fields"]),
        "actuator_fields": len(read_json("schemas/actuator.fields.json")["fields"]),
    }


def render(facts: dict) -> str:
    rows = [
        ("Application version (`VERSION`)", "app_version"),
        ("Telemetry schema version (`SCHEMA_VERSION`)", "schema_version"),
        ("Python tests passed (pytest)", "python_passed"),
        ("Python tests skipped (pytest)", "python_skipped"),
        ("Rust tests passed (`cargo test`)", "rust_passed"),
        ("`sim-engine selftest` checks", "engine_checks"),
        ("`java-selftest` checks", "java_checks"),
        ("Telemetry fields", "telemetry_fields"),
        ("Actuator fields", "actuator_fields"),
    ]
    table = "".join(f"| {label} | {facts[key]} |\n" for label, key in rows)
    return (
        "# Project facts\n\n"
        "Generated by `tools/gen_facts.py` from real test runs. Do not edit;\n"
        "run `make facts` to regenerate and `make facts-check` to verify.\n\n"
        "| Fact | Value |\n|---|---|\n" + table
    )


def manifest_verification(facts: dict) -> dict:
    """The entries of project-manifest.json "verification" that carry counts."""
    return {
        "unit": [
            "C HAL tests",
            f"{facts['python_passed']} Python tests",
            f"Rust #[test] suite ({facts['rust_passed']} tests)",
        ],
        "self_tests": [
            f"sim-engine selftest ({facts['engine_checks']} checks)",
            "rust-guard selftest",
            f"java-selftest ({facts['java_checks']} checks)",
            "go-orchestrator selfcheck",
        ],
    }


def version_errors() -> list[str]:
    version, schema = read_text("VERSION"), read_text("SCHEMA_VERSION")
    manifest = read_json("project-manifest.json")
    component = read_json("sbom.cdx.json")["metadata"]["component"]
    with (ROOT / "pyproject.toml").open("rb") as fh:
        pyproject = tomllib.load(fh)
    with (ROOT / "firmware-core" / "rust-guard" / "Cargo.toml").open("rb") as fh:
        cargo = tomllib.load(fh)
    with (ROOT / "firmware-core" / "rust-guard" / "Cargo.lock").open("rb") as fh:
        locked = tomllib.load(fh)["package"]
    rust_lock = next((item["version"] for item in locked if item.get("name") == "rust-guard"), None)
    checks = [
        (
            "schemas/telemetry.fields.json schema_version",
            read_json("schemas/telemetry.fields.json")["schema_version"],
            schema,
        ),
        ("pyproject.toml version", pyproject["project"]["version"], version),
        ("project-manifest.json version", manifest.get("version"), version),
        ("project-manifest.json schema_version", manifest.get("schema_version"), schema),
        ("sbom.cdx.json component name", component.get("name"), "vinograd"),
        ("sbom.cdx.json component version", component.get("version"), version),
        ("firmware-core/rust-guard/Cargo.toml version", cargo["package"]["version"], version),
        ("firmware-core/rust-guard/Cargo.lock rust-guard version", rust_lock, version),
        (
            "host-services/typescript-tooling/package.json version",
            read_json("host-services/typescript-tooling/package.json")["version"],
            version,
        ),
        (
            "tools/offline_review/package.json version",
            read_json("tools/offline_review/package.json")["version"],
            version,
        ),
    ]
    errors = [f"{what} is {got!r}, expected {want!r}" for what, got, want in checks if got != want]
    stamped = (
        ("firmware-core/c-hal/include/telemetry_fields.h", f'#define TLM_APP_VERSION "{version}"'),
        ("firmware-core/c-hal/include/actuator_fields.h", f'#define ACT_APP_VERSION "{version}"'),
        ("firmware-core/rust-guard/src/generated_fields.rs", f'pub const APP_VERSION: &str = "{version}";'),
        ("firmware-core/rust-guard/src/generated_actuator.rs", f'pub const APP_VERSION: &str = "{version}";'),
        ("tools/generated_fields.py", f'APP_VERSION = "{version}"'),
        ("tools/generated_actuator.py", f'APP_VERSION = "{version}"'),
        ("host-services/go-orchestrator/fields.go", f'const AppVersion = "{version}"'),
        ("host-services/java-supervisory/Fields.java", f'public static final String APP_VERSION = "{version}";'),
        (
            "host-services/java-supervisory/ActuatorFields.java",
            f'public static final String APP_VERSION = "{version}";',
        ),
        ("host-services/typescript-tooling/fields.ts", f'export const APP_VERSION = "{version}";'),
        ("host-services/typescript-tooling/actuatorFields.ts", f'export const APP_VERSION = "{version}";'),
    )
    for path, needle in stamped:
        if needle not in read_text(path):
            errors.append(f"{path} is not stamped with VERSION {version!r} (run `make codegen`)")
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        errors.append(f"VERSION {version!r} is not MAJOR.MINOR.PATCH")
    return errors


def readme_errors() -> list[str]:
    """The architecture table links to facts.md instead of repeating counts."""
    text = read_text("README.md")
    section = text.split("## Languages & architecture", 1)[-1].split("\n## ", 1)[0]
    cells = [line.rstrip("|").rsplit("|", 1)[-1] for line in section.splitlines() if line.startswith("|")]
    errors = [
        f"README.md table hardcodes a test count: {cell.strip()}"
        for cell in cells
        if re.search(r"\(\d+|\b\d+ [^|]*(tests|checks)", cell)
    ]
    if "docs/generated/facts.md" not in section:
        errors.append("README.md 'Languages & architecture' does not link to docs/generated/facts.md")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="verify only; write nothing")
    args = parser.parse_args(argv)
    try:
        facts = collect()
        manifest = read_json("project-manifest.json")
        counts = manifest_verification(facts)
        if not args.check:
            FACTS.write_text(render(facts), encoding="utf-8")
            manifest["version"] = facts["app_version"]
            manifest["schema_version"] = facts["schema_version"]
            manifest["verification"].update(counts)
            MANIFEST.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        errors = version_errors() + readme_errors()
        if not FACTS.exists() or FACTS.read_text(encoding="utf-8") != render(facts):
            errors.append("docs/generated/facts.md is stale (run `make facts`)")
        errors += [
            f"project-manifest.json verification.{key} is stale (run `make facts`)"
            for key, value in counts.items()
            if manifest["verification"].get(key) != value
        ]
    except (FactsError, OSError, ValueError, KeyError, ET.ParseError) as error:
        print(f"facts: {error}", file=sys.stderr)
        return 1
    for error in errors:
        print(f"facts: {error}", file=sys.stderr)
    if not errors:
        print(f"facts: {'consistent' if args.check else 'written'}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
