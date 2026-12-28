# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [4.0.0] - 2026-12-27

See [UPGRADING.md](UPGRADING.md) for the steps.

### Removed

- **`--interlocks none` is gone.** Software interlocks are always `full`; no
  CLI flag, panel setting, scenario field or config file can disable them.
  Any script that passes `--interlocks none` now exits with code 2 and a
  tombstone message that names `docs/safety.md`. The panel no longer has the
  toggle, and a stored `"none"` loads as `"full"` with a
  `W_CFG_INTERLOCKS_COERCED` warning. **What breaks:** headless runs that
  relied on arming without the ARM switch. **Do this instead:** pass `--arm`
  (or hold the ARM switch) and use `--backend null` for simulation-only runs.
- Hardware output (serial and Linux sysfs) is no longer compiled into the
  default build. See "Changed".

### Added

- `docs/safety.md` and `docs/threat-model.md`: the control list, the
  remaining risks, and why `--interlocks none` was removed.
- Dead-man watchdog (`HAL_ACT_WATCHDOG_TIMEOUT_S` 0.25 s), hard clamp
  constants, a maximum total on-time (60 s) and a maximum hardware run
  duration (600 s), each with tests.
- `--hardware` runtime opt-in and `--ack "I have read docs/safety.md"` at an
  interactive TTY for non-null backends, independent of `--realtime`.
- `make hardware-build` / `make hardware-test`: the opt-in hardware build is
  compiled and tested in CI against a PTY and a fake sysfs tree.
- `offline view --compare`, `--strip-location` for `view` and `export`,
  export-time downsampling levels, text summaries, data tables, layouts,
  search/jump, deep links, a data-quality panel, and bundle checksum
  verification with an "Unverified" banner.
- `docs/offline/privacy.md` and `docs/offline/accessibility.md`.
- Interchange exports: `offline export --format mcap` (stdlib MCAP with JSON
  Schemas, deterministic, readable by the `mcap` package) and `--format parquet`
  (optional `pyarrow` extra; clear error when it is missing). Schemas and
  columns are documented in `docs/offline/bundle-format.md`; `[project.optional-dependencies]`
  gains an `extras` group.
- AEAD envelope: `rust-guard seal` writes format version 2
  (ChaCha20-Poly1305 from the pinned `chacha20poly1305 = "=0.10.1"` crate,
  RFC 8439 known-answer test, version byte and length in the authenticated
  data). The old AES-256-CTR + HMAC format (versions 0 and 1) stays readable
  read-only and is flagged deprecated on `open`. Key sources are documented
  in `docs/security.md`.
- `firmware-core/rust-guard/deny.toml` and CI jobs for the opt-in hardware
  build/tests (`make hardware-test`), cargo-deny, C/C++ static analysis,
  MCAP/Parquet extras, viewer build/E2E checks and the nightly offline
  benchmark.
- Offline benchmark at 10^3, 10^5 and 10^7 rows with parse/peak RSS/HTML
  size/browser first-plot/export measurements and an optional 10^5-row
  regression gate (`--baseline`, 20% threshold).
- Deterministic in-crate fuzz-smoke tests: random and mutated byte streams
  through frame decoding and CSV validation must never panic.

### Changed

- The default `make` target, Docker image and release artifacts contain only
  the `null` actuator backend. Serial/sysfs output needs
  `VINOGRAD_HARDWARE=1` / `make hardware-build`.
- README leads with offline review and simulation-only use; hardware output
  is an appendix with the safety notice.
- `sim-engine` exits 78 (`EX_CONFIG`) with "no hardware backend compiled"
  when a non-null backend is requested from the default build.
- `VERSION` is 4.0.0; Python minimum is 3.11.
- The offline review page is built from TypeScript sources and carries both
  feature sets of 3.1.0 and 4.0.0 in one implementation: page data version 2
  (budgeted M4 levels, `--budget-mb`), the WCAG 2.2 AA keyboard and colour
  work, `vinograd-layout` files (now with optional `speed_unit` and `map`, and
  drag-and-drop import), `#t0=&t1=&c=&ch=` deep links, the per-channel
  data-quality table, run B drawn dashed on the same charts with `--compare`,
  plus the integrity banner, search, copy-link, per-chart summaries and
  sortable data tables. Character keys are shortcuts only on a focused
  timeline, chart or map. The axe-core gate uses the vendored copy only.

### Fixed

- `project-manifest.json`, README, `docs/hardware.md` and `docs/security.md`
  agree on which outputs exist and in which build.
- The offline page CSP is inserted before bundle data, so text that equals a
  template marker is never rewritten. MCAP event and status records use the
  same epoch-nanosecond timeline as telemetry. The offline package includes
  `VERSION`, and manifest checksum entries must be 64 hex characters.
- The simulation engine now runs the actuator dead-man watchdog (check, safe
  command on timeout, then kick) on every guidance step, matching the HAL
  contract. Codegen stamps `VERSION` into every language binding, and report
  metadata includes the application version.
- Bundles labelled `telemetry_schema: "3.0"` are accepted as a legacy label
  with the current field contract; a `legacy-v3` fixture covers a 29-column
  CSV. `rust-guard` has no clippy or rustfmt allowances left, and `docs/api.md`
  and `docs/threat-model.md` describe the current schema and controls.
- The TypeScript actuator validator now matches the Rust guard: strict cell
  parsing, abort mode consistency, one-way parachute deployment and header
  errors in strict mode. Both validators enforce the HAL slew constants
  (150 %/s, 90 deg/s) and run a new actuator golden-vector corpus.
- `hardware_check.py` and panel settings reject malformed types without a
  traceback, including non-integer baud/pin values, `Infinity`, boolean and
  out-of-range anchors; `doctor.py` lists the actuator bindings, and the Go
  fuzz seed uses the generated header. A manifest with a non-text
  `telemetry_schema` is rejected as unsupported instead of raising a
  `TypeError`, and a malformed `VERSION` file reports `unknown`.
- `docs/api.md` lists the actuator validator commands, and the offline page CSP
  is hashed from the template before data insertion, so building a page no
  longer scans a second copy of the JSON payload.
- A scenario JSON that set any `interlock_*` flag to `false` could arm and fly
  without the simulated ARM switch. It is now refused when the scenario is
  loaded (exit 2, `interlocks_always_full:<key>`), and the engine always uses
  the full interlock policy.
- The offline package now includes `tools/downsample.py`. Before, Docker, the
  offline workflow and the release workflow each copied the tool files by hand
  and omitted it, so `make offline-demo` from the package failed with
  `ModuleNotFoundError: downsample`. One `make offline-package DEST=<dir>` target
  now stages the package for all three, and a test runs the demo from it.
- The SQLite connection leak and the skipped Python test.

## [3.1.0] - 2026-12-27

### Added

- Offline review page: saved chart layouts (versioned JSON export and import,
  remembered in `localStorage` where allowed), chart reordering, deep links to a
  time window, cursor and channels in the URL fragment, and a per-channel data
  quality table with links to each problem
- `view --compare B`: two runs on one page, aligned on elapsed time, with a
  difference table; the page budget is split between them
- Offline review page meets WCAG 2.2 AA checks: keyboard control of charts,
  timeline and map, a skip link, text alternatives, a live region, light, dark,
  forced-colour and reduced-motion support; axe-core (vendored, test only) and a
  keyboard walkthrough run in the browser tests
- `VERSION` and `SCHEMA_VERSION` files, and `make facts` / `make facts-check` to
  regenerate and verify versions and test counts (`docs/generated/facts.md`)
- `pyproject.toml` with ruff, mypy, pytest and coverage settings; `make lint` and `make py-test`
- Offline bundle format and compatibility matrix (`docs/offline/bundle-format.md`)
- Community files (SECURITY, CONTRIBUTING, CODE_OF_CONDUCT), Dependabot and
  pre-commit configuration

### Changed

- Python 3.11 or newer is now the declared minimum
- CI is split into build, test, lint, acceptance and bench jobs; acceptance and
  benchmarks no longer run on every pull request
- `make audit-deps` allows optional third-party imports guarded by `ImportError`
- SBOM is CycloneDX 1.6, names the project `vinograd`, and lists C and C++
  sources with SHA-256
- README test counts now link to the generated facts
- Overhaul plan (plan.md) rewritten

### Fixed

- SQLite connections left open by the panel menu, CLI map queries and tests
- `project-manifest.json` reports telemetry schema 4.0 instead of 3.0, and
  current test counts
