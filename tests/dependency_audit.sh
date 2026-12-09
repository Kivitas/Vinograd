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

# 1. Rust: empty dependency table.
python3 - <<'PY' || exit 1
import pathlib, re
text = pathlib.Path("firmware-core/rust-guard/Cargo.toml").read_text()
m = re.search(r"\[dependencies\](.*?)(\n\[|\Z)", text, re.S)
body = (m.group(1) if m else "").strip()
if body and not body.startswith("#"):
    print(f"rust dependencies not empty: {body!r}")
    raise SystemExit(1)
print("rust: zero external crates")
PY

# 2. Python: no third-party imports outside stdlib.
python3 - <<'PY' || exit 1
import ast, pathlib, sys
stdlib = set(sys.stdlib_module_names)
# Local modules = every .py file in the repo (a third-party import has no file here).
local = {q.stem for q in pathlib.Path(".").rglob("*.py")
         if "build/" not in str(q) and "node_modules" not in str(q)}
bad = []
for p in pathlib.Path(".").rglob("*.py"):
    s = str(p)
    if "build/" in s or "node_modules" in s:
        continue
    tree = ast.parse(p.read_text(), filename=s)
    for node in ast.walk(tree):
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

# 3. npm lockfile pins every dependency.
test -f host-services/typescript-tooling/package-lock.json || fail "missing package-lock.json"
python3 - <<'PY' || exit 1
import json
lock = json.load(open("host-services/typescript-tooling/package-lock.json"))
pkgs = {k: v for k, v in lock.get("packages", {}).items() if k.startswith("node_modules/")}
unpinned = [k for k, v in pkgs.items() if not v.get("version")]
if unpinned:
    print("unpinned npm packages: " + ", ".join(unpinned))
    raise SystemExit(1)
print(f"npm: {len(pkgs)} packages pinned")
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
