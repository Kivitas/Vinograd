# ADR 0002 — CSV plus manifest stays canonical; MCAP and Parquet are exports

- Status: Accepted
- Date: 2026-12-27

## Decision

The bundle on disk stays a CSV telemetry file plus a JSON manifest. MCAP and
Parquet are optional export formats produced by `vinograd_offline.py export`.

## Reasons

- CSV is human-diffable and needs no reader beyond a text editor.
- The manifest is small enough to review in a pull request.
- MCAP and Parquet need extra dependencies or viewers; making them canonical
  would force those on every user and on every test.

## Consequences

- Every language reads CSV and the manifest first.
- MCAP and Parquet exporters are optional extras (`mcap`, `pyarrow`).
- Legacy CSV without a manifest keeps loading.