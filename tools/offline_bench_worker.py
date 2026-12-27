"""Run one offline-reviewer measurement in a fresh process, against the tools of a given tree.

    offline_bench_worker.py read|export TREE BUNDLE WORKDIR

Prints one JSON object. It has to work with older trees, so it uses only the
standard library and reports null for a stage the tree does not have.
"""

from __future__ import annotations

from contextlib import redirect_stdout
import importlib
from io import StringIO
import json
from pathlib import Path
import statistics
import sys
from time import perf_counter
from types import ModuleType

RENDER_REPEATS = 5


def peak_rss_bytes() -> int | None:
    """Peak resident set size of this process, or None where it cannot be read."""
    try:
        import resource
    except ImportError:
        return None
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # macOS counts bytes; Linux counts KiB.
    return peak if sys.platform == "darwin" else peak * 1024


def load_review(tree: Path) -> ModuleType:
    tools = (tree / "tools").resolve()
    # Replace this script's directory, so that no module of another tree can be imported.
    sys.path[0] = str(tools)
    module = importlib.import_module("vinograd_offline")
    if Path(str(module.__file__)).resolve().parent != tools:
        raise SystemExit(f"imported the reviewer from the wrong tree: {module.__file__}")
    return module


def measure_read(review: ModuleType, bundle: Path, workdir: Path) -> dict[str, float | None]:
    started = perf_counter()
    data = review.load_bundle(bundle)
    read_s = perf_counter() - started

    render_s = None
    names = ("build_report", "render_csv", "render_markdown", "render_pdf")
    if all(hasattr(review, name) for name in names):
        report = json.loads(json.dumps(review.build_report(data, None, None, "m/s")))
        samples = []
        for _ in range(RENDER_REPEATS):
            started = perf_counter()
            review.render_csv(report)
            review.render_markdown(report)
            review.render_pdf(report, workdir / "render.pdf")
            samples.append(perf_counter() - started)
        render_s = statistics.median(samples)
    return {"read_s": read_s, "render_s": render_s}


def measure_export(review: ModuleType, bundle: Path, workdir: Path) -> dict[str, float | None]:
    started = perf_counter()
    with redirect_stdout(StringIO()):
        status = review.main(["export", str(bundle), "--output", str(workdir / "report")])
    export_s = perf_counter() - started
    if status:
        raise SystemExit(status)
    return {"export_s": export_s, "peak_rss_bytes": peak_rss_bytes()}


def main(argv: list[str]) -> None:
    stages = {"read": measure_read, "export": measure_export}
    if len(argv) != 4 or argv[0] not in stages:
        raise SystemExit("usage: offline_bench_worker.py read|export TREE BUNDLE WORKDIR")
    stage, tree, bundle, workdir = argv[0], Path(argv[1]), Path(argv[2]), Path(argv[3])
    print(json.dumps(stages[stage](load_review(tree), bundle, workdir)))


if __name__ == "__main__":
    main(sys.argv[1:])
