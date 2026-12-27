"""Statistics for the paired offline benchmarks: medians and seeded bootstrap intervals."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import random
import statistics
from typing import TypedDict


class PairedSummary(TypedDict):
    rounds: int
    baseline_median: float
    candidate_median: float
    diff_median: float
    diff_ci95: tuple[float, float]
    diff_pct: float | None


def percentile(ordered: Sequence[float], fraction: float) -> float:
    """Linearly interpolated percentile of an ascending sequence."""
    if not ordered:
        raise ValueError("percentile of no values")
    if not 0 <= fraction <= 1:
        raise ValueError("fraction must be between 0 and 1")
    position = fraction * (len(ordered) - 1)
    below = int(position)
    above = min(below + 1, len(ordered) - 1)
    return ordered[below] + (ordered[above] - ordered[below]) * (position - below)


def bootstrap_ci(
    values: Sequence[float],
    statistic: Callable[[Sequence[float]], float] = statistics.median,
    *,
    confidence: float = 0.95,
    resamples: int = 10_000,
    seed: int = 0,
) -> tuple[float, float]:
    """Percentile bootstrap confidence interval of a statistic; the same seed gives the same interval."""
    if not values:
        raise ValueError("bootstrap of no values")
    if not 0 < confidence < 1:
        raise ValueError("confidence must be between 0 and 1")
    if resamples < 1:
        raise ValueError("at least one resample is required")
    generator = random.Random(seed)  # noqa: S311 (resampling, not security)
    estimates = sorted(statistic(generator.choices(values, k=len(values))) for _ in range(resamples))
    tail = (1 - confidence) / 2
    return percentile(estimates, tail), percentile(estimates, 1 - tail)


def paired_diffs(baseline: Sequence[float], candidate: Sequence[float]) -> list[float]:
    """Candidate minus baseline for each round; positive means the candidate used more."""
    if len(baseline) != len(candidate):
        raise ValueError("paired samples must have the same length")
    if not baseline:
        raise ValueError("no paired samples")
    return [new - old for old, new in zip(baseline, candidate, strict=True)]


def summarize_pairs(baseline: Sequence[float], candidate: Sequence[float], *, seed: int = 0) -> PairedSummary:
    """Medians of both sides and the median paired difference with its 95% bootstrap interval."""
    diffs = paired_diffs(baseline, candidate)
    before = statistics.median(baseline)
    diff = statistics.median(diffs)
    return {
        "rounds": len(diffs),
        "baseline_median": before,
        "candidate_median": statistics.median(candidate),
        "diff_median": diff,
        "diff_ci95": bootstrap_ci(diffs, seed=seed),
        "diff_pct": 100 * diff / before if before else None,
    }
