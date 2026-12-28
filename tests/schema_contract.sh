#!/usr/bin/env bash
# Schema drift guard.
#
# 1. Every language must consume the generated contract; a hand-written
#    copy of the CSV header outside schemas/ or generated files means a
#    new place to drift and is rejected.
# 2. The generated files must all agree with schemas/telemetry.fields.json
#    on field count and header text.
set -euo pipefail

fail() { echo "SCHEMA CHECK FAIL: $1" >&2; exit 1; }
cd "$(dirname "$0")/.."

python3 - <<'PY' || exit 1
import json, pathlib, sys

schema = json.loads(pathlib.Path("schemas/telemetry.fields.json").read_text())
header = ",".join(f["name"] for f in schema["fields"])
count = len(schema["fields"])

checks = {
    "firmware-core/c-hal/include/telemetry_fields.h": [header, f"TLM_FIELD_COUNT {count}"],
    "firmware-core/rust-guard/src/generated_fields.rs": [header, f"FIELD_COUNT: usize = {count}"],
    "tools/generated_fields.py": [header, f"FIELD_COUNT = {count}"],
    "host-services/go-orchestrator/fields.go": [header, f"FieldCount = {count}"],
    "host-services/java-supervisory/Fields.java": [header, f"FIELD_COUNT = {count}"],
    "host-services/typescript-tooling/fields.ts": [header, f"FIELD_COUNT = {count}"],
}
for path, needles in checks.items():
    p = pathlib.Path(path)
    if not p.exists():
        print(f"missing generated file: {path}", file=sys.stderr)
        sys.exit(1)
    text = p.read_text()
    for needle in needles:
        if needle not in text:
            print(f"{path} does not contain {needle!r}", file=sys.stderr)
            sys.exit(1)

# No hand-written copies of the full header in *source code*.
# Generated artifacts and data files legitimately contain it.
needle = header
allowed_names = {
    "telemetry_fields.h", "generated_fields.rs", "generated_fields.py",
    "fields.go", "Fields.java", "fields.ts", "codegen.ts",
    "fields.js", "validate.js", "gate.js", "schema_contract.sh",
}
offenders = []
for p in pathlib.Path(".").rglob("*"):
    if not p.is_file():
        continue
    s = str(p)
    if any(part in s for part in ("build/", "node_modules", ".git/", "examples/",
                                  "dist/", "__pycache__/", ".mypy_cache/")):
        continue
    if p.suffix in (".pyc", ".class", ".o", ".so", ".a", ".bin", ".tse", ".tsr"):
        continue
    if p.name in allowed_names:
        continue
    if s.endswith((".md", ".json", ".csv", ".jsonl", ".pdf")):
        continue
    try:
        if needle in p.read_text(errors="ignore"):
            offenders.append(s)
    except OSError:
        continue
if offenders:
    print("hand-written header duplicates found: " + ", ".join(offenders), file=sys.stderr)
    sys.exit(1)

print(f"schema contract ok: {count} fields, header {header[:48]}...")
PY

# Generated files must be reproducible from the schema (idempotent):
# regenerate and confirm the bytes are unchanged.
before=$(cat firmware-core/c-hal/include/telemetry_fields.h | sha256sum)
node build/codegen/codegen.js > /dev/null
after=$(cat firmware-core/c-hal/include/telemetry_fields.h | sha256sum)
test "$before" = "$after" || fail "codegen is not deterministic"
echo "schema check passed (deterministic codegen)"
