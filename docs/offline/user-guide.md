# Offline review tool: user guide

`tools/vinograd_offline.py` reviews a recorded telemetry run on your own machine. It has no device access and no network access. It can write a standalone HTML viewer, publish reports (JSON, CSV, Markdown, PDF), and save a completed recording into SQLite.

This guide covers the day-to-day commands. For the on-disk input format, see [bundle-format.md](bundle-format.md) and the JSON Schemas in [`schemas/bundle/`](../../schemas/bundle/) and [`schemas/report.schema.json`](../../schemas/report.schema.json). Every command below was checked against the `--help` output of the tool in this repository.

All commands are run from the repository root. The examples use the synthetic bundle in [`examples/offline`](../../examples/offline).

## 1. Installing

- **Python 3.11 or newer.** `pyproject.toml` sets `requires-python = ">=3.11"`. The tool has no runtime dependencies (`dependencies = []`); the standard library is enough.
- **A browser,** to open the HTML viewer. The page runs from local files.
- **Development tools (optional),** for the tests and lint: `pip install -r requirements-dev.txt`. This installs pytest, pytest-cov, hypothesis, ruff and mypy.
- **Node Playwright (optional),** for the browser tests, including the [accessibility checks](#keyboard-and-accessibility).
- **Python Playwright (optional),** only for the browser timing in `tools/vinograd_offline_benchmark.py`. It needs the Python `playwright` package and a local Chromium executable, which you pass with `--browser`. Without the package the benchmark stops with `--browser requires the Python playwright package`. The tool itself needs neither package.

Check the installation:

```bash
python3 tools/vinograd_offline.py --help
```

## 2. Inputs

Every subcommand takes one positional `input`:

- a **bundle directory** (the directory that holds `manifest.json`),
- a **`manifest.json`** file, or
- a **legacy telemetry-only CSV** file.

The bundle layout, required fields and version rules are in [bundle-format.md](bundle-format.md). A bundle labelled `telemetry_schema: "3.0"` is a legacy label and still opens; columns missing from older files are shown as unavailable. To check an input before you use it, see [Validating a bundle](#6-validating-a-bundle).

## 3. `view`: standalone HTML viewer

```bash
python3 tools/vinograd_offline.py view examples/offline --output build/offline-demo/review.html
python3 tools/vinograd_offline.py view examples/offline --output build/offline-demo/review.html --budget-mb 4
```

Options (from `view --help`):

| Option | Meaning |
|---|---|
| `input` | bundle directory, `manifest.json` or legacy CSV |
| `--output OUTPUT` | required; the HTML file to write |
| `--compare INPUT` | a second recording (same forms as `input`), drawn dashed over the first. See [Comparing two runs](#comparing-two-runs). |
| `--budget-mb BUDGET_MB` | largest page to write, in MB (10^6 bytes). Raw samples are embedded only if they fit. Default `16.0`. Must be a finite number above zero. |
| `--strip-location` | remove the recorded track (and its attribution) from the page, and from the `--compare` run, before writing it. The map is then hidden. |

Open the written file directly in a browser. The command prints a JSON summary with `page_bytes`, `budget_bytes`, `raw_embedded` and the `levels` in the page.

A banner under the title states the bundle's integrity: **Integrity verified** when every loaded file matches the SHA-256 in the manifest `files` map, **Integrity mismatch** when one does not, and **Unverified bundle** when there is no map or a file is not listed ([bundle-format.md](bundle-format.md)).

### Search and links

**Jump to event or time** moves the cursor to the first event or status message whose text contains what you type, or to an elapsed time written as `t=12.5`. **Copy link to this view** copies the page address with the current [deep link](#deep-links); where the clipboard is unavailable the link is shown in a text box to copy by hand.

Each chart also has a **Data table** (collapsed) with at most 250 rows of the level it is drawn from in the current window; its column headers sort by elapsed time or value.

### Saved layouts

A layout is the set of shown charts, their order, the time window, the vertical speed unit and the map layers. Choose charts under **Visible channels** and reorder them with the **↑** and **↓** buttons on each chart. **Reset view** restores the default charts and order.

**Export layout** downloads `vinograd-layout.json`. **Import layout** reads such a file back; you can also drop the file anywhere on the page:

```json
{
  "format": "vinograd-layout",
  "version": 1,
  "channels": [{"key": "altitude_m", "shown": true}, {"key": "roll_deg", "shown": false}],
  "window": {"start_s": 0, "end_s": 4},
  "speed_unit": "m/s",
  "map": {"track": true, "events": true}
}
```

`speed_unit` (`"m/s"` or `"km/h"`) and `map` are optional.

The file is checked strictly. Another `version`, a missing or unknown field, a repeated channel, a window that ends before it starts, or a file over 64 KiB is refused with a message on the page, and nothing changes. Channels the recording does not have are reported and skipped. A window is clipped to the recording; if it lies wholly outside, the full recording is shown.

The page also keeps the last layout in the browser's `localStorage` and restores it next time. The time window is restored only for the recording it was chosen on. Browsers may block storage for local files; the page then works the same without it. Browsers can share this storage between local pages, so another review page may see your chart choice.

### Deep links

The page keeps the time window, cursor and shown channels in the address bar, without adding history entries:

```text
review.html#t0=0.5&t1=3.5&c=1.5&ch=altitude_m,roll_deg
```

`t0`, `t1` and `c` are elapsed seconds; `ch` is a comma-separated list of channel keys. Opening such a link restores that view, over any stored layout. Times are clipped to the recording, `t0` and `t1` apply only as a pair, and unknown keys and anything that is not a number are ignored. Nothing else in the URL is read.

### Data quality

The **Data quality and integrity** section first lists marked gaps, sequence gaps, import warnings, the state of each artifact and each file checksum, with a **Jump to** button where there is a time to go to. Its table is computed by the generator from every raw sample, whatever the page's downsampling level:

| Column | Meaning |
|---|---|
| Samples | records where the channel has a usable value |
| Missing or NaN | records where it is blank, not finite or outside the schema bounds |
| Sequence gaps | neighbouring records whose `seq` numbers are not consecutive |
| Longest gap | the gap spanning the most time, and the sequence numbers skipped |
| Timestamp regressions / duplicates | timestamps that go backwards or repeat. The importer refuses such files, so a loaded recording shows `0 / 0`. |
| Effective rate | (samples − 1) divided by the time from the first to the last usable sample |
| Interval jitter | standard deviation of the intervals between consecutive usable samples, gaps included |

Sequence and timestamp figures belong to whole records, so they are the same for every channel. Each problem is a link: it shows the channel, zooms to the problem and moves the cursor there.

### Comparing two runs

```bash
python3 tools/vinograd_offline.py view examples/offline --compare tests/fixtures/bundles/telemetry-only \
    --output build/offline-demo/compare.html
```

The two runs are aligned on elapsed time from their own first sample. Each chart draws run A solid and run B dashed, the **Run comparison** table gives each channel's differences (B minus A) over the full recordings, and the data quality table lists both runs. Events, status messages, the map, gap hatching, the recording summary and the report settings show run A only.

Both runs are downsampled in the same way. The page budget, less the viewer itself, is split equally between them, so a run can lose its raw samples in a comparison although it would keep them alone.

### Keyboard and accessibility

The page is built to meet WCAG 2.2 level AA. It follows the system light or dark setting, forced colours (high contrast) and reduced motion. With reduced motion, playback moves the cursor twice a second. A polite live region reads the cursor sample and the selected window, at most once every 1.5 seconds (every 5 seconds during playback).

The first Tab stop is a link that skips to the timeline. Every control works from the keyboard, and the page lists these keys under **Keyboard help**:

| Where | Keys |
|---|---|
| Timeline slider and any chart | Left / Right: previous / next sample. Page Up / Page Down: a tenth of the window forward / back. Home / End: window edges. |
| Timeline slider and any chart | Shift+Left / Shift+Right: move the time window. `+` / `-`: zoom the window in / out. `0`: full recording. |
| Map | Arrow keys: pan. `+` / `-`: zoom. `0`: fit the track. |
| Nothing focused | Left / Right: previous / next sample; with Shift, ten samples. Home / End: window edges. |
| Search field | Escape leaves it. |

The **Zoom in**, **Zoom out**, **Earlier** and **Later** buttons do the same for the time window with a pointer. The text alternative for each chart is its range line and value, with the **Recording summary** and **Nearest telemetry sample** tables.

The automated checks are in `tests/test_offline_accessibility.py`. They run [axe-core](../../tools/offline_review/vendor/README.md) (vendored, used only by the test) and a keyboard-only walkthrough in Chromium on the demo page, on a page of 100,000 rows and on a comparison page:

```bash
python3 -m pytest tests/test_offline_accessibility.py
```

The browser test needs Node.js and the Node `playwright` package with its Chromium, and is skipped without them. Automated checks do not replace testing with a screen reader.

### Downsampling levels

Long recordings are stored at several reduced resolutions, so the page stays small and the charts still show peaks and gaps. The method is M4 (the first, minimum, maximum and last sample of each pixel column), chosen in [ADR 0001](../adr/0001-viewer-data-pipeline.md) because it is exact at its own column count.

- The reduced levels have **2000, 8000, 32000 … columns**, each step four times the last (ADR 0001).
- The page always carries the coarsest reduced level. The raw samples (level `raw`) are added only if the whole page stays within `--budget-mb`. If raw does not fit, finer reduced levels are added while they fit.
- At view time the viewer picks, for each chart, the **coarsest level that still gives at least one column per device pixel**. The width used is the chart's CSS width multiplied by `min(devicePixelRatio, 2)`. The choice is recalculated when the window is resized or zoomed.
- **Each chart says which level it is drawn from.** The label reads `raw samples` or `<METHOD> <columns> columns`, for example `M4 2000 columns`.
- The **recording summary** (valid, missing, min, max, mean and their times) is always computed from the raw samples, not from a downsampled level.
- If a page is over budget even at its coarsest level, it is still written, and a note on the page says so.

If the page is larger than the budget but still valid, you will see a note such as `This page is N MB, over the B MB budget.` Raise `--budget-mb` to embed more detail.

## 4. `export`: reports

```bash
python3 tools/vinograd_offline.py export examples/offline --output build/offline-demo/report
python3 tools/vinograd_offline.py export examples/offline --output build/offline-demo/selection \
    --start 0.5 --end 3.5 --speed-unit km/h
```

Options (from `export --help`):

| Option | Meaning |
|---|---|
| `input` | bundle directory, `manifest.json` or legacy CSV |
| `--output OUTPUT` | required; a new directory name, or a previous Vinograd export (see below) |
| `--start START` | start of the analysis window, in elapsed seconds |
| `--end END` | end of the analysis window, in elapsed seconds |
| `--speed-unit {m/s,km/h}` | unit for the vertical speed channel. Default `m/s`. |
| `--keep KEEP` | number of export generations to keep, including the new one. Default `3`. Must be at least 1. |

### What is written

Each export writes four files into the output directory:

- `report.json`: the machine-readable report, validated against [`schemas/report.schema.json`](../../schemas/report.schema.json),
- `report.csv`, `report.md` and `report.pdf`: rendered from that same report object.

The tool builds the report once and renders the other formats from it. The command prints a JSON line with the output path and any warnings.

### Window times

`--start` and `--end` are **elapsed seconds from the first telemetry sample**, not absolute timestamps. The window must lie within the recording. Otherwise the command fails with `window must use elapsed seconds within the recording`. The sample bundle runs about four seconds, so `--start 0.5 --end 3.5` is valid there.

### Reproducible output and `SOURCE_DATE_EPOCH`

The same recording and options produce byte-identical files. The "generated" date (also used for the PDF metadata) never comes from the clock:

- If `SOURCE_DATE_EPOCH` is set, it is used. It must be a whole number of seconds from 1970 to year 9999. Any other value fails with `SOURCE_DATE_EPOCH must be a whole number of seconds from 1970 to year 9999`.
- If it is not set, the date is a placeholder derived from the SHA-256 of the recording. It tells recordings apart but says nothing about when anything happened, and the human formats label it that way.

```bash
SOURCE_DATE_EPOCH=1767225600 python3 tools/vinograd_offline.py export examples/offline --output build/offline-demo/report
```

### Reruns, the output link and `--keep`

`--output` is a path that always points at a completed generation:

- Use a **new** directory name, or pass the path of a **previous Vinograd export**. Passing an existing ordinary directory fails with `choose a new directory name or a previous Vinograd export`.
- Each run writes a new generation and then switches the output link to it. A failed rerun leaves the last successful report in place.
- `--keep N` removes older generations so that only the newest `N` remain.
- If the output path is a symbolic link that Vinograd did not create, the run fails with `export destination points to an unmanaged location`.

## 5. `import`: save to SQLite

```bash
python3 tools/vinograd_offline.py import examples/offline --database build/offline-demo/runs.sqlite
```

Options (from `import --help`): `input` (as above) and `--database DATABASE` (required).

- The command stores a completed local copy of the parsed recording. It prints the database path and a digest.
- The database path must not be a symbolic link (`choose a database path without a symbolic link`).
- The database must not be placed inside the recording you are importing (`choose an output outside the imported recording`).

## 6. Validating a bundle

`tools/validate_bundle.py` checks a bundle without producing any output:

```bash
python3 tools/validate_bundle.py examples/offline
python3 tools/validate_bundle.py --corpus tests/fixtures/bundles
```

From `validate_bundle.py --help`:

- `input`: bundle directory, `manifest.json` or legacy CSV.
- `--corpus`: treat the input as a fixture directory and compare each case with its `expected.json`.

The validator prints `<input>: N error(s), M warning(s)`. It exits with status `1` when it finds errors, and `0` otherwise. With `--corpus`, it exits with `1` when a case disagrees with its expected verdict, or when there are no cases.

To run both checks the way CI does:

```bash
make bundle-schemas
```

This validates `examples/offline` and the fixture corpus in `tests/fixtures/bundles`. The schema files are in [`schemas/bundle/`](../../schemas/bundle/). Telemetry CSV has no schema; the validator checks its rules in code, as [bundle-format.md](bundle-format.md) explains.

## 7. Benchmarks

Benchmarks use generated records, so they measure the tool and not your data.

| Command | What it does | Output |
|---|---|---|
| `make offline-bench` | Measures import, page generation and export on generated records. Runs `tools/vinograd_offline_benchmark.py --output build/offline-benchmark.json`. | `build/offline-benchmark.json` |
| `make bench-ab BASE=<ref>` | Paired A/B run: the git ref `<ref>` against the current working tree. Both sides read the same seeded bundles, alternating which side runs first. Each measurement runs in a fresh process. | `build/bench-ab.json` and a Markdown summary beside it |
| `make bench-ceiling` | Checks only the peak memory of the largest export in this tree, against `benchmarks/budgets.json`. | `build/bench-ceiling.json` |

Details for `make bench-ab`:

- `BASE` is optional. If it is not given, the baseline is the merge-base with `main`, or `HEAD~1` if there is no such merge-base. Pass `BASE=<ref>` to choose the baseline explicitly.
- `SIZES` (default `1000 100000 1000000` rows per bundle) and `ROUNDS` (default `5`, paired rounds per size) can be overridden on the command line.
- Timing differences never fail the run. The only gate is the memory ceiling.

Details for `make bench-ceiling`:

- It exits with status `1` and prints `export peak RSS is above the ceiling` when the peak memory of the 10^6-row export is above `max_bytes` in [`benchmarks/budgets.json`](../../benchmarks/budgets.json). Other benchmark errors exit with status `2`.

To measure first-plot time in a real browser, call the benchmark directly:

```bash
python3 tools/vinograd_offline_benchmark.py --browser /path/to/chromium --output build/offline-benchmark.json
```

## 8. Make targets

| Target | Runs |
|---|---|
| `make offline-demo` | the viewer and the export on `examples/offline`, into `build/offline-demo/` |
| `make offline-test` | the offline Python tests (`tests/test_offline*.py`) |
| `make offline-bench` | see [Benchmarks](#7-benchmarks) |
| `make bench-ab BASE=<ref>` | see [Benchmarks](#7-benchmarks) |
| `make bench-ceiling` | see [Benchmarks](#7-benchmarks) |
| `make bundle-schemas` | see [Validating a bundle](#6-validating-a-bundle) |
| `make linkcheck` | the relative-link check for the Markdown files (`tools/check_links.py`) |
| `make lint` | `ruff check .` and `mypy` (mypy is strict for the offline tools) |

## 9. Troubleshooting

Messages come in two forms.

- **Argument errors** are printed by argparse, with exit status `2`. For example, `argument --budget-mb: must be a positive number`, or `argument --keep: must be at least 1`.
- **Review errors** start with `vinograd offline: <stage>: `, where the stage is `create viewer`, `export report`, `save recording` or `import recording`. The command exits with status `1`.

| Message (after the stage prefix) | Likely cause and fix |
|---|---|
| `artifact paths must be nonempty relative paths` / `artifact path cannot be resolved` / `artifact path leaves the bundle` | A file reference in `manifest.json` is empty, missing on disk, or points outside the bundle directory. Use relative paths inside the bundle. |
| `manifest must be an object` | `manifest.json` is not a JSON object. |
| `unsupported bundle version; expected 1` | The bundle's `version` is not the one this tool reads. |
| `unsupported telemetry schema; expected 4.0 or legacy 3.0` | The bundle declares another telemetry schema. See the compatibility matrix in [bundle-format.md](bundle-format.md). |
| `unsupported time reference; expected utc_epoch_us` | The bundle's time reference is different. |
| `<file>: expected unique columns including timestamp_us` | The telemetry CSV header lacks `timestamp_us` or repeats a column. |
| `<file>:<line>: <detail>` | A telemetry CSV row is invalid. The line number tells you where. Run `validate_bundle.py` for the full list of problems. |
| `<file>: no telemetry records` | The telemetry CSV has a header but no data rows. |
| `expected an array` / `expected a GeoJSON FeatureCollection` / `expected a GeoJSON features array` | A JSON or GeoJSON artifact has the wrong top-level shape. |
| `choose an output outside the imported recording` | The output or database path is inside the recording directory. Choose another location. |
| `window must use elapsed seconds within the recording` | `--start`/`--end` are outside the recording, or `--start` is after `--end`. Times are elapsed seconds from the first sample. |
| `SOURCE_DATE_EPOCH must be a whole number of seconds from 1970 to year 9999` | Set `SOURCE_DATE_EPOCH` to an integer number of seconds, or unset it. |
| `choose a new directory name or a previous Vinograd export` | `--output` is an existing directory that Vinograd did not create. Use a new name. |
| `export destination points to an unmanaged location` | `--output` is a symbolic link that Vinograd did not create. |
| `keep at least one export generation` | `--keep` was set below 1 through the API. The CLI rejects it earlier with `must be at least 1`. |
| `choose a database path without a symbolic link` | `--database` is a symbolic link. Pass a regular file path. |
| `[Errno 2] No such file or directory: '<path>'` | The input path does not exist. Check the path. |
| `viewer template must contain an inline script and style` / `viewer template must have exactly one ... placeholder` / `viewer template has an inline ... attribute` / `the CSP meta element must be the first element in <head>` | The viewer template was altered. Restore `tools/offline_review/viewer.html` from version control. |
| `the page budget must be a positive number of megabytes` | Internal check; the CLI reports `--budget-mb` values that are not positive as `must be a positive number`. |

If a bundle is rejected and the message is not in this table, run `python3 tools/validate_bundle.py <input>`. It lists each issue on its own line.

## See also

- [bundle-format.md](bundle-format.md): input and output format, versions, compatibility.
- [`schemas/bundle/`](../../schemas/bundle/): JSON Schemas for `manifest`, `events`, `status` and `track`.
- [`schemas/report.schema.json`](../../schemas/report.schema.json): the `report.json` schema.
- [ADR 0001](../adr/0001-viewer-data-pipeline.md): the downsampling and size-budget design.
