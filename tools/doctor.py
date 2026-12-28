#!/usr/bin/env python3
"""Check that the toolchains and generated files needed by `make` are present."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

REQUIRED = ("gcc", "g++", "python3", "cargo", "go", "javac", "node", "make", "npm")
OPTIONAL = ("clang", "clang-tidy", "cppcheck", "uv", "cargo-fuzz", "staticcheck", "govulncheck")

GENERATED = (
    "firmware-core/c-hal/include/telemetry_fields.h",
    "firmware-core/c-hal/include/actuator_fields.h",
    "firmware-core/rust-guard/src/generated_fields.rs",
    "firmware-core/rust-guard/src/generated_actuator.rs",
    "tools/generated_fields.py",
    "tools/generated_actuator.py",
    "host-services/go-orchestrator/fields.go",
    "host-services/go-orchestrator/actuator_fields.go",
    "host-services/java-supervisory/Fields.java",
    "host-services/java-supervisory/ActuatorFields.java",
    "host-services/typescript-tooling/fields.ts",
    "host-services/typescript-tooling/actuatorFields.ts",
)


def version(command: str) -> str:
    try:
        args = ["version"] if command == "go" else ["--version"]
        result = subprocess.run([command, *args], capture_output=True, text=True, timeout=10)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired):
        return "not found"
    output = (result.stdout or result.stderr).strip().splitlines()
    return output[0] if output else f"exit {result.returncode}"


def main() -> int:
    print("Vinograd doctor")
    print(f"root: {ROOT}")
    missing = []
    for command in REQUIRED:
        path = shutil.which(command)
        print(f"  {command:14} {'OK ' + path if path else 'MISSING'}")
        if not path:
            missing.append(command)
        else:
            print(f"    {version(command)}")
    for command in OPTIONAL:
        path = shutil.which(command)
        print(f"  {command:14} {'ok  ' + path if path else 'optional, not installed'}")
        if path:
            print(f"    {version(command)}")
    print("generated contract files:")
    for relative in GENERATED:
        path = ROOT / relative
        print(f"  {relative:48} {'OK' if path.is_file() else 'MISSING'}")
        if not path.is_file():
            missing.append(relative)
    node_modules = ROOT / "tools" / "offline_review" / "node_modules"
    print(f"  viewer node_modules: {'OK' if node_modules.is_dir() else 'run npm ci --prefix tools/offline_review'}")
    if missing:
        print(f"\nMISSING: {', '.join(missing)}")
        return 1
    print("\nAll required tools and generated files are present.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
