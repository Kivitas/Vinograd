# ADR 0003 — The offline viewer stays one self-contained HTML file

- Status: Accepted
- Date: 2026-12-27

## Decision

The review page is built from TypeScript modules, but the shipped artifact is
one HTML file with all CSS and JavaScript inlined. It has no network access and
a strict content security policy.

## Reasons

- A single file can be emailed, archived or opened from `file://` with no
  install step.
- One file is easy to hash and compare for deterministic exports.
- The build step (esbuild) keeps the source modular while the output stays
  portable.

## Consequences

- The viewer cannot fetch external libraries at runtime.
- Any new feature must fit the single-file size budget (see ADR 0001).