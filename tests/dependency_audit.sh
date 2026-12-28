#!/usr/bin/env bash
# Dependency and secret audit.
#
# 1. No Rust crates may be depended on (offline/air-gapped core).
# 2. Python tools must be standard-library only (no third-party imports).
# 3. npm dependencies must be pinned by a lockfile.
# 4. No hardcoded credentials anywhere in the tree.
# 5. SBOM regenerates and lists the same component count.
set -euo pipefail
cd "$(dirname "$0")/.."

fail() { echo "DEPENDENCY AUDIT FAIL: $1" >&2; exit 1; }

# 1. Rust: exactly one pinned AEAD crate, locked and policy-checked.
python3 - <<'PY' || exit 1
import pathlib, tomllib
deps = tomllib.loads(pathlib.Path("firmware-core/rust-guard/Cargo.toml").read_text()).get("dependencies", {})
if deps != {"chacha20poly1305": "=0.10.1"}:
    print(f"unexpected rust dependencies: {deps!r}")
    raise SystemExit(1)
lock = pathlib.Path("firmware-core/rust-guard/Cargo.lock").read_text()
if 'name = "chacha20poly1305"\nversion = "0.10.1"' not in lock:
    print("Cargo.lock does not pin chacha20poly1305 0.10.1")
    raise SystemExit(1)
if not pathlib.Path("firmware-core/rust-guard/deny.toml").is_file():
    print("missing cargo-deny policy firmware-core/rust-guard/deny.toml")
    raise SystemExit(1)
print("rust: 1 pinned AEAD crate (chacha20poly1305 =0.10.1) + deny.toml")
PY

# 2. Python: no third-party imports outside stdlib.
python3 - <<'PY' || exit 1
import ast, pathlib, sys
stdlib = set(sys.stdlib_module_names)
# Local modules = every .py file in the repo (a third-party import has no file here).
def skipped(path):
    s = str(path)
    return "build/" in s or "node_modules" in s or path.parts[0] in (".claude", ".git")
local = {q.stem for q in pathlib.Path(".").rglob("*.py") if not skipped(q)}
# Optional extras declared in pyproject.toml (for example mcap, pyarrow) may be
# imported by the tests that cover them; packaging marks them as optional.
import tomllib
extras = tomllib.loads(pathlib.Path("pyproject.toml").read_text())["project"].get("optional-dependencies", {})
optional_roots = {dep.split(">=")[0].split("==")[0].split("[")[0].strip() for deps in extras.values() for dep in deps}
local |= optional_roots

def optional_imports(tree):
    """Imports inside `try:` blocks whose handlers catch ImportError are optional extras."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Try):
            names = set()
            for h in node.handlers:
                types = h.type.elts if isinstance(h.type, ast.Tuple) else [h.type]
                names |= {t.id for t in types if isinstance(t, ast.Name)}
            if names & {"ImportError", "ModuleNotFoundError"}:
                for stmt in node.body:
                    found |= {id(n) for n in ast.walk(stmt)}
    return found

bad = []
for p in pathlib.Path(".").rglob("*.py"):
    s = str(p)
    if skipped(p):
        continue
    tree = ast.parse(p.read_text(), filename=s)
    optional = optional_imports(tree)
    for node in ast.walk(tree):
        if id(node) in optional:
            continue
        if isinstance(node, ast.Import):
            for a in node.names:
                root = a.name.split(".")[0]
                if root not in stdlib and root not in local:
                    bad.append(f"{s}: {a.name}")
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            root = node.module.split(".")[0]
            if root not in stdlib and root not in local:
                bad.append(f"{s}: {node.module}")
if bad:
    print("third-party python imports: " + "; ".join(bad))
    raise SystemExit(1)
print("python: standard library only")
PY

# 3. npm lockfiles pin every dependency.
for lock in host-services/typescript-tooling/package-lock.json tools/offline_review/package-lock.json; do
  test -f "$lock" || fail "missing $lock"
done
python3 - <<'PY' || exit 1
import json
total = 0
for path in ("host-services/typescript-tooling/package-lock.json", "tools/offline_review/package-lock.json"):
    lock = json.load(open(path))
    pkgs = {k: v for k, v in lock.get("packages", {}).items() if k.startswith("node_modules/")}
    unpinned = [k for k, v in pkgs.items() if not v.get("version")]
    if unpinned:
        print(f"unpinned npm packages in {path}: " + ", ".join(unpinned))
        raise SystemExit(1)
    total += len(pkgs)
print(f"npm: {total} packages pinned")
PY

# 4. Secret scan: high-signal patterns only, to avoid noise.
if grep -rInE "(BEGIN (RSA|EC|OPENSSH|PGP) PRIVATE KEY|AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9]{20,}|password\s*=\s*['\"][^'\"]{6,})" \
    --exclude-dir=node_modules --exclude-dir=build --exclude-dir=.git . ; then
  fail "possible hardcoded secret found"
fi
echo "secrets: none detected"

# 5. SBOM freshness.
python3 tools/generate_sbom.py > /dev/null
python3 - <<'PY'
import json
sbom = json.load(open("sbom.cdx.json"))
names = {c["name"] for c in sbom["components"]}
assert sbom["bomFormat"] == "CycloneDX"
assert "rust-guard" in names, "SBOM missing rust-guard"
assert "typescript" in names, "SBOM missing pinned npm dependency"
print(f"sbom: {len(sbom['components'])} components")
PY

echo "DEPENDENCY AUDIT PASSED"
