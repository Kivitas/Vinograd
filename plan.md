# Vinograd improvement plan

## Goal and review scope

Ship a standalone offline viewer for synthetic flight logs. A fresh checkout should open a bundled example, explain what the recorded data shows, and export a reproducible report without network or device access.

This plan covers recorded flight phases, orientation and balance indicators, track maps, simulated thrust and mass, mock subsystem status messages, speed traces, and viewer adjustments. The deliverable is a read-only analysis workflow for synthetic data. The status viewer consumes fixture files as input and has no device connection, command interface, or control loop.

Source review based on [commit 1582c4d](https://github.com/Kivitas/Vinograd/commit/1582c4d0a7fa8f508f7a70ab96da87d26dccc5df). Findings come from source inspection. Builds, runtime behavior, and performance still need verification.

## Current findings

| Finding | Evidence | Priority |
|---|---|---|
| Offline analysis shares a CLI with simulation and device-facing features. | [README](README.md), [CLI](tools/vinograd.py), [build targets](Makefile) | P0 |
| The CLI launches recording, analysis, and reporting without checking their exit status before printing a success payload. | [CLI stages](tools/vinograd.py#L313-L330) | P0 |
| The report parses its own CSV, skips many invalid values, and returns three zeroes when a metric has no usable values. Its CSV, Markdown, and PDF are written one after another. | [Summary parser](tools/report.py#L19-L54), [report writes](tools/report.py#L155-L175) | P0 |
| The SQLite recorder deliberately commits batches to preserve progress when interrupted. The offline plan needs a rule for when an imported run becomes visible as complete. | [Batch commits](tools/record_sqlite.py#L95-L124) | P0 |
| Schema v4.0 captures simulated thrust, total modeled mass, signed vertical velocity, and Mach. It lacks a dedicated fuel-module message stream, a separate fuel quantity channel, and a speed setpoint. | [Telemetry schema](schemas/telemetry.fields.json), [schema check](Makefile#L106-L109) | P1 |
| The architecture describes recorded state transitions, fault flags, and file-driven replay. These can be reviewed offline on a common timeline. | [Events and replay](docs/architecture.md#5-events-faults-and-lifecycle) | P1 |
| The existing mapping workflow relies on regional data downloads and a local SQLite index. A self-contained demo needs a bundled map fixture. | [Map documentation](docs/maps.md) | P1 |
| CI places build, verification, acceptance, and benchmark work in a single job. The offline viewer can have its own fast check. | [CI workflow](.github/workflows/ci.yml) | P1 |

## P0 · Separate offline analysis and fix success reporting

- Add a dedicated offline entry point and build target. Accept local synthetic bundles and supported legacy telemetry CSVs. Exclude device links, hardware backends, and live controls from the offline package.
- Add a tiny sample bundle and put its opening and export commands first in the README. The demo should need neither map downloads nor a full multi-language build.
- In the offline workflow, check each required subprocess and its outputs. Include the failed stage and a readable diagnostic in the error. Publish exports from a temporary location only after all required files exist. Keep previous successful exports available after a failed retry.
- Use a single publication step for each completed export. A re-export gets its own staging directory so it can never mix the previous report's files with partially written replacements.
- Verify the sample on a clean runner with network access disabled and device access denied. Inject failures in recording, analysis, and export individually, including a failure after the first export format is written. Check the exit code, message, and output directory after each failure.

## P1 · Version the log bundle

- Use a manifest with separate versions for the bundle and telemetry schema, relative artifact paths, a shared time reference, and explicit units. Record the origin of each artifact, including synthetic fixture events and any viewer-derived values. Describe coordinate and angle conventions for displayed fields. Keep generated schema files synchronized through the existing schema check.
- Define required and optional artifacts. A telemetry-only legacy file should open with clear unavailable states for optional panels. Resolve artifact paths only within the selected bundle and show which optional files were present, absent, or unreadable.
- Share a parser across viewing and export so both assign the same meaning to a row. Preserve the original timestamps and values. Validate finite numeric values, required columns, and supported versions. Distinguish missing data from recorded zero.
- Report files and row numbers for invalid data. Support legacy CSV through a documented compatibility path. Where old logs lack metadata, label unknown units or conventions accordingly.
- Use a transaction for an offline SQLite import, or stage it outside the completed-run view until all required artifacts validate. Preserve the existing recorder's batch durability for callers that rely on it. Retrying an interrupted offline import should produce one completed run.
- Verify import against current and legacy samples, irregular spacing, duplicate timestamps, invalid numbers, missing columns, and interruption after the first batch. The completed-run list should stay unchanged on failure.

## P1 · Review the recorded flight from start to finish

**Where.** Add a timeline in the offline viewer and use the same parsed event data in [the report generator](tools/report.py).

- Show elapsed time, recorded state transitions, and altitude on a shared timeline. Label phase markers as recorded events and show a separate data-quality indicator for missing events or gaps.
- Selecting an event should move the chart cursor, table selection, and map position to the same recorded time. Preserve each source timestamp. Label a nearest sample with its own timestamp and display the offset from the selected event. Where streams have no documented common time reference, show them separately.
- Use sequence and time information to distinguish missing records from irregular spacing. Keep events that share a timestamp in a stable order and show when a recording begins or ends mid-event.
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

## P1 · Review mock fuel-module communication from files

**Where.** Add an optional synthetic status fixture to the offline bundle and a status table beside the [recorded events](docs/architecture.md#5-events-faults-and-lifecycle). Keep this fixture separate from the canonical telemetry schema.

- Model an imported status history as fixture rows with a timestamp, source label, display status, and optional note. Show the last recorded observation and its age relative to the playback cursor. Use distinct states for no fixture, no observation yet, and an explicit unavailable status in the fixture.
- Preserve source order and display timestamps when messages tie or arrive out of sequence. Report duplicate and malformed entries in the import summary. Keep the timeline readable when some rows are unavailable and report how many valid entries were shown.
- Include one fixture with status changes and a gap, plus a legacy run with no status fixture. An absent entry should remain absent in the viewer and export. Keep the source label visible so a fixture status cannot be mistaken for a measurement.
- Verify that opening, seeking through, and exporting a status stream works with network and device access disabled. The offline fixture has no device protocol or outgoing messages.

## P1 · Review recorded thrust and mass

**Where.** Add a panel and report rows backed by the shared parser for [`thrust_n` and `mass_kg`](schemas/telemetry.fields.json).

- Label `thrust_n` as simulated thrust and `mass_kg` as modeled total mass. Where a recorded fuel amount is unavailable, show that explicitly. Total mass alone provides no separate fuel quantity or balance reading.
- Show the source channel and units, valid sample count, missing sample count, and the highest recorded thrust sample and timestamp for the selected interval. Keep leading and trailing gaps visible. A recorded zero and an absent sample should be distinguishable in the chart, table, Markdown, and PDF.
- Link thrust and mass charts to the same time cursor as the phase and status timelines. Display the sample times for each stream. Keep descriptions observational when changes appear near one another.
- Verify all-zero thrust, a missing thrust channel, an isolated recorded peak, and status events that fall between telemetry samples. The original sample values and timestamps should agree across every output.

## P1 · Make recorded speed easy to read

**Where.** Add speed and altitude panels using [the telemetry schema](schemas/telemetry.fields.json) and the shared offline parser.

- Label `vertical_speed_mps` as signed vertical speed with positive values upward. Label Mach as a ratio. Keep ground speed and airspeed unavailable unless they are explicitly supplied. Avoid a generic “speed” label for either current field.
- Let the reader inspect how the recorded speed trace changes across phases and data gaps by selecting a time window and stepping through original samples. Use separate plot scales for vertical speed and Mach and keep the zero line visible for signed vertical speed.
- Provide a display unit selector for vertical speed. Report the maximum and minimum signed samples with timestamps so a descending interval remains interpretable. Show the selected interval's duration, sample count, and missing-data count.
- Preserve visible peaks and gaps when reducing points for rendering. Use original samples for summaries, even when the chart displays fewer points.
- Verify a stationary sample, a short recorded peak, irregular sampling, missing values, and unit switching against a fixture with known values.

## P1 · Make viewer adjustments reversible

- Support playback speed, pause, single-sample stepping, a selected time window, visible channels, axis reset, and display units. Label playback multipliers separately from recorded speed.
- Apply viewing preferences in memory or in a separate local preferences file. Keep the imported recording read-only. If a report exports a selected interval or displayed units, print those settings in the report header.
- Verify that changing preferences leaves the source bundle byte-for-byte unchanged. Check that resetting the view restores defaults and that the exported interval matches the on-screen selection.

## P1 · Align report exports with the viewer

**Where.** Use the shared parser and summaries in [CSV, Markdown, and PDF generation](tools/report.py).

- Carry the same channel names, units, valid counts, missing counts, and selected time window into every format. Use a readable unavailable marker when statistics cannot be computed. Show the imported artifact versions and the report generator version in the report metadata.
- Distinguish import errors from optional-artifact warnings. A usable telemetry file with an absent optional map or status fixture should still export. Include the same warning text in the viewer and the human-readable reports.
- Compare normalized report content on repeat exports from the same fixture and view settings. Verify zero versus unavailable, first and last timestamps, tied events, the highest recorded sample, and truncated or missing optional artifacts.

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
3. **Timeline, orientation, speed, and adjustments.** Add synchronized views and verify chart, table, and report parity.
4. **Mock status, thrust, and mass review.** Add the optional fixture and recorded-channel panels. Verify older files, zero versus missing, and timestamp alignment.
5. **Offline map.** Add the bundled map, track cursor, map-free fallback, and geographic edge cases.
6. **CI and baseline.** Add checks alongside each preceding change, require the offline job once stable, and publish repeatable performance results.

## Release criteria

- A fresh checkout opens the bundled demo and exports a report using the documented offline commands.
- The demo runs with networking and device access disabled.
- The timeline, map, chart, and report agree at fixture event timestamps. Unaligned streams, sample gaps, and absent channels remain visible across every view.
- The offline reviewer shows mock status, simulated thrust, and total mass with provenance. A legacy bundle with telemetry alone can still be reviewed and exported.
- An interrupted import leaves no newly visible completed run. An interrupted or failed export exits nonzero and preserves the previous completed export.
- Changing playback, units, or chart settings leaves source logs unchanged.
- CI verifies the same entry point described in the README and exposes the demo report as an artifact.
