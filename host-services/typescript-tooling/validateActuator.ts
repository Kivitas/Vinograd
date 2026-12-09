/**
 * validateActuator.ts - independent TypeScript check of the actuator stream.
 *
 * Mirrors the Rust guard's rules (bounds, rate limits, disarmed/abort
 * consistency) as a second implementation on purpose: two independent
 * checkers disagreeing is a signal that the contract is ambiguous.
 *
 * Usage: node dist/validateActuator.js <actuator.csv> [--strict]
 * Exit: 0 ok, 1 violation, 2 usage/IO.
 */
import * as fs from "fs";
import { FIELD_COUNT, FLOAT_BOUNDS, HEADER, INT_BOUNDS, SCHEMA_VERSION } from "./actuatorFields";

const MAX_THROTTLE_RATE = 200; // %/s
const MAX_SERVO_RATE = 120; // deg/s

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
  let errors = 0;
  let firstError: string | null = headerOk ? null : "header_mismatch";
  let prev: number[] | null = null;

  for (let i = 1; i < lines.length; i++) {
    if (!lines[i].trim()) continue;
    rows++;
    const f = lines[i].split(",");
    if (f.length !== FIELD_COUNT) {
      errors++;
      firstError ??= `line${i + 1}:field_count`;
      continue;
    }
    let ok = true;
    for (const [name, [idx, lo, hi]] of Object.entries(FLOAT_BOUNDS)) {
      const v = Number(f[idx]);
      if (!Number.isFinite(v) || v < lo || v > hi) {
        errors++;
        firstError ??= `line${i + 1}:${name}`;
        ok = false;
        break;
      }
    }
    if (!ok) continue;
    for (const [name, [idx, lo, hi]] of Object.entries(INT_BOUNDS)) {
      const v = Number(f[idx]);
      if (!Number.isInteger(v) || v < lo || v > hi) {
        errors++;
        firstError ??= `line${i + 1}:${name}`;
        ok = false;
        break;
      }
    }
    if (!ok) continue;

    const armed = Number(f[4]);
    const abort = Number(f[5]);
    const throttle = Number(f[6]);
    const chute = Number(f[10]);
    const phase = Number(f[2]);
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
    if (abort !== 1 && armed === 0 &&
        (throttle > 0 || chute > 0 || Number(f[7]) !== 0 || Number(f[8]) !== 0 || Number(f[9]) !== 0)) {
      errors++;
      firstError ??= `line${i + 1}:motion_while_disarmed`;
      continue;
    }
    if (phase === 8 && abort !== 1) {
      errors++;
      firstError ??= `line${i + 1}:abort_phase_without_flag`;
      continue;
    }

    const cur = f.map(Number);
    if (prev) {
      const dt = (cur[0] - prev[0]) / 1e6;
      if (!(dt > 0)) {
        errors++;
        firstError ??= `line${i + 1}:timestamp_not_monotonic`;
      } else if (cur[5] === 0 && Math.abs(cur[6] - prev[6]) > MAX_THROTTLE_RATE * dt + 1e-6) {
        // Abort transitions are emergency cuts, not slew-limited motion.
        errors++;
        firstError ??= `line${i + 1}:throttle_rate_exceeded`;
      } else if (cur[5] === 0 && (
        Math.abs(cur[7] - prev[7]) > MAX_SERVO_RATE * dt + 1e-6 ||
        Math.abs(cur[8] - prev[8]) > MAX_SERVO_RATE * dt + 1e-6 ||
        Math.abs(cur[9] - prev[9]) > MAX_SERVO_RATE * dt + 1e-6
      )) {
        errors++;
        firstError ??= `line${i + 1}:servo_rate_exceeded`;
      } else if (cur[1] !== prev[1] + 1) {
        errors++;
        firstError ??= `line${i + 1}:seq_gap`;
      }
    }
    prev = cur;
  }

  console.log(JSON.stringify({
    stream: "actuator", schema_version: SCHEMA_VERSION, rows, errors, first_error: firstError,
  }));
  const strict = args.includes("--strict");
  process.exit(errors > 0 && strict ? 1 : 0);
}

main();
