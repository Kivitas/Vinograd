# ADR 0001 — Offline viewer data pipeline: export-time downsampling and a size budget

- Status: Accepted. The bin-multiplier item is resolved: M4 at 1 × bins (see "Bin multiplier").
  Implemented in PR 7 (`tools/downsample.py`, `tools/vinograd_offline.py`, `viewer.html`).
- Date: 2026-12-27
- Scope: `tools/vinograd_offline.py view`, `tools/offline_review/viewer.html`. This ADR comes before
  the viewer is split into TypeScript modules (PR 6), so that the split is built around the data
  pipeline it needs.
- Evidence: `tools/viewer_spike.py` (re-run it with `python3 tools/viewer_spike.py --output build/viewer-spike`)

## Context

`review.html` is one self-contained file opened over `file://`. Today the generator embeds every
sample of all ten reviewed channels as one JSON block. In the browser the page parses that block,
then draws each chart with its own min/max bucketing, one bucket per pixel column (M4-style:
first, min, max and last point per column). Nothing is reduced at export time.

The plan review (critique E10, E12 and §5 Viewer) asked three questions before modularization:

1. What is the time to first draw at 10^6 rows? If it is over about 2 s, the modular design must
   include export-time reduction (a pyramid) from the start.
2. Is export-time downsampling needed? If so, use MinMaxLTTB with bins = chart width ×
   devicePixelRatio, not "one point per pixel column".
3. What is the HTML size budget? The suggestion was a demo page of 2 MB or less.

## Measurements

Setup:

- Synthetic bundles from `tools/viewer_spike.py`: all ten reviewed channels as sine waves plus
  Gaussian noise at 4 decimals, 100 Hz, five events, no track and no coordinates. A single spike
  is added to `altitude_m`.
- Each page is built with the production `render_view`, in a fresh process. Peak RSS is VmHWM.
- Chromium 159.0.8154.112 headless, launched through Node Playwright. Pages are opened over
  `file://` with a viewport of 1280×900 CSS px and deviceScaleFactor 1. Each figure is the median
  of 3 runs.
- Hardware: a shared container with 4 vCPUs. Treat the numbers as relative.

Column definitions:

- **First plot** is the `offline-first-plot` performance mark. The script sets it after the
  initial `refresh()` has drawn every chart canvas. The time is measured from navigation start.
- **First frame** is `offline-first-frame`, set two `requestAnimationFrame` calls later, after the
  first frame is presented.
- **Redraw** is the synchronous cost of a full re-layout and redraw: the Reset view button, which
  is the same work as a zoom or a resize.
- Rows marked "→ MinMaxLTTB 2000" are an export-time reduction. The spike reduces each channel to
  2000 points (1000 CSS px × DPR 2). It then takes the **union of rows** across channels, so the
  current viewer can load the result unchanged.

| Case | Rows in page | Generate (s) | Peak RSS (MB) | HTML (MB) | First plot (ms) | First frame (ms) | Redraw (ms) | JS heap (MB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| raw 1,000 | 1,000 | 0.02 | 23 | 0.16 | 70 | 102 | 17 | 2 |
| raw 100,000 | 100,000 | 1.31 | 145 | 12.44 | 365 | 441 | 61 | 34 |
| 100,000 → MinMaxLTTB 2000 | 18,071 | 0.21 | 44 | 2.27 | 168 | 229 | 35 | 7 |
| raw 1,000,000 | 1,000,000 | 13.79 | 1,259 | 126.03 | 2,122 | 2,557 | 378 | 162 |
| 1,000,000 → MinMaxLTTB 2000 | 19,759 | 0.24 | 46 | 2.50 | 197 | 255 | 36 | 8 |

The reduction step itself is pure Python in the spike. It takes 0.7 s for 10^5 rows and 4.0 s for
10^6 rows (10 channels). Results are written to `build/viewer-spike/results.json`.

Embedded size: the shared-row layout costs about 125 bytes per row for ten channels. If each
channel stored its own `t` and `v` arrays at 2000 points, all ten channels would take **309 KB**
(10^5 source rows) or **329 KB** (10^6). The union layout above takes 2.27 MB and 2.50 MB.

Fidelity: the table below gives line-pixel mismatch against the full-resolution trace. The
metric is the symmetric difference of covered pixels per column, divided by the reference
pixels, on a 200 px tall raster. These are 10^6-row figures, with 10^5 in parentheses.

| Method (points per channel) | `altitude_m` @ 2000 device px | `altitude_m` @ 1000 CSS px | `gyro_z` @ 2000 px | `mass_kg` @ 2000 px |
| --- | ---: | ---: | ---: | ---: |
| Stride decimation (2000) | 53.7% (45.7%) | 50.8% (43.4%) | — | — |
| MinMaxLTTB, n_out = 2000 (1 × bins) | 19.5% (16.6%) | 7.6% (7.3%) | 29.7% (30.4%) | 21.7% (21.0%) |
| MinMaxLTTB, n_out = 4000 (2 × bins) | 8.0% (8.8%) | — | 10.5% (12.7%) | 8.2% (9.2%) |
| MinMaxLTTB, n_out = 8000 (4 × bins) | 4.8% (4.6%) | — | 8.0% (8.0%) | 5.8% (5.2%) |
| M4 at 2000 columns (≈ 7,800–8,000) | 0.0% | 1.1% (1.3%) | — | — |

The 1.1% figure for M4 at CSS width is an artefact of the metric's column rounding. It does not
mean M4 loses pixels. In every reduced case the global maximum (the `altitude_m` spike) was kept.

What the numbers say:

1. **Raw embedding does not scale.** At 10^6 rows the page is 126 MB and first plot is 2.1 s
   (2.6 s to the first frame), which is over the ~2 s threshold. Every zoom or resize then costs
   about 0.4 s of main-thread work. Generation takes 13.8 s and 1.26 GB of RSS, because the
   importer holds every sample as a Python object. At 10^7 rows that extrapolates to about 12 GB
   RSS and a page of more than 1.2 GB, which is past V8's maximum string length. 10^7 is not
   possible with the current pipeline.
2. **Raw embedding is already over budget at 10^5 rows.** That page is 12.4 MB.
3. **An export-time reduction makes first draw independent of recording length.** The reduced
   pages take about 170–200 ms to first plot and about 40 ms to redraw, whether the source had 10^5 or
   10^6 rows. Web workers are not needed for first draw.
4. **Each channel needs its own arrays.** A shared-row union makes ten channels × 2000 points
   into about 20k rows × 10 values. That is 2.5 MB and over the 2 MB budget. Separate arrays per
   channel take 0.33 MB.
5. **MinMaxLTTB at one point per bin loses detail on noisy channels.** Measured at its own bin
   width, it differs from the full-resolution trace on 17–30% of line pixels. At 2 × bins the
   difference falls to 8–11%. M4 is exact, but uses 4 points per bin. That fits the budget with
   per-channel arrays: about 1.3 MB for ten channels at 2000 columns, which leaves little room for
   more than one level.

## Decision

1. **Downsampling is needed at export time.** The browser must not receive raw samples above a
   threshold, and the generator decides which data the page receives. This is the export-time
   pyramid from E12. The in-browser per-column bucketing stays, and it now runs on data that is
   already reduced.
2. **Algorithm and bins.** E10 recommends **MinMaxLTTB** (min/max preselection, ratio 4, then
   LTTB). Its acceptance test failed at 1 × and 2 × bins, so, as planned below, each level is
   reduced with **M4 at 1 × bins** (see "Bin multiplier"). MinMaxLTTB stays in
   `tools/downsample.py` for comparison. The bin count is `ceil(chart CSS width × devicePixelRatio)`.
   The design point is 1000 CSS px × DPR 2 = **2000 bins**. Today the widest chart is 652 CSS px
   in a 1280 px viewport, and about 800 px at the layout's 1460 px maximum. The viewer chooses the level
   from `canvas width × devicePixelRatio` whenever it resizes or zooms. The levels are a full-range
   level plus finer levels (×4 per step), so a zoomed view still has about one point per device
   pixel. The browser never downsamples from raw data.
3. **Layout.** Each channel stores its own `{t: [...], v: [...]}` arrays at each level, and gaps
   are stored explicitly. Gaps are no longer derived from `seq`: the reduced rows are not
   contiguous, so `seq` would mark a gap at every dropped row.
4. **Level 0 (raw) is optional.** It is embedded only if the whole page then stays within budget.
   Otherwise the page carries only reduced levels.
5. **Size budgets.**
   - The demo `review.html` must be 2 MB or less. `test_demo_page_fits_size_budget` enforces this
     in `make offline-test`.
   - Generated pages for real recordings must be 16 MB or less. That fits 10^5 rows raw; above
     that, a page carries reduced levels only.
6. **CSP.** These data decisions do not affect the CSP. Data goes in a
   `<script type="application/json">` block, and that block is not hashed. The executable script
   and the style are hashed after the page is assembled, and the policy is the first element in
   `<head>`. See `render_view` in `tools/vinograd_offline.py`.

### Bin multiplier (resolved in PR 7)

E10's acceptance rule is a measured pixel error, not a judgement call. MinMaxLTTB at 1 × bins
does not reach the ≤ 5% figure that E10 uses as its reference point (min/max 5.6%, M4 0%) on noisy
channels. The first PR that builds levels must add a pixel-mismatch acceptance test using the
metric above.

If that test fails at 1 × bins, the default action is to raise `n_out` to 2 × bins. The cost is
about 0.66 MB for ten channels per level. If 2 × bins is still not enough, use M4 at 1 × bins: it
has zero error and costs about 1.3 MB per level. Changing the algorithm is a one-line choice and
does not change this ADR's structure.

**Result.** `tests/test_downsample.py::PixelMismatchAcceptanceTest` applies that rule on every
`make py-test`. It uses the spike's channels at 10^5 rows, 2000 columns, a 200 px raster and the
metric above (one covered span per column), with `tools/downsample.py` as the implementation.
The test fails if `PAGE_METHOD` / `PAGE_MULTIPLIER` in `tools/vinograd_offline.py` is not the first
candidate within 5%.

| Method at 2000 columns | `altitude_m` | `gyro_z` | `mass_kg` | Points per channel |
| --- | ---: | ---: | ---: | ---: |
| MinMaxLTTB, 1 × bins | 17.6% | 30.4% | 20.9% | 2,000 |
| MinMaxLTTB, 2 × bins | 7.3% | 12.5% | 9.3% | 4,000 |
| **M4, 1 × bins (chosen)** | **0.0%** | **0.0%** | **0.0%** | ≈ 7,830 |

The MinMaxLTTB preselection here uses equal-time buckets instead of the spike's equal-count
buckets. The figures are within 1.5 points of the spike's. At 1 × bins MinMaxLTTB also
dropped the global maximum of `gyro_z`.

**Chosen: M4, 1 × bins** (`PAGE_METHOD = "m4"`, `PAGE_MULTIPLIER = 1`). The columns are spread over
the whole recording, `round((t - t0) × (bins - 1) / duration)`, the same mapping the raster uses.
So a level is pixel-exact at its own column count and keeps every column's extremes.

## Implementation (PR 7)

- **`tools/downsample.py`** is standard library only. It returns indices, so a level holds only
  recorded samples at their recorded times. Time must be finite and strictly increasing, or it
  raises `ReviewError`. A missing or NaN value, or a caller-supplied break (a `seq`
  discontinuity), ends a segment. Each segment is reduced on its own, and `gaps` lists where the
  line must break, so no line crosses a gap. If n ≤ n_out, every point is returned. A single point
  and an all-equal series come back as they are.
- **Page data** (`page_version` 2, `build_view` in `tools/vinograd_offline.py`):
  - `levels` describes each level, coarsest first: `{method, bins, points}`.
  - Every channel has `levels[k] = {t, v, gaps}` and a `summary`.
  - Reduced levels use 2000, 8000, 32000 … columns (× 4 per step). A level is built only while it
    would hold fewer points than the raw series.
  - Level `raw` is `{v}` only. It shares `timeline = {t, sequences, gaps}`, so ten channels do not
    repeat the time array. `timeline` is `null` when raw is not embedded.
  - `gap_spans` lists every `seq` gap as `[t_before, t_after]`, for shading.
- **Budget** (`view --budget-mb`, default 16; MB = 10^6 bytes). The page always carries the
  coarsest reduced level. Raw is then added if the whole page stays within budget. If raw does not
  fit, finer levels are added while they fit. A page whose coarsest level alone is over budget is
  still written, and it says so in a note. The demo page is 53 KB, raw only, and
  `test_demo_page_fits_size_budget` enforces the 2 MB limit.
- **Summaries** (valid, missing, min, max, mean, and the min and max times) come from `summarize()`
  over raw samples, the same function `export` uses. The viewer shows them in a new "Recording
  summary" table, and uses them for the chart text and y range of the full recording.
  - For a zoomed window with raw embedded, the viewer computes exact values from the raw samples.
  - Without raw, the zoomed figures are labelled as kept samples of the reduced level, which are
    approximate.
  - E11 test: `SummaryFromRawTest` builds a series whose maximum MinMaxLTTB drops. It asserts that
    the level's maximum differs from the raw maximum and that `summary.max` equals it.
- **Viewer level choice**: the coarsest level with `bins × (window / duration) ≥ canvas CSS width
  × min(devicePixelRatio, 2)`, otherwise the finest. Each chart says which level it is drawn from.
- **Nearest-sample table** shows the finest embedded level. With raw embedded, that is the
  recorded sample, its sequence and its timestamp. Without raw, the caption says the values are
  the nearest kept samples of that level, and each value shows its time.
- **CSP** is unchanged. The data stays in the unhashed JSON block, the hashed script and style are
  hashed after assembly, and the template still has no inline handlers or styles.

Measured after PR 7. Same container, Chromium headless, 1280×900, DPR 1, `file://`, median of 3.
Page-build time excludes CSV import.

| Case | HTML before → after | Levels in page | Build (s) | First plot before → after (ms) | Redraw before → after (ms) |
| --- | ---: | --- | ---: | ---: | ---: |
| demo (7 rows) | 45 KB → 53 KB | raw | < 0.1 | 69 → 72 | 7 → 8 |
| 100,000 rows | 12.44 MB → 11.16 MB | M4 2000 + raw | 1.2 | 553 → 375 | 74 → 34 |
| 1,000,000 rows | 126 MB → 6.58 MB | M4 2000 + M4 8000 | 7–11 | 2,122 (spike) → 359 | 378 (spike) → 35 |

At 10^6 rows the M4 32000 level (about 21 MB more) does not fit in 16 MB. A window narrower than
about a quarter of the recording is therefore drawn from M4 8000, at fewer columns than device
pixels. `tests/test_downsample.py::LargePageTest` builds a 10^6-row page in memory (ten channels,
a sequence gap and missing runs). It asserts that the page is within 16 MB, that every kept point
is a recorded sample, and that no line crosses a gap. When Node Playwright is available, it also
checks that the page draws every visible chart before and after zooming, with no CSP violations.

## Consequences

- **The modularization starts with the pyramid.** The TypeScript split must start with a data
  module that selects a level from width × DPR and the visible time window. Drawing code consumes
  `{t, v}` arrays per channel. Charts must not rely on one shared `times` array.
- **Summaries must come from raw data.** Summaries (min, max, mean, valid/missing counts) are
  computed in Python from the raw samples and embedded with the page, because a reduced level
  cannot reproduce them exactly. This puts E11 into practice: a test must show that a maximum
  which reduction drops still appears in the summary.
- **The nearest-sample table** must say which level it shows, or show a raw window embedded
  around each event. PR 7 does the former. The bundle stays the source of truth, and `export` keeps reading raw samples.
- **The importer must stop holding all samples as Python objects** before it can go past about
  10^6 rows. This is still open after PR 7: importing 10^6 rows takes 8–11 s and about 0.8 GB peak
  RSS, and building the page adds 7–11 s. 1.26 GB at 10^6 rows means it should stream into `array('d')` columns, or reduce in
  one pass while reading. 10^7 rows is out of scope until then.
- **Benchmarks.** `make offline-bench` and the spike gate on first draw and page size, not on
  wall-clock regressions between runs (E12). First draw for reduced pages should stay roughly
  constant (about 200 ms here) at any recording length.
- **Browser support for the measurements.** Only Chromium was measured. Firefox and Safari have
  not been measured, and that should be recorded in the browser-support statement.
