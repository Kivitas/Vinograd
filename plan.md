# Vinograd overhaul plan

_Revision 2 · 2026-12-27 · replaces the offline-review plan from commit `33a1a62`/`acd04b6`, whose P0 items have shipped in `3b1b0af`._

## 0. Scope and ground rules

This plan covers engineering quality, safety hardening, the offline review product, data contracts, testing, CI, supply chain, and documentation.

**Out of scope:** making the vehicle model fly better or hit a point more accurately. That means no work on guidance laws, TVC/fin control tuning, apogee or impact targeting, actuator drive strength or timing, or sensor-node firmware capability. The repo calls itself a missile simulation and can drive real pins. The only changes in that area are ones that **restrict** or **remove** capability (Section 2).

## 1. Where the project stands (measured 2026-12-27 on this branch)

| Check | Result |
|---|---|
| `make` (C, C++, Rust, Go, Java, TS codegen) | ✅ builds clean (`-Werror` on C/C++/Java) |
| `make test` | ✅ `ALL TESTS PASSED`, integration and CRC parity (203 vectors) |
| `python3 -m unittest discover -s tests` | ✅ 59 tests, 1 skipped. ⚠ `ResourceWarning: unclosed database` in `tests/test_pbf_fast.py:95` |
| `make offline-demo` | ✅ produces `review.html` (45 KB, canvas-based, about 30 ARIA attributes) and a symlinked export |
| `ruff check tools tests ai simulation` | ❌ 92 findings (45 auto-fixable), including `B023` loop-variable capture and `S110` `try/except/pass` |
| `mypy tools/vinograd_offline.py` | ❌ 9 errors (Optional misuse around lines 273 and 286) |

### Inconsistencies found in review

| # | Finding | Evidence | Priority |
|---|---|---|---|
| F1 | The software interlocks can be switched off from the CLI and the 4-button panel, and the setting persists. | `tools/vinograd.py:445,488`, `tools/panel_menu.py:406-448,910`, README "`--interlocks none`" | **P0** |
| F2 | The docs contradict each other about real hardware output. The manifest says GPIO/PWM output is *not included*. The README and `actuator_backend.c` say it drives Linux sysfs PWM/GPIO and serial nodes. | `project-manifest.json` `explicitly_not_included`, README §"Optional hardware output" | **P0** |
| F3 | Version identity is fragmented. The manifest has project `3.0.0` and schema `3.0`, the offline bundle declares telemetry schema `4.0`, the SBOM names `tinsel-alpha… 0.1.0` (CycloneDX 1.5), and Cargo has `0.1.0`. | `project-manifest.json`, `examples/offline/manifest.json`, `sbom.cdx.json`, `Cargo.toml` | P1 |
| F4 | Test counts in the docs disagree: 17, 51, and 59 Python tests; 40 and 54 selftest checks; 12 and 13 Rust tests. | README table, `project-manifest.json` | P1 |
| F5 | The main CI workflow says in its own comment that it was never executed. It also mixes build, test, acceptance, and bench in one 25-minute job, and pins actions by mutable tag. | `.github/workflows/ci.yml` header, `offline.yml` | P1 |
| F6 | The Dockerfile is declared unbuilt and installs unpinned Ubuntu toolchains (`golang-go` and `rustc` may not meet Go 1.22+ or the Rust edition the repo needs). | `Dockerfile` | P2 |
| F7 | The `build/offline-demo/report` symlink scheme leaves `.report-export-*` generations behind, with no retention or cleanup rule. | `ls build/offline-demo` after the demo | P2 |
| F8 | Python has no `pyproject.toml`, lint config, type config, or coverage gate. Tools import each other via `sys.path` adjacency (`from report import …`). | `tools/` | P1 |
| F9 | The offline viewer is a single 1,009-line HTML file with inline JS and hand-rolled canvas charts, so its behavior has no unit tests. | `tools/offline_review/viewer.html` | P1 |

## 2. P0 · Safety hardening (do first, block everything else)

Goal: no software path can drive a physical output with protections disabled, and the docs say truthfully what the code does.

1. **Remove `--interlocks none`.** Delete the option from `tools/vinograd.py`, the panel toggle and its persisted setting in `tools/panel_menu.py`, and the README. Update `tests/test_panel_menu.py:290-299` to assert that a stored `"none"` value loads as `"full"` and logs a warning.
2. **Fail closed on hardware backends.** The simulation build should compile only the `null` backend. Move the serial and sysfs backends behind a separate, non-default build flag that is excluded from `make`, CI artifacts, and the Docker image. Refuse to start a non-null backend unless the interlock profile is `full` and the run is in `--realtime` bench mode with a recorded operator acknowledgement. Add a test that the default binary has no non-null backend symbols (`nm build/bin/sim-engine | grep -c sysfs` == 0).
3. **Make the docs truthful.** Reconcile F2: the manifest, README, `docs/hardware.md`, and `docs/security.md` should all list exactly which outputs exist, which build includes them, and that the default build has none.
4. **Change the default narrative.** Lead the README with the offline review and simulation-only use, and move hardware material into a clearly marked appendix with the safety notice.
5. **Verify:** `make && make test` green; the new symbol test passes; `grep -rn "interlocks none\|--interlocks" tools docs README.md` returns only the "removed" changelog entry.

## 3. P1 · One identity, one version, one source of truth

1. **Single version file.** Add a root `VERSION` (SemVer). Codegen stamps it into every language binding, the manifest, the SBOM, and report metadata. Set it to the next major (`4.0.0`), because the schema is already 4.0 and P0 removes a CLI option.
2. **Generate project facts, don't hand-write them.** Have `make docs-facts` emit test counts, selftest check counts, and field counts into `docs/generated/facts.md`. README and manifest then reference that file instead of hardcoding numbers. Add a `schema-check`-style gate that fails on drift (fixes F3/F4).
3. **Regenerate the SBOM as CycloneDX 1.6** from real lockfiles (npm, Cargo.lock, go.sum), with the right component name and version. Add it to the release artifacts instead of committing a stale copy.
4. **Add a `CHANGELOG.md`** (Keep a Changelog format), starting with the P0 removals.

## 4. P1 · Python modernization

Following current consensus tooling ([Trail of Bits modern-python](https://trailofbits.com/skills/modern-python/), [pydevtools guide](https://pydevtools.com/handbook/explanation/modern-python-project-setup-guide-for-ai-assistants/)):

1. Add `pyproject.toml` with `requires-python = ">=3.10"` and a `src/vinograd/` package layout (`offline/`, `report/`, `maps/`, `panel/`, `cli/`). Keep `tools/*.py` as thin shims for one release so existing commands still work.
2. Use **uv** for environments and a committed `uv.lock`. Keep runtime dependencies at zero for the offline package, which is one of its strengths. Put test and lint tools in dependency groups.
3. Use **ruff** for lint and format (rule sets `E,F,W,B,S,SIM,UP,RUF,PTH`). Fix the 92 findings, starting with `B023` and `S110`. Turn on **mypy `--strict`** for `vinograd.offline` and `vinograd.report` first, then widen.
4. Move to **pytest**, keeping the existing `unittest` cases as-is, with `pytest-cov`. Set a coverage floor of 80% on `vinograd.offline` and `vinograd.report`, and run with `-W error::ResourceWarning` (fixes the unclosed SQLite handle).
5. Add **Hypothesis** property tests for the shared telemetry parser:
   - Round-trip: parse → serialize → parse is identity on valid rows.
   - Missing ≠ zero is preserved.
   - Non-finite values, duplicate or decreasing timestamps, and `uint64` overflow are rejected with a row number.
   - `bundle_file()` never resolves outside the bundle (fuzz `..`, symlinks, absolute paths, NUL bytes).

## 5. P1 · Offline review product, v2

Benchmarks for the target experience are PlotJuggler and Foxglove. Both offer a single shared timeline cursor across every plot, saved layouts, and fully offline/air-gapped desktop use ([PX4 PlotJuggler docs](https://docs.px4.io/main/ko/log/plotjuggler_log_analysis.html), [Foxglove comparison](https://foxglove.dev/robotics/rviz-vs-foxglove-vs-rerun)). Vinograd's advantage is that it needs zero installs and is a single file. Keep that.

### 5.1 Viewer architecture
- Split `viewer.html` into `viewer/src/*.ts` modules (data model, timeline, charts, map, table, a11y), plus a build step that **inlines** everything back into one self-contained HTML file. The output stays one file with no network access. Add a CSP meta tag `default-src 'none'; script-src 'self' 'unsafe-inline'; img-src data:` to enforce that.
- Unit-test the TS modules (`node --test` or vitest). End-to-end test the generated page with the preinstalled Playwright and Chromium, in a network-blocked context: load, cursor sync, keyboard navigation, export parity.
- **Charts:** either vendor [uPlot](https://github.com/leeoniya/uPlot) (MIT, roughly 40–50 KB min, canvas, built for time series) or keep the custom renderer. Either way, add **min/max-preserving downsampling** (M4 or MinMaxLTTB) to about one point per pixel column, so peaks and gaps survive ([tsdownsample paper](https://arxiv.org/abs/2307.05389)). Summaries are always computed from the original samples.

### 5.2 Features
- **Layouts:** save and restore panel arrangement and channel selection as a small JSON file next to the review, never inside the bundle. Warn about channels a layout references that the log lacks, as PlotJuggler does.
- **Multi-run compare:** open two bundles, align them by a recorded event (for example `LIFTOFF`) or by t₀, and overlay channels with distinct dash patterns as well as colors.
- **Data-quality panel:** gaps, sequence discontinuities, duplicate timestamps, non-finite rejects, and optional artifacts that are present, absent, or unreadable. Each item links to its row and time.
- **Search and jump:** type an event name or a time (`t=12.5`) to move the cursor.
- **Deep links:** `review.html#t=12.5&ch=altitude_m,mach` restores the view.

### 5.3 Accessibility (WCAG 2.2 AA)
- Every pointer interaction (cursor, zoom, pan, window select) has a keyboard equivalent (SC 2.1.1). Show visible focus and do not obscure it (SC 2.4.7, 2.4.11).
- Color is never the only cue (SC 1.4.1). Series also differ by dash or marker, and phase markers carry text labels.
- Each chart gets a generated text summary and a linked, sortable data table ([Deque on interactive charts](https://www.deque.com/blog/how-to-make-interactive-charts-accessible/), [UK Analysis Function checklist](https://analysisfunction.civilservice.gov.uk/policy-store/charts-a-checklist)).
- Gate releases on axe-core run through Playwright.

### 5.4 Reports
- **Deterministic exports:** honor [`SOURCE_DATE_EPOCH`](https://reproducible-builds.org/specs/source-date-epoch/) for PDF `CreationDate`/`ModDate`/`ID` and Markdown headers, and sort all keys. A CI check exports twice and compares SHA-256.
- **Export retention:** keep the last N (default 3) `.report-export-*` generations and remove older ones only after the new symlink swap succeeds (fixes F7).
- Add a `report.json` (machine-readable, schema-validated) alongside CSV, MD, and PDF. Generate all human formats from that one object to guarantee parity.

## 6. P1 · Data formats and interchange

- **Keep CSV plus the manifest as the canonical bundle** (human-diffable, zero dependencies). Publish a JSON Schema for `manifest.json`, `events.json`, `status.json`, and the GeoJSON track profile, and validate it in every language that reads bundles.
- **Optional MCAP export** (`vinograd_offline.py export --format mcap`) so recordings open in Foxglove and PlotJuggler. MCAP is a self-describing, seekable container for timestamped multi-channel data, with schemas embedded ([mcap.dev](https://mcap.dev/guides), [Foxglove intro](https://foxglove.dev/blog/introducing-the-mcap-file-format)). Use JSON-schema channels so no ROS dependency is needed. Make this an optional extra, not a runtime requirement.
- **Optional Parquet export** for analysis notebooks, when `pyarrow` is present.
- **Legacy compatibility:** keep a fixture corpus `tests/fixtures/bundles/{v3,v4,telemetry-only,broken-*}` and test it in CI forever.

## 7. P1 · Cross-language quality

| Language | Add |
|---|---|
| C / C++ | `-fsanitize=address,undefined` test build (`make sanitize`); `clang-tidy` and `cppcheck` in CI; libFuzzer harnesses for the `VG1` frame parser, CSV reader, and `TSR1` replay reader |
| Rust | `cargo clippy -D warnings`, `cargo fmt --check`, `cargo deny` (licenses and advisories), `cargo fuzz` on `csvval` and `frames`; commit `Cargo.lock` |
| Go | `go vet`, `staticcheck`, `govulncheck`; native `go test -fuzz` for frame decoding |
| Java | Add a JUnit 5 suite alongside the selftest; `-Xlint:all -Werror` already present |
| TypeScript | `tsc --strict`, eslint, and `npm audit --omit=dev` |
| All | The cross-language **golden vector corpus**: one directory of input files with expected verdicts, checked by every validator, extending the existing CRC parity approach to the telemetry and actuator validators |

The crypto in `rust-guard/src/crypto.rs` (459 lines, AES-256-CTR plus HMAC) is hand-written. Replace it with the audited RustCrypto crates (`aes`, `ctr`, `hmac`, `sha2`), or better, an AEAD (`chacha20poly1305` or `aes-gcm`). Keep the old format readable behind a version byte, and add known-answer tests from the NIST and RFC vectors.

## 8. P1 · CI and supply chain

1. **Split `ci.yml`** into parallel jobs: `lint`, `build-<lang>` matrix, `unit`, `integration`, `offline` (existing), `acceptance` (nightly plus on release tags), `bench` (nightly, results uploaded and trended, not gated). Delete the "not executed" comment once the workflow has actually run green.
2. **Pin every action by full commit SHA** with a version comment, and let Dependabot or Renovate bump them ([GitHub secure-use docs](https://docs.github.com/en/actions/reference/security/secure-use), [SHA-pinning policy changelog](https://github.blog/changelog/2025-08-15-github-actions-policy-now-supports-blocking-and-sha-pinning-actions/)). Set `permissions: contents: read` at workflow level in `ci.yml` as `offline.yml` already does.
3. **Add the [OpenSSF Scorecard](https://github.com/ossf/scorecard) action** and work through its checks (Pinned-Dependencies, Token-Permissions, Branch-Protection, Dangerous-Workflow).
4. **Release provenance:** build release artifacts (offline package zip, SBOM, demo report) in a tagged workflow and attach SLSA build provenance (`actions/attest-build-provenance`).
5. **Dependabot** for npm, cargo, gomod, github-actions, and pip/uv.
6. **Docker:** pin the base image by digest, install toolchains at versions matching CI (official Go and Rust tarballs, not distro packages), build it in CI, and run `make test` inside it (fixes F6). Make the default `CMD` the offline demo, not a sim run.

## 9. P2 · Developer experience and docs

- `make help` (self-documenting targets), `make doctor` (checks toolchain versions), and a `.devcontainer/` matching the Docker image.
- `pre-commit` hooks: ruff, rustfmt, gofmt, clang-format, and schema-check.
- Docs restructure:
  - `docs/offline/` (quick start, bundle format, accessibility statement)
  - `docs/simulation/` (architecture, scenarios, determinism)
  - `docs/safety.md` (what the default build can and cannot do, and why `--interlocks none` was removed)
  - `docs/contributing.md`
  - ADRs under `docs/adr/` for the big decisions in this plan (CSV canonical vs MCAP, viewer bundling, crypto replacement)
- `CONTRIBUTING.md`, `SECURITY.md` (private reporting), `CODE_OF_CONDUCT.md`.

## 10. P2 · Performance, measured first

- Extend `tools/vinograd_offline_benchmark.py` to three synthetic sizes (10³, 10⁵, 10⁷ rows). Record parse time, peak RSS (`tracemalloc` plus `resource`), HTML size, browser time to first draw (Playwright), and export time.
- Store results per commit as CI artifacts and fail on regressions over 20% at the 10⁵ size only, since smaller sizes are too noisy.
- Only then choose optimizations: streaming CSV parse, columnar `array('d')` storage, a binary-packed (base64 `Float64Array`) payload in the HTML instead of JSON numbers, and Web-Worker downsampling.

## 11. Delivery sequence (one PR each, each green on its own)

| # | PR | Depends on | Size |
|---|---|---|---|
| 1 | **Safety hardening**: remove `--interlocks none`, fail-closed backends, symbol test, truthful docs (§2) | – | M |
| 2 | **Version and facts**: `VERSION`, generated facts, CHANGELOG, SBOM 1.6 (§3) | 1 | S |
| 3 | **Python packaging**: `pyproject`, uv, ruff and mypy clean on offline and report, pytest and coverage (§4.1–4.4) | 1 | M |
| 4 | **CI split and SHA pinning**, Scorecard, Dependabot (§8.1–8.3, 8.5) | 3 | S |
| 5 | **Parser property tests** and fixture corpus (§4.5, §6 legacy) | 3 | S |
| 6 | **Viewer modularization**: TS sources, inline build, CSP, Playwright E2E (§5.1) | 4 | L |
| 7 | **Viewer accessibility**, axe gate (§5.3) | 6 | M |
| 8 | **Viewer features**: layouts, multi-run compare, data-quality panel, deep links (§5.2) | 6 | L |
| 9 | **Deterministic reports**, `report.json`, export retention (§5.4) | 3 | M |
| 10 | **Cross-language hardening**: sanitizers, linters, fuzzers, golden corpus (§7) | 4 | L |
| 11 | **Crypto replacement** with KATs and format versioning (§7) | 10 | M |
| 12 | **MCAP and Parquet exporters** plus JSON Schemas (§6) | 5, 9 | M |
| 13 | **Docker and devcontainer**, release workflow with provenance (§8.4, 8.6, §9) | 4 | M |
| 14 | **Benchmarks and optimizations** (§10) | 6, 9 | M |

## 12. Definition of done for the overhaul

- No CLI flag, panel setting, or config file can disable the interlocks. The default build contains only the `null` actuator backend, verified by test.
- README, manifest, SBOM, and report metadata all show the same version and generated test counts.
- `ruff`, `mypy --strict` (offline and report), `clippy -D warnings`, `go vet`/`staticcheck`, and `clang-tidy` are clean in CI. ASan and UBSan runs are green.
- All workflow actions are SHA-pinned, workflows default to read-only tokens, and Scorecard runs on `main`.
- The offline review opens from a fresh checkout with no network, passes axe-core with zero serious violations, is fully keyboard-operable, and exports byte-identical reports twice under a fixed `SOURCE_DATE_EPOCH`.
- Recordings export to MCAP and open in a third-party viewer. Legacy v3 and telemetry-only bundles still review and export.
- Benchmarks at three sizes are published per commit, with a regression gate at 10⁵ rows.

## Sources

- MCAP: [mcap.dev guides](https://mcap.dev/guides) · [Foxglove: introducing MCAP](https://foxglove.dev/blog/introducing-the-mcap-file-format) · [ROS format evaluation thread](https://discourse.openrobotics.org/t/evaluation-of-robotics-data-recording-file-formats/22588.md) · [tabular2mcap](https://pypi.org/project/tabular2mcap/)
- Viewers: [PX4 PlotJuggler log analysis](https://docs.px4.io/main/ko/log/plotjuggler_log_analysis.html) · [ArduPilot PlotJuggler thread](https://discuss.ardupilot.org/t/log-inspection-with-plotjuggler/122216) · [Foxglove vs RViz vs Rerun](https://foxglove.dev/robotics/rviz-vs-foxglove-vs-rerun)
- Charts and downsampling: [uPlot](https://github.com/leeoniya/uPlot) · [uPlot LTTB discussion](https://github.com/leeoniya/uPlot/pull/1025) · [tsdownsample / MinMaxLTTB](https://arxiv.org/html/2307.05389v1) · [Tinybird on fast charts](https://www.tinybird.co/blog/Fast-Charts-real-Time-Data)
- CI security: [GitHub Actions secure use](https://docs.github.com/en/actions/reference/security/secure-use) · [SHA-pinning policy](https://github.blog/changelog/2025-08-15-github-actions-policy-now-supports-blocking-and-sha-pinning-actions/) · [OpenSSF Scorecard](https://github.com/ossf/scorecard) · [Nearform on pinning](https://nearform.com/insights/why-you-should-pin-your-github-actions-by-commit-hash)
- Python: [Trail of Bits modern-python](https://trailofbits.com/skills/modern-python/) · [pydevtools setup guide](https://pydevtools.com/handbook/explanation/modern-python-project-setup-guide-for-ai-assistants/)
- Reproducibility: [SOURCE_DATE_EPOCH spec](https://reproducible-builds.org/specs/source-date-epoch/) · [reproducible-builds timestamps](https://reproducible-builds.org/docs/timestamps/)
- Accessibility: [Deque: interactive charts](https://www.deque.com/blog/how-to-make-interactive-charts-accessible/) · [UK Analysis Function chart checklist](https://analysisfunction.civilservice.gov.uk/policy-store/charts-a-checklist) · [Tufts data visualizations](https://it.tufts.edu/guides/digital-accessibility/data-visualizations) · [Smashing: accessibility standards for charts](https://smashingmagazine.com/2024/02/accessibility-standards-empower-better-chart-visual-design)
