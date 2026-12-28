#!/usr/bin/env python3
"""Generate a CycloneDX 1.6 SBOM (JSON) from the project's own manifests.

Covers Rust, Go, JavaScript and Python dependencies (npm lockfile,
Cargo.lock, go.mod, pyproject.toml). C and C++ have no lockfile, so their
sources are listed file by file with a SHA-256. Docker base images are read
from the Dockerfile's digest-pinned FROM lines. Output: sbom.cdx.json.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NPM_LOCKS = (
    ROOT / "host-services" / "typescript-tooling" / "package-lock.json",
    ROOT / "tools" / "offline_review" / "package-lock.json",  # build-time only (esbuild)
)
C_DIRS = ("firmware", "firmware-core", "simulation")
C_SUFFIXES = {".c", ".h", ".cpp", ".hpp", ".ino"}
COVERAGE = (
    "Covers Rust, Go, JavaScript and Python dependencies. "
    "C and C++ sources are listed by file with a SHA-256. "
    "Docker base images are listed by digest."
)


def library(ecosystem: str, name: str, version: str) -> dict:
    purl = f"pkg:{ecosystem}/{name.replace('@', '%40')}@{version}"
    return {"type": "library", "bom-ref": purl, "name": name, "version": version, "purl": purl}


def npm_components() -> list[dict]:
    out = []
    entries = []
    for lock in NPM_LOCKS:
        entries.extend(json.loads(lock.read_text(encoding="utf-8"))["packages"].items())
    for path, meta in entries:
        if not path or "version" not in meta:
            continue
        component = library("npm", path.rsplit("node_modules/", 1)[-1], meta["version"])
        if meta.get("dev"):
            component["scope"] = "excluded"  # build-time only
        algorithm, _, digest = meta.get("integrity", "").partition("-")
        if algorithm == "sha512":
            component["hashes"] = [{"alg": "SHA-512", "content": base64.b64decode(digest).hex()}]
        if "license" in meta:
            component["licenses"] = [{"license": {"id": meta["license"]}}]
        out.append(component)
    return out


def cargo_components() -> list[dict]:
    with (ROOT / "firmware-core" / "rust-guard" / "Cargo.lock").open("rb") as fh:
        packages = tomllib.load(fh)["package"]
    # Entries without a "source" are local crates, not dependencies.
    return [library("cargo", p["name"], p["version"]) for p in packages if "source" in p]


def go_components() -> list[dict]:
    text = (ROOT / "host-services" / "go-orchestrator" / "go.mod").read_text(encoding="utf-8")
    found = re.findall(r"^(?:require\s+|\t)([^\s()]+)\s+(v\S+)", text, re.M)
    return [library("golang", name, version) for name, version in found]


def python_components(pyproject: dict) -> list[dict]:
    out = []
    required = list(pyproject["project"]["dependencies"])
    optional = [item for group in pyproject["project"].get("optional-dependencies", {}).values() for item in group]
    for requirement in required + [item for item in optional if item not in required]:
        name = re.match(r"[A-Za-z0-9._-]+", requirement).group()
        component = {
            "type": "library",
            "bom-ref": f"pkg:pypi/{name}",
            "name": name,
            "purl": f"pkg:pypi/{name}",
            "description": requirement,
        }
        if requirement in optional:
            component["scope"] = "optional"
        out.append(component)
    return out


def container_components() -> list[dict]:
    """External base images named by the Dockerfile; each must be pinned by digest."""
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    stages: set[str] = set()
    images: dict[str, dict] = {}
    for image, stage in re.findall(r"^FROM[ \t]+(?:--\S+[ \t]+)*(\S+)(?:[ \t]+AS[ \t]+(\S+))?", text, re.M | re.I):
        if image != "scratch" and image.lower() not in stages:
            pinned = re.fullmatch(r"(.+?)(?::([^:/@]+))?@sha256:([0-9a-f]{64})", image)
            if not pinned:
                raise SystemExit(f"Dockerfile: base image is not pinned by sha256 digest: {image}")
            name, tag, digest = pinned.groups()
            purl = f"pkg:docker/{name}@sha256%3A{digest}" + (f"?tag={tag}" if tag else "")
            images[purl] = {
                "type": "container",
                "bom-ref": purl,
                "name": name,
                "version": tag or f"sha256:{digest}",
                "purl": purl,
                "hashes": [{"alg": "SHA-256", "content": digest}],
            }
        if stage:
            stages.add(stage.lower())
    return [images[purl] for purl in sorted(images)]


def local_components(version: str, pyproject: dict) -> list[dict]:
    with (ROOT / "firmware-core" / "rust-guard" / "Cargo.toml").open("rb") as fh:
        crate_version = tomllib.load(fh)["package"]["version"]
    python = pyproject["project"]["requires-python"]
    rows = [
        ("rust-guard", "rust-guard", crate_version, "Rust: std-only validation plus pinned chacha20poly1305 AEAD"),
        ("c-hal", "c-hal (simulated sensors)", version, "C11, libc/libm only"),
        ("sim-engine", "sim-engine (C++ twin)", version, "C++17 stdlib/libm only"),
        ("go-orchestrator", "go-orchestrator", version, "Go standard library only"),
        ("java-supervisory", "java TelemetryMonitor", version, "JDK standard library only"),
        (
            "python-tools",
            "python scenario/ai/recorder tools",
            version,
            f"Python {python}; standard library only at run time",
        ),
    ]
    return [
        {"type": "application", "bom-ref": f"local:{ref}", "name": name, "version": ver, "description": description}
        for ref, name, ver, description in rows
    ]


def c_file_components() -> list[dict]:
    paths = sorted(
        path.relative_to(ROOT).as_posix()
        for directory in C_DIRS
        for path in (ROOT / directory).rglob("*")
        if path.suffix in C_SUFFIXES and path.is_file()
    )
    return [
        {
            "type": "file",
            "bom-ref": f"file:{path}",
            "name": path,
            "hashes": [{"alg": "SHA-256", "content": hashlib.sha256((ROOT / path).read_bytes()).hexdigest()}],
        }
        for path in paths
    ]


def main() -> int:
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    with (ROOT / "pyproject.toml").open("rb") as fh:
        pyproject = tomllib.load(fh)
    components = (
        npm_components()
        + cargo_components()
        + go_components()
        + python_components(pyproject)
        + local_components(version, pyproject)
        + c_file_components()
        + container_components()
    )
    sbom = {
        "$schema": "http://cyclonedx.org/schema/bom-1.6.schema.json",
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "version": 1,
        "metadata": {
            "tools": {"components": [{"type": "application", "name": "generate_sbom.py", "version": version}]},
            "component": {
                "type": "application",
                "bom-ref": "vinograd",
                "name": "vinograd",
                "version": version,
                "description": COVERAGE,
            },
        },
        "components": components,
    }
    out_path = ROOT / "sbom.cdx.json"
    out_path.write_text(json.dumps(sbom, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"wrote": str(out_path), "components": len(components)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
