#!/usr/bin/env python3
"""Generate a CycloneDX SBOM (JSON) from the project's own lockfiles.

Sources of truth, in order: host-services/typescript-tooling/
package-lock.json (npm deps with exact versions), the Rust crate
manifest (asserted dependency-free), and explicit stdlib-only notes
for C/C++/Go/Java/Python components. Output: sbom.cdx.json.
"""
from __future__ import annotations

import json
import os
import sys

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))


def npm_components() -> list[dict]:
    lock_path = os.path.join(ROOT, "host-services", "typescript-tooling", "package-lock.json")
    out = []
    if not os.path.exists(lock_path):
        return out
    with open(lock_path, encoding="utf-8") as fh:
        lock = json.load(fh)
    for path, meta in lock.get("packages", {}).items():
        if not path.startswith("node_modules/"):
            continue
        name = path[len("node_modules/"):]
        out.append({
            "type": "library",
            "bom-ref": f"npm:{name}@{meta.get('version', '?')}",
            "name": name,
            "version": meta.get("version", ""),
            "purl": f"pkg:npm/{name}@{meta.get('version', '')}",
        })
    return out


def main(argv=None) -> int:
    out_path = os.path.join(ROOT, "sbom.cdx.json")
    components = npm_components()
    components += [
        {"type": "application", "bom-ref": "local:rust-guard",
         "name": "rust-guard", "version": "0.1.0",
         "description": "Rust std-only crate; zero external dependencies (see Cargo.toml)"},
        {"type": "application", "bom-ref": "local:c-hal",
         "name": "c-hal (simulated sensors)", "version": "0.1.0",
         "description": "C11, libc/libm only"},
        {"type": "application", "bom-ref": "local:sim-engine",
         "name": "sim-engine (C++ twin)", "version": "0.1.0",
         "description": "C++17 stdlib/libm only"},
        {"type": "application", "bom-ref": "local:go-orchestrator",
         "name": "go-orchestrator", "version": "1.22+",
         "description": "Go standard library only"},
        {"type": "application", "bom-ref": "local:java-supervisory",
         "name": "java TelemetryMonitor", "version": "17",
         "description": "JDK standard library only"},
        {"type": "application", "bom-ref": "local:python-tools",
         "name": "python scenario/ai/recorder tools", "version": "3.10+",
         "description": "Python standard library only (sqlite3, csv, json, statistics)"},
    ]
    sbom = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "metadata": {"component": {"type": "application",
                                   "name": "tinsel-alpha-simulated-telemetry-platform",
                                   "version": "0.1.0"}},
        "components": components,
    }
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(sbom, fh, indent=2)
        fh.write("\n")
    print(json.dumps({"wrote": out_path, "components": len(components)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
