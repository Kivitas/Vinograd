/**
 * validateActuator.ts - independent TypeScript check of the actuator stream.
 *
 * Mirrors the Rust guard's rules (bounds, rate limits, disarmed/abort
 * consistency, parachute one-way deployment) as a second implementation on
 * purpose: two independent checkers disagreeing is a signal that the
 * contract is ambiguous.
 *
 * Usage: node dist/validateActuator.js <actuator.csv> [--strict]
 * Exit: 0 ok, 1 violation, 2 usage/IO.
 */
import * as fs from "fs";
import { FIELD_COUNT, FLOAT_BOUNDS, HEADER, INT_BOUNDS, SCHEMA_VERSION } from "./actuatorFields";

// Same values as HAL_ACT_MAX_THROTTLE_RATE_PCT_S / HAL_ACT_MAX_SERVO_RATE_DEG_S.
const MAX_THROTTLE_RATE = 150; // %/s
const MAX_SERVO_RATE = 90; // deg/s
const U64_MAX = 18446744073709551615n;
const DECIMAL = /^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$/;
const DIGITS = /^\d+$/;

function parseDecimal(cell: string): number {
  const text = cell.trim();
  return DECIMAL.test(text) ? Number(text) : Number.NaN;
}

function main(): void {
  const args = process.argv.slice(2);
  const path = args.find((a) => !a.startsWith("--"));
  if (!path) {
    console.error(JSON.stringify({ error: "usage: validateActuator <csv> [--strict]" }));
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
  const headerOk = (lines[0] ?? "").trim() === HEADER;
  let rows = 0;
  let errors = headerOk ? 0 : 1;
  let firstError: string | null = headerOk ? null : "header_mismatch";
  let prev: { ts: bigint; seq: bigint; values: number[] } | null = null;

  for (let i = 1; i < lines.length; i++) {
    if (!lines[i].trim()) continue;
    rows++;
    const f = lines[i].split(",");
    if (f.length !== FIELD_COUNT) {
      errors++;
      firstError ??= `line${i + 1}:field_count`;
      continue;
    }
    const tsText = f[0].trim();
    const seqText = f[1].trim();
    if (!DIGITS.test(tsText) || !DIGITS.test(seqText)) {
      errors++;
      firstError ??= `line${i + 1}:${DIGITS.test(tsText) ? "seq_not_u64" : "timestamp_not_u64"}`;
      continue;
    }
    const ts = BigInt(tsText);
    const seq = BigInt(seqText);
    if (ts > U64_MAX || seq > U64_MAX) {
      errors++;
      firstError ??= `line${i + 1}:${ts > U64_MAX ? "timestamp_not_u64" : "seq_not_u64"}`;
      continue;
    }

    let ok = true;
    for (const [name, [idx, lo, hi]] of Object.entries(FLOAT_BOUNDS)) {
      const v = parseDecimal(f[idx]);
      if (!Number.isFinite(v) || v < lo || v > hi) {
        errors++;
        firstError ??= `line${i + 1}:${name}`;
        ok = false;
        break;
      }
    }
    if (!ok) continue;
    for (const [name, [idx, lo, hi]] of Object.entries(INT_BOUNDS)) {
      const v = parseDecimal(f[idx]);
      if (!Number.isInteger(v) || v < lo || v > hi) {
        errors++;
        firstError ??= `line${i + 1}:${name}`;
        ok = false;
        break;
      }
    }
    if (!ok) continue;

    const cur = f.map((cell) => parseDecimal(cell));
    const mode = cur[3];
    const armed = cur[4];
    const abort = cur[5];
    const throttle = cur[6];
    const chute = cur[10];
    const phase = cur[2];
    if (abort === 1 && throttle > 0) {
      errors++;
      firstError ??= `line${i + 1}:abort_with_throttle`;
      continue;
    }
    if (abort === 1 && chute < 100) {
      errors++;
      firstError ??= `line${i + 1}:abort_without_recovery`;
      continue;
    }
    // Abort outranks arming: recovery may deploy while armed=0.
    if (
      abort !== 1 &&
      armed === 0 &&
      (throttle > 0 || chute > 0 || cur[7] !== 0 || cur[8] !== 0 || cur[9] !== 0)
    ) {
      errors++;
      firstError ??= `line${i + 1}:motion_while_disarmed`;
      continue;
    }
    if (phase === 8 && abort !== 1) {
      errors++;
      firstError ??= `line${i + 1}:abort_phase_without_flag`;
      continue;
    }
    if (mode === 4 && abort !== 1) {
      errors++;
      firstError ??= `line${i + 1}:abort_mode_without_flag`;
      continue;
    }

    if (prev) {
      const before: { ts: bigint; seq: bigint; values: number[] } = prev;
      if (seq !== before.seq + 1n) {
        errors++;
        firstError ??= `line${i + 1}:seq_gap`;
      }
      if (ts <= before.ts) {
        errors++;
        firstError ??= `line${i + 1}:timestamp_not_monotonic`;
      } else if (abort === 0) {
        const dt = Number(ts - before.ts) / 1e6;
        if (Math.abs(throttle - before.values[6]) > MAX_THROTTLE_RATE * dt + 1e-6) {
          errors++;
          firstError ??= `line${i + 1}:throttle_rate_exceeded`;
        }
        const servoExceeded = [7, 8, 9].some(
          (idx) => Math.abs(cur[idx] - before.values[idx]) > MAX_SERVO_RATE * dt + 1e-6,
        );
        if (servoExceeded) {
          errors++;
          firstError ??= `line${i + 1}:servo_rate_exceeded`;
        }
      }
      // Recovery deployment is one-way: once fully out, never retract.
      if (chute + 1e-9 < before.values[10] && before.values[10] >= 100) {
        errors++;
        firstError ??= `line${i + 1}:parachute_retracted_in_flight`;
      }
    }
    prev = { ts, seq, values: cur };
  }

  console.log(JSON.stringify({
    stream: "actuator", schema_version: SCHEMA_VERSION, rows, errors, first_error: firstError,
  }));
  const strict = args.includes("--strict");
  process.exit(errors > 0 && strict ? 1 : 0);
}

main();
