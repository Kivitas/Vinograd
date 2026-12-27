# Contributing to Vinograd

Thanks for your interest in improving Vinograd.

## Prerequisites

- `make`
- `gcc` and `g++`
- Rust (stable toolchain with `cargo`)
- Go 1.22 or newer
- JDK 17
- Node.js 20 or newer
- Python 3.10 or newer

## Commands

| Command | What it does |
| --- | --- |
| `make` | Builds all binaries and generated code |
| `make test` | Unit tests, cross-language integration tests, and the schema check |
| `make offline-test` | Runs the standalone Python offline review tests |
| `make offline-demo` | Builds the standalone review page and sample reports |

## Making changes

- Keep pull requests small and focused on one change.
- Keep `make test` green before you open a pull request.
- After editing any `schemas/*.fields.json` file, run `make schema-check`.

## Scope

Contributions that improve guidance, targeting, control-law performance, or real-hardware actuation will not be accepted.

Contributions to the offline review tooling, testing, documentation, and safety restrictions are welcome.

## Security issues

Do not file security problems as public issues. See [SECURITY.md](SECURITY.md) for private reporting.
