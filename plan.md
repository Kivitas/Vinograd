# Vinograd improvement plan

## Goal and review scope

Ship a standalone offline viewer for synthetic flight logs. A fresh checkout should open a bundled example, explain what the recorded data shows, and export a reproducible report without network or device access.

This plan covers recorded flight phases, orientation and balance indicators, track maps, speed traces, and viewer adjustments. The deliverable is a read-only analysis workflow for synthetic data.

Source review based on [commit 1582c4d](https://github.com/Kivitas/Vinograd/commit/1582c4d0a7fa8f508f7a70ab96da87d26dccc5df). Findings come from source inspection. Builds, runtime behavior, and performance still need verification.

## Current findings

| Finding | Evidence | Priority |
|---|---|---|
| Offline analysis shares a CLI with simulation and device-facing features. | [README](README.md), [CLI](tools/vinograd.py), [build targets](Makefile) | P0 |
| The CLI launches recording, analysis, and reporting without checking their exit status before printing a success payload. | [CLI stages](tools/vinograd.py#L313-L330) | P0 |
| The existing canonical schema and schema checks provide a starting point for versioned log import. | [Telemetry schema](schemas/telemetry.fields.json), [schema check](Makefile#L106-L109) | P1 |
| The existing mapping workflow relies on regional data downloads and a local SQLite index. A self-contained demo needs a bundled map fixture. | [Map documentation](docs/maps.md) | P1 |
| CI places build, verification, acceptance, and benchmark work in a single job. The offline viewer can have its own fast check. | [CI workflow](.github/workflows/ci.yml) | P1 |

## P0 · Separate offline analysis and fix success reporting

- Add a dedicated offline entry point and build target. Accept local synthetic bundles and supported legacy telemetry CSVs. Exclude device links, hardware backends, and live controls from the offline package.
- Add a tiny sample bundle and put its opening and export commands first in the README. The demo should need neither map downloads nor a full multi-language build.
- In the offline workflow, check each required subprocess and its outputs. Include the failed stage and a readable diagnostic in the error. Publish exports from a temporary location only after all required files exist. Keep previous successful exports available after a failed retry.
- Verify the sample on a clean runner with network and device access disabled. Inject failures in recording, analysis, and export individually. Check the exit code, message, and contents of the output directory after each failure.

## P1 · Version the log bundle

- Use a manifest with a version, relative artifact paths, a shared time reference, and explicit units. Describe coordinate and angle conventions for fields shown by the viewer. Keep generated schema files synchronized through the existing schema check.
- Share a parser across viewing and export so both assign the same meaning to a row. Preserve the original timestamps and values. Validate finite numeric values, required columns, and supported versions. Distinguish missing data from recorded zero.
- Report files and row numbers for invalid data. Support legacy CSV through a documented compatibility path. Where old logs lack metadata, label unknown units or conventions accordingly.
- Verify import against current and legacy samples, irregular spacing, duplicate timestamps, invalid numbers, missing columns, and interruption during import. A failed import should leave no partial SQLite entry.

## P1 · Review the recorded flight from start to finish

**Where.** Add a timeline in the offline viewer and use the same parsed event data in [the report generator](tools/report.py).

- Show elapsed time, recorded state transitions, and altitude on a shared timeline. Label phase markers as recorded events and show a separate data-quality indicator for missing events or gaps.
- Selecting an event should move the chart cursor, table selection, and map position to the same recorded time. If a view has no sample at that time, indicate the gap and show the timestamp of the nearest available point.
- Provide an overview and a zoomed view around a selected event. Provide a keyboard-accessible event table so users can review a run without relying on chart colors or pointer controls.
- Verify with a synthetic recording containing an event at the first sample, multiple events at one timestamp, and a missing segment. The timeline and report should agree on event order and time.

## P1 · Show what the recording can say about balance and orientation

**Where.** Use the available recorded orientation fields from [the telemetry schema](schemas/telemetry.fields.json) in the viewer and report.

- Present orientation and angular-rate traces separately where both are recorded. Label axes, units, and sign conventions. Support a shared cursor so readers can see which changes occurred together.
- Treat heading wraparound as a display issue. Make the convention explicit and keep raw values available in the data table. Do not bridge missing segments. Show unavailable channels as unavailable.
- Keep summary language tied to observation, such as “the recorded roll angle oscillates in this interval.” Avoid inferring mechanical balance, weight distribution, or cause from the trace alone.
- Verify with synthetic examples of a steady orientation, visible oscillation, wraparound, and a missing channel. The report should describe the visible pattern consistently with the chart.

## P1 · Make offline maps interpretable

**Where.** Review [map ingestion and conventions](docs/maps.md), and add a local track view for the offline bundle.

- Bundle a small fictional map with a synthetic track. Show start and end markers, a scale, a legend, and a time-linked cursor. Include a map-free chart and table fallback when no track is present.
- Validate GeoJSON coordinate order and valid bounds. Fit the view to the recorded track. Break the line across missing segments. Display altitude separately and identify its reference where documented.
- Add pan, zoom, reset-to-track, and visibility toggles for the track and event markers. Preserve attribution and license notices for any external background data included with a bundle.
- Verify single-point tracks, empty tracks, missing coordinates, reversed coordinate order in a known fixture, and runs that straddle the antimeridian. Confirm the bundled demo loads without fetching map tiles.

## P1 · Make recorded speed easy to read

**Where.** Add speed and altitude panels using [the telemetry schema](schemas/telemetry.fields.json) and the shared offline parser.

- Use the source field's documented meaning in the label. Distinguish ground speed, airspeed, and vertical rate wherever the source provides those fields. Use an explicit unknown label where the source is ambiguous.
- Provide a unit selector for available speed readings. Treat it as a display conversion. Report a peak recorded sample with its timestamp and show the duration and sample count of the selected interval.
- Preserve visible peaks and gaps when reducing points for rendering. Use original samples for summaries, even when the chart displays fewer points.
- Verify a stationary sample, a short recorded peak, irregular sampling, missing values, and unit switching against a fixture with known values.

## P1 · Make viewer adjustments reversible

- Support playback speed, pause, single-sample stepping, a selected time window, visible channels, axis reset, and display units. Label playback multipliers separately from recorded speed.
- Apply viewing preferences in memory or in a separate local preferences file. Keep the imported recording read-only. If a report exports a selected interval or displayed units, print those settings in the report header.
- Verify that changing preferences leaves the source bundle byte-for-byte unchanged. Check that resetting the view restores defaults and that the exported interval matches the on-screen selection.

## P1 · Put offline verification in CI

- Add a dedicated job in [the CI workflow](.github/workflows/ci.yml) with a matching local target in [the Makefile](Makefile). Cover import compatibility, report failure handling, and the boundary between offline packaging and device-facing components.
- Upload the synthetic sample report as a CI artifact. Once the job is stable, require it for changes to the offline product.
- Confirm that a malformed fixture or failed exporter fails the job, and that a passing job produces the expected artifact.

## P2 · Measure before optimizing

- Extend [the benchmark](tools/benchmark.py) or add an offline benchmark target covering import time, peak memory, time to first plot, and export time at three synthetic log sizes.
- Record baseline results on the same runner. Use them to choose between streaming import and chart point reduction. Repeat the benchmark after each optimization and check that event times, visible gaps, and peak summaries still agree with the source.

## Pull request sequence

1. **Offline entry point and demo.** Add the isolated package, the local fixture, and the README quick start.
2. **Reliable import and export.** Add the manifest, compatibility parsing, explicit stage failures, and atomic report publishing.
3. **Timeline, orientation, speed, and adjustments.** Use the shared parser and verify chart, table, and report parity.
4. **Offline map.** Add the bundled map, track cursor, map-free fallback, and geographic edge cases.
5. **CI and baseline.** Require the offline check after it stabilizes and publish repeatable performance results.

## Release criteria

- A fresh checkout opens the bundled demo and exports a report using the documented offline commands.
- The demo runs with networking and device access disabled.
- The timeline, map, chart, and report agree at fixture event timestamps. Missing data stays visible across every view.
- An interrupted or failed export exits nonzero and preserves the previous completed export.
- Changing playback, units, or chart settings leaves source logs unchanged.
- CI verifies the same entry point described in the README and exposes the demo report as an artifact.
