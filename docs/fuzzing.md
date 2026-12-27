# Fuzzing

Vinograd uses several fuzz targets:

- Go: `host-services/go-orchestrator` has `FuzzAggregate` (run with `go test -fuzz`).
- Rust: `firmware-core/rust-guard/fuzz` has `csvval` and `frames` cargo-fuzz targets.
- C: `firmware-core/c-hal/fuzz` has `node_json` and `vg1_frame` libFuzzer targets.
- C++: `firmware-core/cpp-engine/fuzz` has `tsr1_replay` for the TSR1 replay reader.

The C and C++ targets require clang with libFuzzer support. CI compiles and runs them for 10 seconds each.
