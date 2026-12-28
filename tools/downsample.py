"""Export-time downsampling for the offline review page (ADR 0001).

Pure standard library. Every function takes a time array ``t`` and a value array ``v`` of the
same length and returns **indices** into them, so a reduced level always holds recorded
samples at their recorded times and never an interpolated value.

- ``t`` must be finite and strictly increasing. Anything else is rejected with ReviewError.
- A value of ``None`` or NaN is missing. Missing values and the caller's ``breaks`` (indices that
  follow a recording gap) split the series into segments. Each segment is reduced on its own, so
  no reduced line is ever drawn across a gap; ``Reduction.gaps`` says where the line must break.
- Bins are pixel columns: ``bin_count(css_width, device_pixel_ratio)``. The design point is
  1000 CSS px x DPR 2 = 2000 bins. Columns are spread over the full ``t[0]..t[-1]`` range, as a
  chart spreads them over its width, so M4 output is pixel-exact at that bin count.

Two methods:

- ``minmax_lttb``: min/max preselection (``ratio`` candidates per output point), then
  largest-triangle-three-buckets. About ``n_out`` points.
- ``m4``: first, minimum, maximum and last sample of each column. At most 4 points per column,
  and a 1 px polyline drawn from it at that column count matches the full trace.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
import math

DESIGN_CSS_WIDTH = 1000
DESIGN_DEVICE_PIXEL_RATIO = 2
MINMAX_RATIO = 4
METHODS = ("minmaxlttb", "m4")


class ReviewError(ValueError):
    """An invalid bundle or unsupported review request.

    Defined here so this module needs no other project module; vinograd_offline re-exports it.
    """


def bin_count(css_width: float, device_pixel_ratio: float = 1.0) -> int:
    """Number of bins for a chart: ceil(CSS width x devicePixelRatio), at least 1."""
    if (
        not (math.isfinite(css_width) and math.isfinite(device_pixel_ratio))
        or css_width <= 0
        or device_pixel_ratio <= 0
    ):
        raise ReviewError("chart width and devicePixelRatio must be positive")
    return max(1, math.ceil(css_width * device_pixel_ratio))


DESIGN_BINS = bin_count(DESIGN_CSS_WIDTH, DESIGN_DEVICE_PIXEL_RATIO)


@dataclass(frozen=True)
class Reduction:
    """Indices kept, in time order, and the positions in ``indices`` that start a new segment.

    ``gaps`` holds every position ``p > 0`` such that the line from ``indices[p - 1]`` to
    ``indices[p]`` would cross missing data or a recording gap and must not be drawn.
    """

    indices: list[int]
    gaps: list[int]


def is_missing(value: float | None) -> bool:
    return value is None or math.isnan(value)


def check_times(t: Sequence[float]) -> None:
    """Reject a time array that is not finite and strictly increasing."""
    try:
        finite = all(map(math.isfinite, t))
    except TypeError:
        finite = False
    if not finite or any(isinstance(stamp, bool) for stamp in t):
        position = next(
            index
            for index, stamp in enumerate(t)
            if isinstance(stamp, bool) or not isinstance(stamp, int | float) or not math.isfinite(stamp)
        )
        raise ReviewError(f"time at position {position} is not a finite number")
    if not all(a < b for a, b in pairwise(t)):
        position = next(index for index, (a, b) in enumerate(pairwise(t), 1) if not a < b)
        raise ReviewError(f"time must strictly increase (position {position})")


def segments(
    t: Sequence[float],
    v: Sequence[float | None],
    breaks: Sequence[int] = (),
    *,
    checked: bool = False,
) -> list[tuple[int, int]]:
    """Validate the series and return its gap-free runs as half-open ``(start, stop)`` ranges.

    ``breaks`` lists indices that follow a recording gap. Pass ``checked=True`` when ``t`` has
    already been through check_times, as for several channels on one timeline.
    """
    if len(t) != len(v):
        raise ReviewError("time and value arrays differ in length")
    if not checked:
        check_times(t)
    cut = set(breaks)
    runs: list[tuple[int, int]] = []
    start: int | None = None
    for index, value in enumerate(v):
        if value is None or value != value:  # missing or NaN
            if start is not None:
                runs.append((start, index))
            start = None
            continue
        if start is not None and index in cut:
            runs.append((start, index))
            start = None
        if start is None:
            start = index
    if start is not None:
        runs.append((start, len(v)))
    return runs


def column_index(t: Sequence[float], columns: int) -> list[int]:
    """Column of every time: round((time - t0) * (columns - 1) / (t[-1] - t0)), as a chart maps it."""
    if columns < 1:
        raise ReviewError("at least one column is required")
    if not t:
        return []
    t0, t1 = t[0], t[-1]
    scale = (columns - 1) / (t1 - t0) if t1 > t0 else 0.0
    return [round((stamp - t0) * scale) for stamp in t]


def _m4_segment(v: Sequence[float | None], start: int, stop: int, column_of: list[int]) -> list[int]:
    # segments() has already excluded missing values from [start, stop).
    chosen: list[int] = []
    column = column_of[start]
    first = low = high = start
    low_value = high_value = v[start]
    for index in range(start + 1, stop):
        here = column_of[index]
        value = v[index]
        if here != column:
            chosen.extend(sorted({first, low, high, index - 1}))
            column, first, low, high = here, index, index, index
            low_value = high_value = value
        elif value < low_value:  # type: ignore[operator]
            low, low_value = index, value
        elif value > high_value:  # type: ignore[operator]
            high, high_value = index, value
    chosen.extend(sorted({first, low, high, stop - 1}))
    return chosen


def _lttb(xs: list[float], ys: list[float], n_out: int) -> list[int]:
    """Largest-triangle-three-buckets over (xs, ys); returns positions, first and last kept."""
    m = len(xs)
    if n_out >= m:
        return list(range(m))
    if n_out < 3:
        return [0, m - 1][: max(n_out, 1)]
    selected = [0]
    width = (m - 2) / (n_out - 2)
    previous = 0
    for bucket in range(n_out - 2):
        start = int(bucket * width) + 1
        stop = int((bucket + 1) * width) + 1
        next_start, next_stop = stop, min(int((bucket + 2) * width) + 1, m)
        if next_start >= next_stop:
            next_start, next_stop = m - 1, m
        span = next_stop - next_start
        mean_x = sum(xs[next_start:next_stop]) / span
        mean_y = sum(ys[next_start:next_stop]) / span
        px, py = xs[previous], ys[previous]
        best, best_area = start, -1.0
        for position in range(start, stop):
            area = abs((px - mean_x) * (ys[position] - py) - (px - xs[position]) * (mean_y - py))
            if area > best_area:
                best, best_area = position, area
        selected.append(best)
        previous = best
    selected.append(m - 1)
    return selected


def _minmax_lttb_segment(
    t: Sequence[float],
    v: Sequence[float | None],
    start: int,
    stop: int,
    n_out: int,
    ratio: int,
) -> list[int]:
    # segments() has already excluded missing values from [start, stop).
    values: list[float] = list(v[start:stop])  # type: ignore[arg-type]
    count = len(values)
    if n_out >= count or count <= 2:
        return list(range(start, start + count))
    if n_out < 3:
        return [start, stop - 1][:n_out]
    # 1. Min/max preselection: equal-time buckets over the interior points.
    buckets = max(1, min(count - 2, n_out * ratio // 2))
    s0, s1 = t[start + 1], t[start + count - 2]
    width = (s1 - s0) / buckets if s1 > s0 else 0.0
    candidates = [0]
    bucket_low: dict[int, int] = {}
    bucket_high: dict[int, int] = {}
    order: list[int] = []
    for position in range(1, count - 1):
        bucket = min(buckets - 1, int((t[start + position] - s0) / width)) if width else 0
        if bucket not in bucket_low:
            bucket_low[bucket] = bucket_high[bucket] = position
            order.append(bucket)
            continue
        if values[position] < values[bucket_low[bucket]]:
            bucket_low[bucket] = position
        if values[position] > values[bucket_high[bucket]]:
            bucket_high[bucket] = position
    for bucket in order:
        candidates.extend(sorted({bucket_low[bucket], bucket_high[bucket]}))
    candidates.append(count - 1)
    if n_out >= len(candidates):
        return [start + position for position in candidates]
    # 2. LTTB over the candidates.
    xs = [t[start + position] for position in candidates]
    ys = [values[position] for position in candidates]
    return [start + candidates[position] for position in _lttb(xs, ys, n_out)]


def _assemble(parts: list[list[int]]) -> Reduction:
    indices: list[int] = []
    gaps: list[int] = []
    for part in parts:
        if indices and part:
            gaps.append(len(indices))
        indices.extend(part)
    return Reduction(indices, gaps)


def m4(
    t: Sequence[float],
    v: Sequence[float | None],
    columns: int,
    breaks: Sequence[int] = (),
    *,
    runs: list[tuple[int, int]] | None = None,
    column_of: list[int] | None = None,
) -> Reduction:
    """First, min, max and last sample per column, with columns spread over t[0]..t[-1].

    ``runs`` (from segments) and ``column_of`` (from column_index) may be passed to share that
    work between channels on one timeline.
    """
    if columns < 1:
        raise ReviewError("at least one column is required")
    runs = segments(t, v, breaks) if runs is None else runs
    if not runs:
        return Reduction([], [])
    column_of = column_index(t, columns) if column_of is None else column_of
    return _assemble([_m4_segment(v, a, b, column_of) for a, b in runs])


def minmax_lttb(
    t: Sequence[float],
    v: Sequence[float | None],
    n_out: int,
    breaks: Sequence[int] = (),
    ratio: int = MINMAX_RATIO,
    *,
    runs: list[tuple[int, int]] | None = None,
) -> Reduction:
    """MinMaxLTTB with about ``n_out`` points over the whole series.

    Each segment gets a share of ``n_out`` in proportion to its time span (at least one point,
    and every point of a segment shorter than its share). Output can therefore exceed ``n_out``
    by about one point per segment.
    """
    if n_out < 1 or ratio < 1:
        raise ReviewError("n_out and ratio must be at least 1")
    runs = segments(t, v, breaks) if runs is None else runs
    if not runs:
        return Reduction([], [])
    total = t[-1] - t[0]
    parts = []
    for a, b in runs:
        share = n_out if total <= 0 or len(runs) == 1 else math.ceil(n_out * (t[b - 1] - t[a]) / total)
        parts.append(_minmax_lttb_segment(t, v, a, b, max(1, share), ratio))
    return _assemble(parts)


def reduce(
    t: Sequence[float],
    v: Sequence[float | None],
    bins: int,
    method: str,
    multiplier: int = 1,
    breaks: Sequence[int] = (),
    *,
    runs: list[tuple[int, int]] | None = None,
    column_of: list[int] | None = None,
) -> Reduction:
    """Reduce for ``bins`` pixel columns.

    MinMaxLTTB keeps about bins x multiplier points; M4 uses bins x multiplier columns, and
    ``column_of`` must then come from column_index(t, bins * multiplier).
    """
    if method == "minmaxlttb":
        return minmax_lttb(t, v, bins * multiplier, breaks, runs=runs)
    if method == "m4":
        return m4(t, v, bins * multiplier, breaks, runs=runs, column_of=column_of)
    raise ReviewError(f"unknown downsampling method {method!r}; expected one of {', '.join(METHODS)}")
