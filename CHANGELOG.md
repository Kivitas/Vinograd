# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

Version 3.1.0. See [UPGRADING.md](UPGRADING.md) for the steps.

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
- `pyproject.toml` with ruff, mypy, pytest and coverage settings; `make lint` and
  `make py-test`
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

### Removed

- Nothing. Removal of the `--interlocks none` option is planned (plan.md §2) and
  not yet implemented
