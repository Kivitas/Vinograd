# Upgrading

## 3.0.0 to 3.1.0

### Python 3.11 or newer

`pyproject.toml` is new and declares `requires-python = ">=3.11"`. It lists no
run-time dependencies. The `dev` group (ruff, mypy) and `test` group (pytest,
pytest-cov, hypothesis) are what `make lint` and `make py-test` need. The README
and the offline CI workflow still mention Python 3.10; 3.10 is below the
declared minimum.

### CI

`.github/workflows/ci.yml` is split into `build`, `test`, `lint`, `acceptance`
and `bench` jobs, with actions pinned to commit SHAs. Acceptance now runs
nightly, on demand and on `v*` tags, and benchmarks nightly and on demand,
instead of on every pull request. If you protect branches by job name, update
the required checks.

### Dependency audit

`make audit-deps` now accepts a third-party Python import inside a `try` block
that catches `ImportError` or `ModuleNotFoundError`. An unguarded third-party
import still fails.

### Versions and facts

- `VERSION` (application, 3.1.0) and `SCHEMA_VERSION` (telemetry schema, 4.0)
  are independent. See [docs/offline/bundle-format.md](docs/offline/bundle-format.md).
- `project-manifest.json` said schema `3.0`; it now says `4.0`. The telemetry
  contract itself did not change.
- Test counts live in [docs/generated/facts.md](docs/generated/facts.md). Run
  `make facts` after adding or removing tests, and `make facts-check` to verify.
  Both build the project first and need pytest.

### SBOM

`sbom.cdx.json` is now CycloneDX 1.6, and its root component is `vinograd` at
the application version (it was `tinsel-alpha-simulated-telemetry-platform`
0.1.0). It covers Rust, Go, JavaScript and Python dependencies; C and C++
sources are listed by file with a SHA-256. Unpinned Python `dev` and `test`
tools are not listed. Run `make sbom` after changing any listed file.

### Safety change still pending

3.1.0 does **not** change interlock behaviour: `--interlocks none` is still
accepted and still disables the software gates. Removing it is a separate
change, planned for the next major version.
