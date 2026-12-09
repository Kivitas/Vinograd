/**
 * gate.ts - CI-style acceptance gate over a telemetry CSV.
 *
 * Fails the pipeline when the run does not meet declared expectations:
 * minimum record count, zero invalid rows, a bounded fraction of
 * non-NOMINAL states, and no unexplained fault rows. Expectations are
 * CLI arguments so the same tool serves unit runs and 100k benchmarks.
 *
 * Usage: node dist/gate.js <csv> [--min-rows N] [--max-safe-fraction F]
 *        [--require-faults]
 */
import * as fs from "fs";
import { FIELD_COUNT, FLOAT_BOUNDS, HEADER, INT_BOUNDS } from "./fields";

function arg(args: string[], flag: string, fallback: number): number {
  const i = args.indexOf(flag);
  if (i < 0 || i + 1 >= args.length) return fallback;
  const v = Number(args[i + 1]);
  return Number.isFinite(v) ? v : fallback;
}

function main(): void {
  const args = process.argv.slice(2);
  const path = args.find((a) => !a.startsWith("--"));
  if (!path) {
    console.error(JSON.stringify({ error: "usage: gate <csv>" }));
    process.exit(2);
  }
  const minRows = arg(args, "--min-rows", 1);
  const maxSafeFraction = arg(args, "--max-safe-fraction", 1.0);
  const requireFaults = args.includes("--require-faults");

  const lines = fs.readFileSync(path, "utf-8").split(/\r?\n/);
  if ((lines[0] ?? "").trim() !== HEADER) {
    console.log(JSON.stringify({ command: "gate", ok: false, reason: "header_mismatch" }));
    process.exit(1);
  }

  let rows = 0;
  let invalid = 0;
  let nonNominal = 0;
  let faultRows = 0;

  for (const line of lines.slice(1)) {
    if (!line.trim()) continue;
    const f = line.split(",");
    if (f.length !== FIELD_COUNT) {
      invalid++;
      continue;
    }
    let ok = true;
    for (const [, [idx, lo, hi]] of Object.entries(FLOAT_BOUNDS)) {
      const v = Number(f[idx]);
      if (!Number.isFinite(v) || v < lo || v > hi) {
        ok = false;
        break;
      }
    }
    for (const [, [idx, lo, hi]] of Object.entries(INT_BOUNDS)) {
      if (ok) {
        const v = Number(f[idx]);
        if (!Number.isInteger(v) || v < lo || v > hi) ok = false;
      }
    }
    if (!ok) {
      invalid++;
      continue;
    }
    rows++;
    if (Number(f[INT_BOUNDS["sys_state"][0]]) !== 1) nonNominal++;
    if (Number(f[INT_BOUNDS["faults"][0]]) !== 0) faultRows++;
  }

  const safeFraction = rows === 0 ? 0 : nonNominal / rows;
  const reasons: string[] = [];
  if (rows < minRows) reasons.push(`rows:${rows}<${minRows}`);
  if (invalid > 0) reasons.push(`invalid:${invalid}`);
  if (safeFraction > maxSafeFraction) reasons.push(`non_nominal_fraction:${safeFraction.toFixed(4)}`);
  if (requireFaults && faultRows === 0) reasons.push("expected_fault_rows_missing");

  const ok = reasons.length === 0;
  console.log(JSON.stringify({
    command: "gate", ok, rows, invalid, non_nominal_rows: nonNominal,
    fault_rows: faultRows, non_nominal_fraction: Number(safeFraction.toFixed(6)),
    reasons,
  }));
  process.exit(ok ? 0 : 1);
}

main();
