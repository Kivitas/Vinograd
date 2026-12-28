"""Paired A/B benchmark of the offline reviewer: a baseline git ref against this working tree.

Both sides read the same seeded synthetic bundles, round by round, alternating which side
goes first, and every measurement runs in a fresh process. The result is written as JSON,
with a Markdown summary beside it. Timing differences never fail the run; the only gate is
the peak-memory ceiling of the largest export, stored in benchmarks/budgets.json.

    python3 tools/offline_bench_ab.py --base HEAD~1 --output build/bench-ab.json
    python3 tools/offline_bench_ab.py --ceiling-only --output build/bench-ceiling.json
"""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from contextlib import contextmanager
import csv
import json
import os
from pathlib import Path
import platform
import random
import shutil
import subprocess
import sys
import tempfile
from typing import Any

from bench_stats import summarize_pairs

ROOT = Path(__file__).resolve().parents[1]
WORKER = Path(__file__).with_name("offline_bench_worker.py")
BUDGETS = ROOT / "benchmarks" / "budgets.json"
SCHEMA = ROOT / "schemas" / "telemetry.fields.json"
DEFAULT_SIZES = (1_000, 100_000, 1_000_000)
DEFAULT_ROUNDS = 5
DEFAULT_SEED = 20260101
ORIGIN_US = 1_700_000_000_000_000
STEP_US = 10_000
# Column, lowest, highest: inside the bounds of the telemetry schema.
COLUMNS = (
    ("altitude_m", 0.0, 12_000.0),
    ("pitch_deg", -15.0, 15.0),
    ("roll_deg", -180.0, 180.0),
    ("gyro_x", -200.0, 200.0),
    ("gyro_y", -200.0, 200.0),
    ("gyro_z", -200.0, 200.0),
    ("vertical_speed_mps", -300.0, 300.0),
    ("mach", 0.0, 3.0),
    ("thrust_n", 0.0, 5_000.0),
    ("mass_kg", 100.0, 500.0),
)
METRICS = (
    ("read_s", "Bundle read (s)"),
    ("export_s", "Export (s)"),
    ("render_s", "Report render (s)"),
    ("peak_rss_bytes", "Export peak RSS (MiB)"),
)


class BenchError(RuntimeError):
    """The benchmark could not be run."""


def write_bundle(root: Path, rows: int, seed: int = DEFAULT_SEED) -> Path:
    """Write a synthetic manifest bundle. The same rows and seed give the same bytes."""
    if rows < 1:
        raise ValueError("a bundle needs at least one row")
    generator = random.Random(seed)  # noqa: S311 (synthetic test data)
    root.mkdir(parents=True)
    stride = max(1, rows // 1_000)
    track: list[tuple[float, float, int]] = []
    with (root / "telemetry.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(["timestamp_us", "seq", *(name for name, _, _ in COLUMNS)])
        for index in range(rows):
            stamp = ORIGIN_US + STEP_US * index
            values = [f"{generator.uniform(low, high):.4f}" for _, low, high in COLUMNS]
            if generator.random() < 0.005:
                values[generator.randrange(len(values))] = ""
            writer.writerow([stamp, index, *values])
            if index % stride == 0:
                track.append((round(10 + index / rows, 6), round(50 + generator.random() / 1_000, 6), stamp))

    stamps = [ORIGIN_US + STEP_US * (rows * part // 10) for part in range(10)]
    documents: dict[str, object] = {
        "manifest.json": {
            "version": 1,
            "telemetry_schema": json.loads(SCHEMA.read_text(encoding="utf-8"))["schema_version"],
            "title": f"Benchmark bundle, {rows} rows",
            "telemetry": "telemetry.csv",
            "events": "events.json",
            "status": "status.json",
            "track": "track.geojson",
        },
        "events.json": [{"timestamp_us": stamp, "label": f"Marker {number}"} for number, stamp in enumerate(stamps)],
        "status.json": [{"timestamp_us": stamps[0], "source": "bench", "status": "NOMINAL", "note": "synthetic"}],
        "track.geojson": {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"timestamps_us": [stamp for _, _, stamp in track]},
                    "geometry": {"type": "LineString", "coordinates": [[lon, lat] for lon, lat, _ in track]},
                }
            ],
        },
    }
    for name, document in documents.items():
        (root / name).write_bytes((json.dumps(document) + "\n").encode("utf-8"))
    return root


def git(*arguments: str) -> str:
    executable = shutil.which("git")
    if not executable:
        raise BenchError("git is required for a baseline comparison")
    process = subprocess.run(  # noqa: S603 (argv list, no shell)
        [executable, "-C", str(ROOT), *arguments],
        capture_output=True,
        text=True,
        check=False,
    )
    if process.returncode:
        raise BenchError(f"git {' '.join(arguments)} failed: {process.stderr.strip()}")
    return process.stdout.strip()


def resolve_commit(ref: str) -> str:
    return git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")


def default_base() -> str:
    """The merge-base with the main branch, or HEAD~1 when HEAD is already on it."""
    head = resolve_commit("HEAD")
    for ref in ("origin/main", "main"):
        try:
            base = git("merge-base", "HEAD", ref)
        except BenchError:
            continue
        if base != head:
            return base
    return resolve_commit("HEAD~1")


@contextmanager
def baseline_tree(commit: str, parent: Path) -> Iterator[Path]:
    """A detached git worktree of the commit, removed afterwards."""
    tree = parent / "baseline"
    git("worktree", "add", "--quiet", "--detach", str(tree), commit)
    try:
        yield tree
    finally:
        git("worktree", "remove", "--force", str(tree))


def measure(stage: str, tree: Path, bundle: Path, scratch: Path, cache: Path) -> dict[str, float | None]:
    environment = os.environ | {"PYTHONPYCACHEPREFIX": str(cache), "SOURCE_DATE_EPOCH": "0"}
    environment.pop("PYTHONPATH", None)
    with tempfile.TemporaryDirectory(dir=scratch) as workdir:
        process = subprocess.run(  # noqa: S603 (argv list, no shell)
            [sys.executable, str(WORKER), stage, str(tree), str(bundle), workdir],
            capture_output=True,
            text=True,
            check=False,
            env=environment,
            timeout=900,
        )
    if process.returncode:
        raise BenchError(f"{stage} failed for {tree}: {process.stderr.strip()[-2000:]}")
    result: dict[str, float | None] = json.loads(process.stdout)
    return result


def run_pairs(
    trees: dict[str, Path],
    bundle: Path,
    rounds: int,
    scratch: Path,
) -> dict[str, list[dict[str, float | None]]]:
    """Interleave the sides, alternating the order so drift does not favor either one."""
    samples: dict[str, list[dict[str, float | None]]] = {side: [] for side in trees}
    for number in range(rounds):
        order = list(trees) if number % 2 == 0 else list(reversed(list(trees)))
        sample: dict[str, dict[str, float | None]] = {side: {} for side in trees}
        for stage in ("read", "export"):
            for side in order:
                sample[side] |= measure(stage, trees[side], bundle, scratch, scratch / f"pycache-{side}")
        for side in trees:
            samples[side].append(sample[side])
    return samples


def compare(samples: dict[str, list[dict[str, float | None]]], seed: int) -> dict[str, Any]:
    """Summarize each metric that both sides reported in every round."""
    metrics: dict[str, Any] = {}
    for key, _ in METRICS:
        before = [sample[key] for sample in samples["baseline"] if sample[key] is not None]
        after = [sample[key] for sample in samples["candidate"] if sample[key] is not None]
        complete = len(before) == len(samples["baseline"]) and len(after) == len(samples["candidate"])
        metrics[key] = (
            summarize_pairs(
                [value for value in before if value is not None],
                [value for value in after if value is not None],
                seed=seed,
            )
            if complete
            else None
        )
    return metrics


def read_budget(path: Path = BUDGETS) -> tuple[int, int]:
    """Return (rows, maximum peak RSS in bytes) of the export memory ceiling."""
    budget = json.loads(path.read_text(encoding="utf-8"))["export_peak_rss"]
    rows, limit = budget["rows"], budget["max_bytes"]
    if type(rows) is not int or type(limit) is not int or rows < 1 or limit < 1:
        raise ValueError(f"{path}: rows and max_bytes must be positive integers")
    return rows, limit


def check_ceiling(rows: int, limit: int, peaks: list[float | None]) -> dict[str, Any]:
    """Compare the worst export peak with the ceiling. A missing reading is an error, not a pass."""
    readings = [peak for peak in peaks if peak is not None]
    if not readings or len(readings) != len(peaks):
        raise BenchError("peak RSS is not available on this platform, so the ceiling cannot be checked")
    peak = max(readings)
    return {"rows": rows, "max_bytes": limit, "peak_bytes": int(peak), "passed": peak <= limit}


def machine() -> dict[str, Any]:
    return {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cpus": os.cpu_count(),
        "python": platform.python_version(),
    }


def shown(key: str, value: float, signed: bool = False) -> str:
    sign = "+" if signed else ""
    if key == "peak_rss_bytes":
        return f"{value / 2**20:{sign}.1f}"
    return f"{value:{sign}.4f}"


def render_summary(result: dict[str, Any]) -> str:
    lines = ["# Offline review benchmark", ""]
    if result["cases"]:
        lines.extend(
            [
                f"Baseline `{result['baseline']['commit'][:12]}`, candidate `{result['candidate']['commit'][:12]}`"
                f"{' with uncommitted changes' if result['candidate']['dirty'] else ''}, "
                f"{result['rounds']} paired rounds, seed {result['seed']}.",
                "",
                "Difference is candidate minus baseline (positive is slower or larger). Timing is not gated.",
                "",
                "| Rows | Metric | Baseline median | Candidate median | Median difference | 95% CI | Change |",
                "|---|---|---|---|---|---|---|",
            ]
        )
    for case in result["cases"]:
        for key, label in METRICS:
            row = case["metrics"][key]
            if row is None:
                lines.append(f"| {case['rows']} | {label} | not available on both sides | | | | |")
                continue
            low, high = row["diff_ci95"]
            change = "" if row["diff_pct"] is None else f"{row['diff_pct']:+.1f}%"
            lines.append(
                f"| {case['rows']} | {label} | {shown(key, row['baseline_median'])} "
                f"| {shown(key, row['candidate_median'])} | {shown(key, row['diff_median'], True)} "
                f"| {shown(key, low, True)} to {shown(key, high, True)} | {change} |"
            )
    ceiling = result["ceiling"]
    lines.append("")
    if ceiling is None:
        lines.append("Memory ceiling: not checked (the budgeted size was not run).")
    else:
        lines.append(
            f"Memory ceiling, {ceiling['rows']}-row export: {ceiling['peak_bytes'] / 2**20:.1f} MiB of "
            f"{ceiling['max_bytes'] / 2**20:.1f} MiB allowed — {'passed' if ceiling['passed'] else 'FAILED'}."
        )
    return "\n".join(lines) + "\n"


def positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def benchmark(args: argparse.Namespace, scratch: Path) -> dict[str, Any]:
    budget_rows, limit = read_budget()
    result: dict[str, Any] = {
        "machine": machine(),
        "seed": args.seed,
        "cases": [],
        "ceiling": None,
        "candidate": {"commit": resolve_commit("HEAD"), "dirty": bool(git("status", "--porcelain"))}
        if not args.ceiling_only
        else None,
    }
    if args.ceiling_only:
        bundle = write_bundle(scratch / "bundle", budget_rows, args.seed)
        sample = measure("export", ROOT, bundle, scratch, scratch / "pycache")
        result["ceiling"] = check_ceiling(budget_rows, limit, [sample["peak_rss_bytes"]])
        return result

    base = args.base or default_base()
    result["baseline"] = {"ref": base, "commit": resolve_commit(base)}
    result["rounds"] = args.rounds
    with baseline_tree(result["baseline"]["commit"], scratch) as tree:
        trees = {"baseline": tree, "candidate": ROOT}
        # One discarded run per side, so that neither pays for byte compilation in round 1.
        warmup = write_bundle(scratch / "warmup", 10, args.seed)
        for side, path in trees.items():
            for stage in ("read", "export"):
                measure(stage, path, warmup, scratch, scratch / f"pycache-{side}")
        for rows in args.sizes:
            print(f"{rows} rows, {args.rounds} rounds", file=sys.stderr, flush=True)
            bundle = write_bundle(scratch / f"bundle-{rows}", rows, args.seed)
            samples = run_pairs(trees, bundle, args.rounds, scratch)
            result["cases"].append({"rows": rows, "metrics": compare(samples, args.seed), "samples": samples})
            if rows == budget_rows:
                peaks = [sample["peak_rss_bytes"] for sample in samples["candidate"]]
                result["ceiling"] = check_ceiling(budget_rows, limit, peaks)
            shutil.rmtree(bundle)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", help="baseline git ref (default: merge-base with main, else HEAD~1)")
    parser.add_argument("--sizes", type=positive, nargs="+", default=list(DEFAULT_SIZES), help="rows per bundle")
    parser.add_argument("--rounds", type=positive, default=DEFAULT_ROUNDS, help="paired rounds per size")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--ceiling-only", action="store_true", help="only check the memory ceiling of this tree")
    parser.add_argument("--output", type=Path, required=True, help="JSON result; the summary goes beside it as .md")
    args = parser.parse_args(argv)
    try:
        with tempfile.TemporaryDirectory(prefix="vinograd-bench-ab-") as directory:
            result = benchmark(args, Path(directory))
        summary = render_summary(result)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        args.output.with_suffix(".md").write_text(summary, encoding="utf-8")
    except (BenchError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        print(f"offline benchmark: {error}", file=sys.stderr)
        return 2
    print(summary, end="")
    if result["ceiling"] and not result["ceiling"]["passed"]:
        print("offline benchmark: export peak RSS is above the ceiling", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
