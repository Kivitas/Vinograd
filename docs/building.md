# Build, install and reproducibility

## 1. Host requirements

| Tool | Minimum | Used for |
|---|---|---|
| `make` | 4.x | orchestration |
| GCC/G++ | C11 / C++17 | HAL, engine (`-Wall -Wextra -Werror`) |
| Rust (cargo) | stable | validator/security core (one pinned AEAD crate, fetched on first build) |
| Go | 1.22 | orchestrator |
| JDK | 17 | supervisory service (`-Xlint:all -Werror`) |
| Node + npm | 20 / 10 | codegen, validators (`typescript` pinned) |
| Python | 3.10+ | scenarios, analytics, reports (stdlib only) |

The Makefile prepends `$HOME/.cargo/bin`, `$HOME/tools/go/bin` and
`$HOME/tools/jdk/bin` to `PATH`, so rustup and tarball installs work with
no configuration. System installs work identically.

## 2. Build

```bash
make            # codegen + all binaries into build/bin/
make test       # schema check, unit tests, self tests, integration
make acceptance # 11 acceptance tests (a few minutes: 24 h + 1 M records)
make bench      # measured throughput report
make sbom       # regenerate sbom.cdx.json
make offline-bench   # offline import/view/export at 10^3, 10^5, 10^7 rows
make viewer-build    # rebuild tools/offline_review/viewer.html (npm ci --prefix tools/offline_review)
make clean
```

First run fetches TypeScript once (`npm install` into
`host-services/typescript-tooling`, pinned by `package-lock.json`) and, when
`rust-guard` is built, the pinned `chacha20poly1305` crate and its locked
transitive dependencies (`cargo fetch` with `Cargo.lock`). Every other
component is dependency-free by design, so subsequent builds work offline.
The viewer build (`make viewer-build`) additionally needs
`npm ci --prefix tools/offline_review` once (esbuild, build time only).

## 3. Reproducibility

- Fixed seeds and a fixed-step clock: simulation output is deterministic.
- Integer-only RNG in C; no wall clock or OS entropy in simulation.
- Codegen is idempotent — `schema-check` regenerates and compares bytes.
- Rust dependencies are exactly `chacha20poly1305 = "=0.10.1"`, pinned in
  `Cargo.lock` and enforced by `tests/dependency_audit.sh`; `cargo deny`
  checks licenses, advisories, bans and sources against
  `firmware-core/rust-guard/deny.toml`.
- `tools/offline_review/viewer.html` is generated from `src/*.ts`; the
  committed page must match `node tools/build_viewer.mjs` (checked by
  `tests/test_viewer_build.py`).
- npm versions pinned in the lockfile; Python uses only the standard
  library (audited by AST scan).
- `-Werror` / `-Xlint:all -Werror` mean warnings fail the build.

## 4. Container build (not verified in this environment)

`Dockerfile` and `docker-compose.yml` are provided for a reproducible
toolchain. **Docker is not available in this workspace, so the image has
not been built or run here** — treat it as a reviewed, untested
convenience. The host build above is what all reported results come from.

```bash
docker build -t vinograd .
docker run --rm vinograd make test
```

## 5. Continuous integration

`.github/workflows/ci.yml` runs the same targets on `ubuntu-latest`
(build → test → acceptance, with the TypeScript toolchain installed by
npm). It mirrors the local commands; it has not been executed in this
environment.

## 6. Porting to a custom motherboard

`firmware-core/c-hal/include/hal.h` is the contract (see
[architecture.md §8](architecture.md)). A BSP must provide the ten
`hal_*` functions over real drivers. Guidance:

1. Keep the 64-bit microsecond timestamp; the HAL has a boot check that
   catches truncation on 32-bit cores.
2. Map driver faults onto the existing `faults` bitmask and set
   `valid=0` with a short `error` string instead of inventing new fields.
3. Keep `hal_health_step` deterministic; feed real measurements (rail
   voltage, die temperature) in place of the models, but preserve state
   thresholds so the state machine and downstream validators stay valid.
4. Build the Rust core for the target (`cargo build --target …`) and link
   the validation entry points into the firmware image; the envelope and
   frame formats are endian-explicit.
5. No board-specific binary is claimed to exist here: without the actual
   MCU, pinout and clocks, "runs on the chip" cannot be verified, and this
   document does not assert it.

## 7. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `cargo: command not found` | install rustup or add `$HOME/.cargo/bin` to PATH |
| `package.json` deps missing | `make ts-deps` (network required once) |
| `incompatible_db_schema` | old SQLite file without `sys_state`; move it aside |
| SQLite `no such column` | same cause; recorder now refuses cleanly |
| Java `-Werror` lint failure | fix the warning; lint is enforced intentionally |
