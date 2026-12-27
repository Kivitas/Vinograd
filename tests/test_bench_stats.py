"""Tests for the offline benchmark statistics, fixtures and memory ceiling."""

import json
from pathlib import Path
import sys
import tempfile
import unittest

try:
    import pytest
except ImportError as error:  # `make test` uses unittest, which also runs where pytest is absent.
    raise unittest.SkipTest("the benchmark tests need pytest") from error

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import bench_stats
import offline_bench_ab as ab
import vinograd_offline as review


def test_percentile_interpolates():
    assert bench_stats.percentile([1.0, 2.0, 4.0], 0) == 1.0
    assert bench_stats.percentile([1.0, 2.0, 4.0], 0.75) == 3.0
    assert bench_stats.percentile([1.0, 2.0, 4.0], 1) == 4.0
    assert bench_stats.percentile([7.0], 0.5) == 7.0


@pytest.mark.parametrize("values, fraction", [([], 0.5), ([1.0], -0.1), ([1.0], 1.1)])
def test_percentile_rejects_bad_input(values, fraction):
    with pytest.raises(ValueError):
        bench_stats.percentile(values, fraction)


def test_bootstrap_is_seeded_and_bounded_by_the_data():
    values = [3.0, 1.0, 4.0, 1.5, 9.0, 2.6, 5.0]
    low, high = bench_stats.bootstrap_ci(values, seed=1)
    assert (low, high) == bench_stats.bootstrap_ci(values, seed=1)
    assert min(values) <= low <= 3.0 <= high <= max(values)


def test_bootstrap_of_constant_values_has_no_width():
    assert bench_stats.bootstrap_ci([2.0] * 5) == (2.0, 2.0)


def test_bootstrap_interval_of_the_mean_matches_the_normal_approximation():
    values = [float(value) for value in range(101)]  # mean 50, standard error about 2.9
    low, high = bench_stats.bootstrap_ci(values, lambda sample: sum(sample) / len(sample), seed=7)
    assert low == pytest.approx(50 - 1.96 * 2.9, abs=1.0)
    assert high == pytest.approx(50 + 1.96 * 2.9, abs=1.0)


def test_bootstrap_wider_confidence_is_no_narrower():
    values = [float(value * value) for value in range(20)]
    narrow = bench_stats.bootstrap_ci(values, confidence=0.5)
    wide = bench_stats.bootstrap_ci(values, confidence=0.99)
    assert wide[0] <= narrow[0] <= narrow[1] <= wide[1]


@pytest.mark.parametrize("values, options", [([], {}), ([1.0], {"confidence": 1.0}), ([1.0], {"resamples": 0})])
def test_bootstrap_rejects_bad_input(values, options):
    with pytest.raises(ValueError):
        bench_stats.bootstrap_ci(values, **options)


def test_paired_diffs_are_candidate_minus_baseline():
    assert bench_stats.paired_diffs([1.0, 5.0], [2.0, 3.0]) == [1.0, -2.0]


@pytest.mark.parametrize("baseline, candidate", [([1.0], [1.0, 2.0]), ([], [])])
def test_paired_diffs_reject_unpaired_samples(baseline, candidate):
    with pytest.raises(ValueError):
        bench_stats.paired_diffs(baseline, candidate)


def test_pairing_removes_drift_shared_by_both_sides():
    baseline = [10.0, 20.0, 30.0, 40.0, 50.0]
    summary = bench_stats.summarize_pairs(baseline, [value + 1 for value in baseline])
    assert summary["rounds"] == 5
    assert (summary["baseline_median"], summary["candidate_median"]) == (30.0, 31.0)
    assert summary["diff_median"] == 1.0
    assert summary["diff_ci95"] == (1.0, 1.0)
    assert summary["diff_pct"] == pytest.approx(100 / 30)


def test_percentage_is_absent_for_a_zero_baseline():
    assert bench_stats.summarize_pairs([0.0], [1.0])["diff_pct"] is None


def test_bundle_is_deterministic_and_loads_cleanly():
    with tempfile.TemporaryDirectory() as directory:
        first = ab.write_bundle(Path(directory) / "a", 500, seed=3)
        second = ab.write_bundle(Path(directory) / "b", 500, seed=3)
        other = ab.write_bundle(Path(directory) / "c", 500, seed=4)
        names = sorted(path.name for path in first.iterdir())
        assert all((first / name).read_bytes() == (second / name).read_bytes() for name in names)
        assert (first / "telemetry.csv").read_bytes() != (other / "telemetry.csv").read_bytes()
        data = review.load_bundle(first)
    assert len(data["times"]) == 500
    assert data["warnings"] == []
    assert set(data["artifacts"].values()) == {"Imported recording", "Synthetic fixture"}


def test_ceiling_uses_the_worst_round():
    assert ab.check_ceiling(10, 100, [90, 100])["passed"]
    failed = ab.check_ceiling(10, 100, [90, 101])
    assert not failed["passed"]
    assert failed["peak_bytes"] == 101


@pytest.mark.parametrize("peaks", [[], [None], [1, None]])
def test_ceiling_does_not_pass_without_a_reading(peaks):
    with pytest.raises(ab.BenchError):
        ab.check_ceiling(10, 100, peaks)


def test_committed_budget_is_measured_value_plus_headroom():
    rows, limit = ab.read_budget()
    budget = json.loads(ab.BUDGETS.read_text(encoding="utf-8"))["export_peak_rss"]
    assert rows == 1_000_000
    assert limit == int(budget["measured_bytes"] * (1 + budget["headroom"]))


def test_compare_skips_a_metric_one_side_lacks():
    sample = {"read_s": 1.0, "export_s": 2.0, "render_s": 0.1, "peak_rss_bytes": 100}
    metrics = ab.compare({"baseline": [sample | {"render_s": None}], "candidate": [sample]}, seed=0)
    assert metrics["render_s"] is None
    assert metrics["read_s"]["diff_median"] == 0.0
