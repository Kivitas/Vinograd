# Offline review: bundle format and compatibility

This describes what `tools/vinograd_offline.py` accepts and produces.

## Version axes

| Axis | Where | Current | Changes when |
|---|---|---|---|
| Application version | `VERSION` | 4.0.0 | Any release (SemVer) |
| Telemetry schema | `SCHEMA_VERSION`, `schemas/telemetry.fields.json` | 4.0 | A reader has to treat telemetry differently |
| Bundle format | `version` in `manifest.json` | 1 | The manifest layout changes |

The application version and the schema version are independent. The actuator
contract (`schemas/actuator.fields.json`) has its own version, and offline
bundles do not carry it.

## Compatibility matrix

| App | Reads bundle format | Reads telemetry schema | Also reads | Writes telemetry schema |
|---|---|---|---|---|
| 3.0.0 | 1 | 4.0 | Unversioned telemetry CSV | 4.0 |
| 3.1.0 | 1 | 4.0 | Unversioned telemetry CSV | 4.0 |
| 4.0.0 | 1 | 4.0, legacy 3.0 | Unversioned telemetry CSV | 4.0 |

The 4.0.0 release removes `--interlocks none` and adds safety controls. It does
not change the bundle format or the telemetry schema. It accepts a bundle that
labels `telemetry_schema` as `3.0`: that label used the same field contract, and
columns missing from older files are shown as unavailable. The compatibility
matrix is otherwise the same shape as 3.1.0 on purpose.

- A bundle that declares any other schema, or none at all, is rejected. No
  conversion tool exists.
- "Writes telemetry schema" refers to the CSV columns the simulator records.
  Nothing in the project writes a bundle `manifest.json`; bundles are assembled
  by hand, as in [`examples/offline`](../../examples/offline).
- The reader takes the schema version it accepts from the
  `schemas/telemetry.fields.json` shipped beside it.

## Input

The input is a bundle directory, the path of its `manifest.json`, or a CSV file.
Passing a CSV file directly treats it as unversioned, even inside a bundle.

| Manifest key | Required | Rule |
|---|---|---|
| `version` | yes | The integer `1` (the string `"1"` is rejected) |
| `telemetry_schema` | yes | The string `"4.0"` or the legacy label `"3.0"` |
| `telemetry` | yes | Relative path to a CSV file inside the bundle |
| `time_reference` | no | `"utc_epoch_us"` if present |
| `events`, `status`, `track` | no | Relative paths inside the bundle |
| `title`, `provenance`, `track_attribution` | no | Non-empty text if present |
| `files` | no | Object mapping relative artifact paths to 64-character SHA-256 hex digests; a malformed map or entry only leaves integrity unverified |

Unknown keys are ignored. A missing or unreadable `events`, `status` or `track`
file produces a warning, not a failure.

### Integrity map

`files` is optional. When present, the reader hashes every loaded artifact
(telemetry, events, status, track) and compares it with the listed digest:

| Status | Meaning |
|---|---|
| `verified` | Every loaded file is listed and matches its digest |
| `unverified` | No or malformed `files` map, or some loaded file is not listed with a 64-character hex digest |
| `mismatch` | A listed digest does not match the file on disk |

The result is shown in the page's integrity banner and in the "Data quality
and integrity" list. These checksums detect accidental corruption or edits
after export. They are not a signature: anyone who can change a file can also
change the map. For authenticity, exchange the digest over a channel you trust.

Telemetry CSV needs unique column names and a `timestamp_us` column whose values
strictly increase. A missing channel, or a value outside the schema bounds, is
shown as unavailable.

## Output

### View page payload

`view` embeds one JSON block (`<script type="application/json"
id="review-data">`) in a CSP-locked page and parses no files in the browser.

The layout of that block is page version 2, decided in
[ADR 0001](../adr/0001-viewer-data-pipeline.md):

| Key | Contents |
|---|---|
| `page_version` | `2` |
| `title`, `provenance`, `track_attribution`, `telemetry_schema`, `bundle_version`, `origin_us` | From the manifest |
| `records`, `start_s`, `end_s`, `gap_spans` | Record count, elapsed time span and the `[from, to]` spans of marked gaps |
| `levels` | What the page embeds, coarsest first: `{method: "m4", bins, multiplier, points}` levels (M4 keeps the first, minimum, maximum and last sample of every column, each finer level 4x the columns), then `{method: "raw"}` when every recorded sample fits the `--budget-mb` page budget (default 16 MB) |
| `timeline` | `{t, sequences, gaps}` of every record when the raw level is embedded, else `null` |
| `channels[]` | `{key, label, unit, summary, levels}`: `summary` holds `valid`, `missing`, `min`, `min_time_s`, `max`, `max_time_s`, `mean` computed from every recorded sample; each entry of `levels` is `{t, v, gaps}` (the raw level is `{v}` and shares `timeline`) |
| `quality` | Per channel: samples, missing values, sequence gaps and the longest one, timestamp regressions and duplicates, effective rate and interval jitter, all from the recorded samples |
| `integrity` | `{status, message, files: [{path, status, expected?, actual?}]}` from the manifest `files` map |
| `compare`, `comparison` | With `view --compare OTHER`: run B in the same layout (no events, status or track), aligned on elapsed time from its first sample; `comparison` holds both summaries and their differences. The budget is split between the runs |
| `notes`, `warnings`, `artifacts`, `events`, `status`, `track` | As loaded; `--strip-location` sets `track` to `null` (in both runs), the attribution to `Location stripped`, `artifacts.track` to `Removed (--strip-location)` and appends a warning |

The page is built from `tools/offline_review/src/*.ts` and `template.html` into
`tools/offline_review/viewer.html` with `node tools/build_viewer.mjs`
(esbuild is a build-time-only dev dependency; `make viewer-build`). The page
itself has no third-party runtime code and no network access. Layouts, the
saved window and deep links (`#t0=<start>&t1=<end>&c=<cursor>&ch=<keys>`) stay
in the browser; see the [user guide](user-guide.md).

The reader never writes bundles. `view` writes a standalone HTML page. `export`
writes CSV, Markdown and PDF reports stamped with the report version (1), the
application version, the telemetry schema and the bundle version. `import` stores the parsed recording in
the `offline_runs` table of a local SQLite file.

### Interchange formats (`export --format`)

`export` also writes two optional single-file formats for other tools. Both
export the whole recording and reject `--start`, `--end`, `--speed-unit` and
`--keep`; `--strip-location` works and, as always, no track is written.

- **`--format mcap`** writes an [MCAP](https://mcap.dev/spec) file with the
  standard library only: magic, Header, JSON-Schema schemas, one JSON-encoded
  channel per telemetry channel (`/vinograd/telemetry/<key>`), plus
  `/vinograd/events` and `/vinograd/status` when present, and a Data End
  record with a CRC-32 over everything from the start of the file. Message
  timestamps are the recording's `timestamp_us` in nanoseconds, or elapsed
  time in nanoseconds when the CSVs have no absolute timestamps. No chunking
  or summary index is written; readers scan the data section. Files open with
  the `mcap` Python package (tested) and are laid out for Foxglove and
  PlotJuggler. The file is deterministic: the same bundle gives identical
  bytes.
- **`--format parquet`** writes one Parquet table with `elapsed_s`,
  `timestamp_us`, `sequence` and one float64 column per channel (nulls for
  missing samples), plus `vinograd.*` metadata keys. It needs the optional
  `pyarrow` package (`pip install .[extras]` or `pip install pyarrow`); without
  it the command exits 1 with a message naming pyarrow. `events.json` and
  `status.json` content is not included in the Parquet table.

The report export is unchanged and remains the default (`--format report`).

## Performance benchmark

`tools/vinograd_offline_benchmark.py` generates synthetic presentation-only
telemetry at 10^3, 10^5 and 10^7 rows and records, per size: import (parse)
time, peak RSS (`resource`), traced Python heap peak for the parse
(`tracemalloc`), view time and page size (`html_bytes`), report export time,
and browser time to first plot when `--browser` names a Chromium binary
(Playwright). `--sizes 1000,100000` limits the run.

`--baseline earlier.json` compares elapsed times at the 10^5-row size only
and exits 1 when a stage is more than 20% slower (`--threshold`). Smaller
sizes are too noisy and the 10^7 case is informational. The `offline.yml`
nightly job runs all three sizes, uploads `offline-benchmark.json` as an
artifact, and passes `benchmarks/offline-baseline.json` when that file exists.

```sh
python3 tools/vinograd_offline_benchmark.py --sizes 1000,100000 --output build/offline-benchmark.json
```

## Schemas

The JSON files of a bundle are described by JSON Schema (draft 2020-12) files in
[`schemas/bundle/`](../../schemas/bundle): [manifest](../../schemas/bundle/manifest.schema.json),
[events](../../schemas/bundle/events.schema.json), [status](../../schemas/bundle/status.schema.json) and
[track](../../schemas/bundle/track.schema.json). They describe what the reader accepts today, no more and
no less. Telemetry is CSV and has no schema; the validator checks its rules in code.

```sh
python3 tools/validate_bundle.py path/to/bundle   # or a manifest.json, or a bare CSV
make bundle-schemas                                # the example bundle and the fixture corpus
```

Each problem is printed with the file and a JSON pointer:

- `error`: the reader rejects the whole bundle. The exit status is 1.
- `warning`: the reader loads the bundle but drops that artifact, entry, feature or point.

Invalid channel values, sequence gaps, and duplicated or reordered entries are not reported.

The track profile is a GeoJSON `FeatureCollection` of `LineString` or `Point` features. Positions are
`[longitude, latitude, altitude?]`; altitude may be absent or `null`. Timestamps are in
`properties.timestamps_us` (one per position), or `properties.timestamp_us` for a `Point`.

`format` is annotation-only and is not used: timestamps are checked as integers or digit strings in the
range of an unsigned 64-bit integer.

### Using another JSON Schema validator

The schema files alone are not the whole contract. `tools/validate_bundle.py` also checks:

- artifact paths resolve to a file inside the bundle;
- the telemetry CSV rules above;
- `coordinates` and `timestamps_us` have the same length, and timestamps increase along a `LineString`
  (counting restarts after a dropped point);
- `x-integerLiteral`: `1.0` is not accepted where an integer is wanted;
- `x-numericString`: a coordinate given as a string must be finite and within the numeric bounds.

It also treats `NaN` and `Infinity`, which Python's parser accepts, as not being numbers. The patterns
are written for Python's `re`; under ECMA-262, `\s` and `\d` match slightly different characters.

### Candidate tightenings

The reader, and therefore the schemas, accept the following. Changing any of them changes what loads.

- Longitude, latitude and altitude may be strings in any Python `float` syntax (`" 1_0.5 "`).
- Unknown keys are ignored everywhere, so a misspelled `note` or `title` passes silently.
- `events`, `status` and `track` in the manifest may hold any value; a bad one only drops the artifact.
- A `LineString` with empty `coordinates` and `timestamps_us` is dropped without a warning.
- Position elements after the third are ignored, and altitude has no bounds.
- A `Point` with `timestamps_us` ignores `timestamp_us`.
- Timestamp strings may have any number of leading zeros.
- Event and status timestamps may fall outside the recording.
