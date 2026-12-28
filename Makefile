# Root build orchestration.
#   make            generate schema bindings, build every language
#   make offline-demo  build the standalone review page and sample reports
#   make offline-package  stage the self-contained offline review package at DEST=<dir>
#   make offline-test  run the standalone Python review tests
#   make offline-bench measure offline import, page generation, and export
#   make bench-ab   paired offline benchmark against BASE=<ref> (SIZES, ROUNDS)
#   make bench-ceiling  fail if the 10^6-row export exceeds benchmarks/budgets.json
#   make viewer-build  rebuild the single-file review page from tools/offline_review/src
#   make viewer-test   rebuild it and run the viewer unit tests (needs npm ci --prefix tools/offline_review)
#   make test       unit tests + cross-language integration + schema check
#   make acceptance full acceptance suite (11 tests incl. stress/restart)
#   make bench      throughput benchmark (records/sec, measured)
#   make sbom       regenerate CycloneDX SBOM
#   make vectors    run telemetry and actuator validators over the golden vector corpus
#   make sanitize   ASan+UBSan build and run of the C HAL tests and sim-engine (Linux)
#   make rust-lint  cargo clippy -D warnings + cargo fmt --check for rust-guard
#   make go-lint    go vet (+ staticcheck when installed) for go-orchestrator
#
# Toolchains installed under $HOME (rustup, Go tarball, JDK tarball) are
# picked up automatically; system installs work unchanged.
export PATH := $(HOME)/.cargo/bin:$(HOME)/tools/go/bin:$(HOME)/tools/jdk/bin:$(PATH)

CC      ?= gcc
CXX     ?= g++
INCLUDES := -Ifirmware-core/c-hal/include -Isimulation/cpp-engine/include
CFLAGS   := -std=c11 -O2 -Wall -Wextra -Werror $(INCLUDES)
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Werror $(INCLUDES)

# Hardware output (serial/sysfs) is NOT compiled by default. Tests that need
# it build with -DVINOGRAD_HARDWARE=1 into build/hardware/ (see target
# hardware-test). docs/safety.md explains the gate.
HWDIR     := build/hardware
HWFLAG    := -DVINOGRAD_HARDWARE=1

BIN       := build/bin
CARGO_DIR := $(CURDIR)/build/cargo
HAL_SRC   := firmware-core/c-hal/src/sensors.c firmware-core/c-hal/src/health.c \
             firmware-core/c-hal/src/actuators.c firmware-core/c-hal/src/buttons.c \
             firmware-core/c-hal/src/actuator_backend.c
ENGINE_SRC:= simulation/cpp-engine/src/main.cpp simulation/cpp-engine/src/scenario.cpp \
             simulation/cpp-engine/src/engine.cpp simulation/cpp-engine/src/format.cpp \
             simulation/cpp-engine/src/recorder.cpp simulation/cpp-engine/src/selftest.cpp \
             simulation/cpp-engine/src/guidance.cpp

# The offline review package is staged by one target so Docker, offline.yml
# and release.yml cannot drift from each other.
OFFLINE_PACKAGE_FILES := tools/vinograd_offline.py tools/vinograd_extras.py tools/report.py tools/downsample.py

.PHONY: panel all codegen test acceptance bench sbom schema-check clean audit-deps hardware-check hardware-build hardware-test offline-demo offline-package offline-test offline-bench bench-ab bench-ceiling viewer-build viewer-test linkcheck lint py-test facts facts-check vectors sanitize rust-lint go-lint bundle-schemas help doctor java-test
all: codegen $(BIN)/sim-engine $(BIN)/test_sensors $(BIN)/panel-sim $(BIN)/test_backend $(BIN)/rust-guard \
     $(BIN)/telemetry-monitor $(BIN)/java-selftest $(BIN)/go-orchestrator \
     $(BIN)/go-link $(BIN)/ts-validate.js $(BIN)/ts-gate.js $(BIN)/ts-validate-actuator.js

# ---- schema codegen (TypeScript) ----
codegen: ts-deps
	@mkdir -p build/codegen
	@npx --prefix host-services/typescript-tooling tsc -p host-services/typescript-tooling/tsconfig.codegen.json
	@node build/codegen/codegen.js

# ---- C / C++ ----
$(BIN)/sim-engine: $(ENGINE_SRC) $(HAL_SRC) firmware-core/c-hal/include/telemetry_fields.h
	@mkdir -p $(BIN)
	$(CXX) $(CXXFLAGS) $(ENGINE_SRC) $(HAL_SRC) -lm -o $@

$(BIN)/test_sensors: firmware-core/c-hal/tests/test_sensors.c $(HAL_SRC)
	@mkdir -p $(BIN)
	$(CC) $(CFLAGS) firmware-core/c-hal/tests/test_sensors.c $(HAL_SRC) -lm -o $@

# Bench harness exercising the real C button debounce from a script.
$(BIN)/panel-sim: firmware-core/c-hal/tests/panel_sim.c $(HAL_SRC)
	@mkdir -p $(BIN)
	$(CC) $(CFLAGS) firmware-core/c-hal/tests/panel_sim.c $(HAL_SRC) -lm -o $@

$(BIN)/test_backend: firmware-core/c-hal/tests/test_backend.c $(HAL_SRC)
	@mkdir -p $(BIN)
	$(CC) $(CFLAGS) firmware-core/c-hal/tests/test_backend.c $(HAL_SRC) -lm -o $@

# Hardware-output build (opt-in; never part of `make`, CI artifacts or Docker).
$(HWDIR)/sim-engine: $(ENGINE_SRC) $(HAL_SRC) firmware-core/c-hal/include/telemetry_fields.h
	@mkdir -p $(HWDIR)
	$(CXX) $(CXXFLAGS) $(HWFLAG) $(ENGINE_SRC) $(HAL_SRC) -lm -o $@

$(HWDIR)/test_backend: firmware-core/c-hal/tests/test_backend.c $(HAL_SRC)
	@mkdir -p $(HWDIR)
	$(CC) $(CFLAGS) $(HWFLAG) firmware-core/c-hal/tests/test_backend.c $(HAL_SRC) -lm -o $@

$(HWDIR)/test_linux_backend: firmware-core/c-hal/tests/test_linux_backend.c $(HAL_SRC)
	@mkdir -p $(HWDIR)
	$(CC) $(CFLAGS) $(HWFLAG) firmware-core/c-hal/tests/test_linux_backend.c $(HAL_SRC) -lm -o $@

hardware-build: $(HWDIR)/sim-engine $(HWDIR)/test_backend $(HWDIR)/test_linux_backend

# Compiles the serial and sysfs backends in a separate, non-default build and
# tests them against an in-memory fake transport (PTY + fake sysfs tree).
hardware-test: hardware-build
	./$(HWDIR)/test_backend
	./$(HWDIR)/test_linux_backend
	./$(HWDIR)/sim-engine selftest
	@echo "HARDWARE BUILD TESTS PASSED"

# ---- Rust ----
$(BIN)/rust-guard: firmware-core/rust-guard/src/*.rs firmware-core/rust-guard/Cargo.toml
	@mkdir -p $(BIN)
	CARGO_TARGET_DIR=$(CARGO_DIR) cargo build --release --quiet --manifest-path firmware-core/rust-guard/Cargo.toml
	@cp $(CARGO_DIR)/release/rust-guard $@

# ---- Java ----
$(BIN)/telemetry-monitor $(BIN)/java-selftest &: host-services/java-supervisory/*.java
	@mkdir -p $(BIN) build/java-classes
	javac -Xlint:all -Werror -d build/java-classes host-services/java-supervisory/Authority.java host-services/java-supervisory/Fields.java host-services/java-supervisory/Main.java host-services/java-supervisory/Rbac.java host-services/java-supervisory/SelfTest.java host-services/java-supervisory/TelemetryReport.java
	@printf '#!/bin/sh\nexec java -cp "%s/build/java-classes" Main report "$$@"\n' "$(CURDIR)" > $(BIN)/telemetry-monitor
	@printf '#!/bin/sh\nexec java -cp "%s/build/java-classes" Main selftest "$$@"\n' "$(CURDIR)" > $(BIN)/java-selftest
	@chmod +x $(BIN)/telemetry-monitor $(BIN)/java-selftest

# ---- Go ----
$(BIN)/go-link: host-services/go-orchestrator/cmd/vinograd-link/main.go
	@mkdir -p $(BIN)
	cd host-services/go-orchestrator && go build -o "$(CURDIR)/$(BIN)/go-link" ./cmd/vinograd-link

$(BIN)/go-orchestrator: host-services/go-orchestrator/*.go host-services/go-orchestrator/go.mod
	@mkdir -p $(BIN)
	cd host-services/go-orchestrator && go build -o "$(CURDIR)/$(BIN)/go-orchestrator" .

# ---- TypeScript ----
ts-deps:
	@if [ ! -d host-services/typescript-tooling/node_modules/typescript ]; then \
		echo "Installing TypeScript toolchain (npm)..."; \
		npm install --prefix host-services/typescript-tooling --no-audit --no-fund; \
	fi

$(BIN)/ts-validate.js $(BIN)/ts-gate.js $(BIN)/ts-validate-actuator.js &: \
		host-services/typescript-tooling/validate.ts \
		host-services/typescript-tooling/gate.ts \
		host-services/typescript-tooling/validateActuator.ts \
		host-services/typescript-tooling/fields.ts \
		host-services/typescript-tooling/actuatorFields.ts ts-deps
	@mkdir -p $(BIN)
	npx --prefix host-services/typescript-tooling tsc -p host-services/typescript-tooling/tsconfig.json
	@cp host-services/typescript-tooling/dist/validate.js $(BIN)/ts-validate.js
	@cp host-services/typescript-tooling/dist/gate.js $(BIN)/ts-gate.js
	@cp host-services/typescript-tooling/dist/validateActuator.js $(BIN)/ts-validate-actuator.js
	@cp host-services/typescript-tooling/dist/fields.js $(BIN)/fields.js
	@cp host-services/typescript-tooling/dist/actuatorFields.js $(BIN)/actuatorFields.js

# ---- verification ----
schema-check:
	@bash tests/schema_contract.sh

test: all schema-check
	./build/bin/test_sensors
	./build/bin/test_backend
	./build/bin/sim-engine selftest
	CARGO_TARGET_DIR=$(CARGO_DIR) cargo test --quiet --manifest-path firmware-core/rust-guard/Cargo.toml
	./build/bin/rust-guard selftest
	./build/bin/java-selftest
	./build/bin/go-orchestrator selfcheck
	python3 -m unittest discover -s tests -v
	bash tests/run_integration.sh
	bash tests/crc_parity.sh
	@echo "ALL TESTS PASSED"

panel: all
	python3 tools/vinograd.py menu

acceptance: all schema-check
	bash tests/run_acceptance.sh

bench: all
	python3 tools/benchmark.py --records 100000 --output build/benchmark.json

lint:
	python3 -m ruff check .
	python3 -m ruff format --check .
	python3 -m mypy

# ResourceWarning raised during garbage collection surfaces as an "unraisable"
# warning under pytest, so both filters are needed to fail on a leaked handle.
py-test:
	python3 -m pytest --cov --cov-report=term-missing \
		-W error::ResourceWarning -W error::pytest.PytestUnraisableExceptionWarning

offline-demo:
	python3 tools/vinograd_offline.py view examples/offline --output build/offline-demo/review.html
	python3 tools/vinograd_offline.py export examples/offline --output build/offline-demo/report

# Stage the offline review package: the same file set is used by Docker, the
# offline workflow and the release workflow. DEST is required.
offline-package:
	@test -n "$(DEST)" || { echo "offline-package: pass DEST=<directory>"; exit 2; }
	@dest="$(abspath $(DEST))"; case "$$dest" in /|"$(abspath .)"|"$(abspath ..)") \
		echo "offline-package: refusing dangerous DEST=$(DEST)"; exit 2;; esac
	rm -rf "$(DEST)"
	mkdir -p "$(DEST)/tools" "$(DEST)/examples" "$(DEST)/schemas"
	cp Makefile LICENSE VERSION "$(DEST)/"
	cp $(OFFLINE_PACKAGE_FILES) "$(DEST)/tools/"
	cp -R tools/offline_review "$(DEST)/tools/"
	rm -rf "$(DEST)/tools/offline_review/node_modules"
	cp -R examples/offline "$(DEST)/examples/"
	cp schemas/telemetry.fields.json "$(DEST)/schemas/"

offline-test:
	python3 -m unittest discover -s tests -p 'test_offline*.py' -v

offline-bench:
	python3 tools/vinograd_offline_benchmark.py --output build/offline-benchmark.json

# Paired A/B run of this working tree against BASE (default: merge-base with main,
# else HEAD~1). Only the memory ceiling can fail it; timing differences never do.
BASE   ?=
SIZES  ?= 1000 100000 1000000
ROUNDS ?= 5

bench-ab:
	python3 tools/offline_bench_ab.py $(if $(BASE),--base '$(BASE)') --sizes $(SIZES) --rounds $(ROUNDS) \
		--output build/bench-ab.json

bench-ceiling:
	python3 tools/offline_bench_ab.py --ceiling-only --output build/bench-ceiling.json

viewer-build:
	node tools/build_viewer.mjs

viewer-test: viewer-build
	node tools/build_viewer.mjs --test
	node --test build/viewer-unit.mjs

linkcheck:
	python3 tools/check_links.py

bundle-schemas:
	python3 tools/validate_bundle.py examples/offline
	python3 tools/validate_bundle.py --corpus tests/fixtures/bundles

vectors: all
	bash tests/run_vectors.sh

# ---- hardening ----
# ASan+UBSan, Linux only. UBSan findings abort (no recovery) so they fail the
# run; leak checking is on. Suppressions, if ever needed, go in
# tests/sanitize/lsan.supp (none today).
SAN_DIR   := build/sanitize
SAN_FLAGS := -fsanitize=address,undefined -fno-sanitize-recover=undefined -fno-omit-frame-pointer -g -O1
SAN_ENV   := ASAN_OPTIONS=detect_leaks=1:abort_on_error=1 UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1 \
             LSAN_OPTIONS=suppressions=$(CURDIR)/tests/sanitize/lsan.supp
SAN_TESTS := test_sensors test_backend

sanitize: firmware-core/c-hal/include/telemetry_fields.h
	@if [ "$$(uname -s)" != "Linux" ]; then echo "sanitize: Linux only (LeakSanitizer)"; exit 1; fi
	@mkdir -p $(SAN_DIR)
	@for t in $(SAN_TESTS); do \
		echo "$(CC) [asan+ubsan] $$t"; \
		$(CC) $(CFLAGS) $(SAN_FLAGS) firmware-core/c-hal/tests/$$t.c $(HAL_SRC) -lm -o $(SAN_DIR)/$$t || exit 1; \
	done
	@echo "$(CXX) [asan+ubsan] sim-engine"
	@$(CXX) $(CXXFLAGS) $(SAN_FLAGS) $(ENGINE_SRC) $(HAL_SRC) -lm -o $(SAN_DIR)/sim-engine
	@for t in $(SAN_TESTS); do $(SAN_ENV) ./$(SAN_DIR)/$$t || exit 1; done
	$(SAN_ENV) ./$(SAN_DIR)/sim-engine selftest
	@echo "SANITIZE PASSED"

rust-lint:
	CARGO_TARGET_DIR=$(CARGO_DIR) cargo clippy --quiet --manifest-path firmware-core/rust-guard/Cargo.toml --all-targets -- -D warnings
	cargo fmt --manifest-path firmware-core/rust-guard/Cargo.toml --check

go-lint:
	cd host-services/go-orchestrator && go vet ./...
	@sc="$$(command -v staticcheck || echo "$$(go env GOPATH)/bin/staticcheck")"; \
	if [ -x "$$sc" ]; then echo "staticcheck ./..."; cd host-services/go-orchestrator && "$$sc" ./...; \
	else echo "go-lint: staticcheck not installed (go install honnef.co/go/tools/cmd/staticcheck@latest); skipped"; fi

sbom:
	python3 tools/generate_sbom.py

# Test counts and versions, taken from real runs (needs pytest).
facts: all
	python3 tools/gen_facts.py

facts-check: all
	python3 tools/gen_facts.py --check

audit-deps:
	bash tests/dependency_audit.sh

# Default build: verifies the boundary (null backend only) and the BSP file.
hardware-check:
	python3 tools/hardware_check.py
	./build/bin/test_backend
	python3 -m unittest tests.test_safety_hardening -v

help:
	@echo "Vinograd make targets:"
	@grep -E '^[a-zA-Z0-9_.-]+:' Makefile | grep -v ':=' | grep -v '^\.PHONY' | sed 's/:.*//' | sort | uniq

doctor:
	python3 tools/doctor.py


JUNIT_JAR ?= build/junit-platform-console-standalone.jar
JUNIT_URL ?= https://repo1.maven.org/maven2/org/junit/platform/junit-platform-console-standalone/1.11.4/junit-platform-console-standalone-1.11.4.jar

$(JUNIT_JAR):
	@mkdir -p build
	curl -fsSL "$(JUNIT_URL)" -o "$@"

java-test: $(JUNIT_JAR)
	@mkdir -p build/java-test-classes
	javac -cp "$(CURDIR)/$(JUNIT_JAR)" -Xlint:all -Werror -d build/java-test-classes host-services/java-supervisory/*.java
	java -jar "$(CURDIR)/$(JUNIT_JAR)" --class-path build/java-test-classes --select-class JUnitSelfTest
