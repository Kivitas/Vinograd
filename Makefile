# Root build orchestration.
#   make            generate schema bindings, build every language
#   make offline-demo  build the standalone review page and sample reports
#   make offline-test  run the standalone Python review tests
#   make offline-bench measure offline import, page generation, and export
#   make test       unit tests + cross-language integration + schema check
#   make acceptance full acceptance suite (11 tests incl. stress/restart)
#   make bench      throughput benchmark (records/sec, measured)
#   make sbom       regenerate CycloneDX SBOM
#
# Toolchains installed under $HOME (rustup, Go tarball, JDK tarball) are
# picked up automatically; system installs work unchanged.
export PATH := $(HOME)/.cargo/bin:$(HOME)/tools/go/bin:$(HOME)/tools/jdk/bin:$(PATH)

CC      ?= gcc
CXX     ?= g++
INCLUDES := -Ifirmware-core/c-hal/include -Isimulation/cpp-engine/include
CFLAGS   := -std=c11 -O2 -Wall -Wextra -Werror $(INCLUDES)
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Werror $(INCLUDES)

BIN       := build/bin
CARGO_DIR := $(CURDIR)/build/cargo
HAL_SRC   := firmware-core/c-hal/src/sensors.c firmware-core/c-hal/src/health.c \
             firmware-core/c-hal/src/actuators.c firmware-core/c-hal/src/buttons.c \
             firmware-core/c-hal/src/actuator_backend.c
ENGINE_SRC:= simulation/cpp-engine/src/main.cpp simulation/cpp-engine/src/scenario.cpp \
             simulation/cpp-engine/src/engine.cpp simulation/cpp-engine/src/format.cpp \
             simulation/cpp-engine/src/recorder.cpp simulation/cpp-engine/src/selftest.cpp \
             simulation/cpp-engine/src/guidance.cpp

.PHONY: panel all codegen test acceptance bench sbom schema-check clean audit-deps hardware-check offline-demo offline-test offline-bench lint py-test facts facts-check
all: codegen $(BIN)/sim-engine $(BIN)/test_sensors $(BIN)/panel-sim $(BIN)/test_backend $(BIN)/test_linux_backend $(BIN)/rust-guard \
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

$(BIN)/test_linux_backend: firmware-core/c-hal/tests/test_linux_backend.c $(HAL_SRC)
	@mkdir -p $(BIN)
	$(CC) $(CFLAGS) firmware-core/c-hal/tests/test_linux_backend.c $(HAL_SRC) -lm -o $@

# ---- Rust ----
$(BIN)/rust-guard: firmware-core/rust-guard/src/*.rs firmware-core/rust-guard/Cargo.toml
	@mkdir -p $(BIN)
	CARGO_TARGET_DIR=$(CARGO_DIR) cargo build --release --quiet --manifest-path firmware-core/rust-guard/Cargo.toml
	@cp $(CARGO_DIR)/release/rust-guard $@

# ---- Java ----
$(BIN)/telemetry-monitor $(BIN)/java-selftest &: host-services/java-supervisory/*.java
	@mkdir -p $(BIN) build/java-classes
	javac -Xlint:all -Werror -d build/java-classes host-services/java-supervisory/*.java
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
	./build/bin/test_linux_backend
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
	python3 -m mypy

# ResourceWarning raised during garbage collection surfaces as an "unraisable"
# warning under pytest, so both filters are needed to fail on a leaked handle.
py-test:
	python3 -m pytest --cov --cov-report=term-missing \
		-W error::ResourceWarning -W error::pytest.PytestUnraisableExceptionWarning

offline-demo:
	python3 tools/vinograd_offline.py view examples/offline --output build/offline-demo/review.html
	python3 tools/vinograd_offline.py export examples/offline --output build/offline-demo/report

offline-test:
	python3 -m unittest discover -s tests -p 'test_offline*.py' -v

offline-bench:
	python3 tools/vinograd_offline_benchmark.py --output build/offline-benchmark.json

sbom:
	python3 tools/generate_sbom.py

# Test counts and versions, taken from real runs (needs pytest).
facts: all
	python3 tools/gen_facts.py

facts-check: all
	python3 tools/gen_facts.py --check

audit-deps:
	bash tests/dependency_audit.sh

hardware-check:
	python3 tools/hardware_check.py
	./build/bin/test_backend
	./build/bin/test_linux_backend

clean:
	rm -rf build
