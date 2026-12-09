/**
 * validate.ts - headless telemetry checker (no UI, no dashboard).
 *
 * Third independent opinion on CSV validity, alongside the Rust guard
 * and the Java/Go readers. Bounds and column indexes come from the
 * generated fields.ts, so this cannot drift from the schema.
 *
 * Usage: node dist/validate.js <telemetry.csv>
 * Exit: 0 ok, 1 header/bounds/monotonicity failure, 2 usage/IO.
 */
import * as fs from "fs";
import { FIELD_COUNT, FLOAT_BOUNDS, HEADER, INT_BOUNDS, SCHEMA_VERSION } from "./fields";

function main(): void {
  const args = process.argv.slice(2);
  const path = args.find((a) => !a.startsWith("--"));
  if (!path) {
    console.error(JSON.stringify({ error: "usage: validate <csv> [--strict]" }));
    process.exit(2);
  }

  let text: string;
  try {
    text = fs.readFileSync(path, "utf-8");
  } catch {
    console.error(JSON.stringify({ error: "cannot_read_input" }));
    process.exit(2);
  }

  const lines = text.split(/\r?\n/);
  const header = (lines[0] ?? "").trim();
  const headerOk = header === HEADER;
  let rows = 0;
  let badRows = 0;
  let firstError: string | null = headerOk ? null : "header_mismatch";
  let prevTs = Number.NEGATIVE_INFINITY;
  let prevSeq: number | null = null;

  for (let i = 1; i < lines.length; i++) {
    const line = lines[i];
    if (!line.trim()) continue;
    rows++;
    const f = line.split(",");
    if (f.length !== FIELD_COUNT) {
      badRows++;
      firstError ??= `line${i + 1}:field_count`;
      continue;
    }
    // Bounds first: a NaN fails every comparison, so it is caught here.
    for (const [name, [idx, lo, hi]] of Object.entries(FLOAT_BOUNDS)) {
      const v = Number(f[idx]);
      if (!Number.isFinite(v) || v < lo || v > hi) {
        badRows++;
        firstError ??= `line${i + 1}:${name}`;
        break;
      }
    }
    for (const [name, [idx, lo, hi]] of Object.entries(INT_BOUNDS)) {
      const v = Number(f[idx]);
      if (!Number.isInteger(v) || v < lo || v > hi) {
        badRows++;
        firstError ??= `line${i + 1}:${name}`;
        break;
      }
    }
    const ts = Number(f[0]);
    const seq = Number(f[1]);
    if (ts <= prevTs) {
      badRows++;
      firstError ??= `line${i + 1}:timestamp_not_monotonic`;
    }
    if (prevSeq !== null && seq !== prevSeq + 1) {
      badRows++;
      firstError ??= `line${i + 1}:seq_gap`;
    }
    prevTs = ts;
    prevSeq = seq;
  }

  console.log(JSON.stringify({
    command: "ts-validate", schema_version: SCHEMA_VERSION,
    header_ok: headerOk, rows, bad_rows: badRows, first_error: firstError,
  }));
  // A validator that exits 0 on invalid data is useless in a pipeline:
  // any header problem or bad row fails the run.
  process.exit(!headerOk || badRows > 0 ? 1 : 0);
}

main();
