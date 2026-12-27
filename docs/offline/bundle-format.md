# Offline review: bundle format and compatibility

This describes what `tools/vinograd_offline.py` accepts and produces.

## Version axes

| Axis | Where | Current | Changes when |
|---|---|---|---|
| Application version | `VERSION` | 3.1.0 | Any release (SemVer) |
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

- A bundle that declares any other schema, including 3.0, or none at all, is
  rejected. No conversion tool exists.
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
| `telemetry_schema` | yes | The string `"4.0"` |
| `telemetry` | yes | Relative path to a CSV file inside the bundle |
| `time_reference` | no | `"utc_epoch_us"` if present |
| `events`, `status`, `track` | no | Relative paths inside the bundle |
| `title`, `provenance`, `track_attribution` | no | Non-empty text if present |

Unknown keys are ignored. A missing or unreadable `events`, `status` or `track`
file produces a warning, not a failure.

Telemetry CSV needs unique column names and a `timestamp_us` column whose values
strictly increase. A missing channel, or a value outside the schema bounds, is
shown as unavailable.

## Output

The reader never writes bundles. `view` writes a standalone HTML page. `export`
writes CSV, Markdown and PDF reports stamped with the report version (1), the
telemetry schema and the bundle version. `import` stores the parsed recording in
the `offline_runs` table of a local SQLite file.
