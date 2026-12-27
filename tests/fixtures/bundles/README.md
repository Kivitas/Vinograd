# Offline reviewer fixture corpus

Every directory has an `expected.json`; `tests/test_offline_properties.py` checks all of them.
All coordinates are synthetic.

| Fixture | Verdict | What it proves |
|---|---|---|
| `current/` | ok | A snapshot of `examples/offline` (bundle version 1, telemetry schema 4.0) keeps loading. |
| `telemetry-only/` | ok | A manifest needs only telemetry; blank and absent values stay unavailable, not 0. |
| `legacy-csv/` | ok | A bare, unversioned CSV without a manifest still loads. |
| `float-edges/` | ok | `-0.0` and `1e-320` survive; `1e309`, `NaN`, `nan`, `Infinity`, `1.#INF` and a quoted `1,5` are unavailable; trailing spaces, `+1` and `.5` parse; CRLF lines load. |
| `broken-nonfinite/` | ok, with warnings | Non-finite telemetry, event and track values are dropped with a warning naming the row, entry or point. |
| `broken-missing-column/` | error | `timestamp_us` is required. |
| `broken-path-escape/` | error | A manifest cannot name a file outside its bundle, even one that exists. |
| `broken-unquoted-comma/` | error | An unquoted decimal comma is rejected, not read as two columns. |

There is no `legacy-v3/`: `load_bundle` accepts only bundle version 1 with the current
`schema_version` (4.0), so no older schema is supported. `legacy-csv/` covers the one legacy input.

## expected.json

- `verdict`: `ok` or `error`.
- `input`: path to load, relative to the fixture. Defaults to the directory.
- `error`: substring of the error message.
- `warnings`: substrings; each must appear, and every warning must match one.
- `samples`: exact parsed values per channel (`null` means unavailable).
- `track_points`: number of track points kept.

## Policy

A fixture is removed only with a schema major bump and a CHANGELOG entry.
