#!/usr/bin/env python3
"""Validate an offline review bundle against schemas/bundle/*.schema.json.

Usage:
  python3 tools/validate_bundle.py <bundle_dir | manifest.json | telemetry.csv>
  python3 tools/validate_bundle.py --corpus tests/fixtures/bundles

An "error" is something the offline reviewer rejects the whole bundle for; any error gives exit status 1.
A "warning" is data the reviewer drops while still loading the bundle. Standard library only; this file
deliberately does not import the reviewer, so the tests can compare the two.

The schema subset is draft 2020-12 (see KEYWORDS). `format` is annotation-only. A few rules cannot be written in
JSON Schema: two `x-` keywords cover some (other validators ignore them), and the rest (paths, CSV structure,
matching array lengths, increasing track timestamps) are coded here.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, NamedTuple

SCHEMA_DIR = Path(__file__).resolve().parents[1] / "schemas" / "bundle"
ARTIFACTS = ("events", "status", "track")

ANNOTATIONS = frozenset({"$schema", "$id", "$defs", "$comment", "title", "description", "format"})
KEYWORDS = ANNOTATIONS | frozenset(
    {
        "$ref",
        "type",
        "const",
        "enum",
        "minimum",
        "maximum",
        "pattern",
        "required",
        "properties",
        "additionalProperties",
        "items",
        "prefixItems",
        "minItems",
        "maxItems",
        "anyOf",
        "oneOf",
        # Extensions: reject 5.0 where an integer is wanted; check bounds and finiteness of numeric strings.
        "x-integerLiteral",
        "x-numericString",
    }
)


class Issue(NamedTuple):
    severity: str
    file: str
    pointer: str
    message: str
    artifact: str = ""  # events, status or track, for problems with an optional artifact

    def __str__(self) -> str:
        return f"{self.severity}: {self.file}#{self.pointer}: {self.message}"


Error = tuple[str, str]  # JSON pointer, message


def _finite(value: object) -> bool:
    try:
        return math.isfinite(float(value))  # type: ignore[arg-type]
    except (ValueError, OverflowError):
        return False


def _is_type(value: object, name: str) -> bool:
    # NaN, Infinity and integers too large for a double are not numbers here.
    if name == "integer":
        return not isinstance(value, bool) and (
            isinstance(value, int) or (isinstance(value, float) and value.is_integer())
        )
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and _finite(value)
    types: dict[str, type] = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}
    return isinstance(value, types[name])


def _equal(left: object, right: object) -> bool:
    """JSON equality: 1 equals 1.0, but true does not equal 1."""
    if isinstance(left, bool) or isinstance(right, bool):
        return left is right
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(map(_equal, left, right))
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_equal(item, right[key]) for key, item in left.items())
    return left == right


def _child(pointer: str, key: object) -> str:
    return f"{pointer}/{str(key).replace('~', '~0').replace('/', '~1')}"


def _resolve(root: dict[str, Any], ref: str) -> dict[str, Any]:
    if not ref.startswith("#/"):
        raise ValueError(f"only same-file $ref is supported: {ref}")
    node: Any = root
    for part in ref[2:].split("/"):
        node = node[part.replace("~1", "/").replace("~0", "~")]
    target: dict[str, Any] = node
    return target


def check(value: object, schema: dict[str, Any], root: dict[str, Any] | None = None, pointer: str = "") -> list[Error]:
    """Return every (pointer, message) where value violates schema. Unknown keywords raise."""
    root = schema if root is None else root
    unknown = set(schema) - KEYWORDS
    if unknown:
        raise ValueError(f"unsupported schema keywords: {sorted(unknown)}")
    errors: list[Error] = []
    if "$ref" in schema:
        errors += check(value, _resolve(root, schema["$ref"]), root, pointer)
    if "type" in schema:
        names = [schema["type"]] if isinstance(schema["type"], str) else schema["type"]
        if not any(_is_type(value, name) for name in names):
            return [*errors, (pointer, f"expected {' or '.join(names)}")]
    if "const" in schema and not _equal(value, schema["const"]):
        errors.append((pointer, f"expected {json.dumps(schema['const'])}"))
    if "enum" in schema and not any(_equal(value, option) for option in schema["enum"]):
        errors.append((pointer, f"expected one of {json.dumps(schema['enum'])}"))
    if schema.get("x-integerLiteral") and isinstance(value, float):
        errors.append((pointer, "expected an integer literal, not a float"))
    if "pattern" in schema and isinstance(value, str) and not re.search(schema["pattern"], value):
        errors.append((pointer, "text does not match the required pattern"))

    number: object = value
    if schema.get("x-numericString") and isinstance(value, (str, int)) and not isinstance(value, bool):
        if not _finite(value):
            if not errors:
                errors.append((pointer, "expected a finite number"))
            return errors
        number = float(value)
    if isinstance(number, (int, float)) and not isinstance(number, bool):
        if "minimum" in schema and number < schema["minimum"]:
            errors.append((pointer, f"below {schema['minimum']}"))
        if "maximum" in schema and number > schema["maximum"]:
            errors.append((pointer, f"above {schema['maximum']}"))

    if isinstance(value, dict):
        properties = schema.get("properties", {})
        errors += [(pointer, f"missing {key!r}") for key in schema.get("required", []) if key not in value]
        extra = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in properties:
                errors += check(item, properties[key], root, _child(pointer, key))
            elif extra is False:
                errors.append((_child(pointer, key), "unexpected property"))
            elif extra is not True:
                errors += check(item, extra, root, _child(pointer, key))
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append((pointer, f"fewer than {schema['minItems']} items"))
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append((pointer, f"more than {schema['maxItems']} items"))
        prefix = schema.get("prefixItems", [])
        for index, item in enumerate(value):
            if index < len(prefix):
                errors += check(item, prefix[index], root, _child(pointer, index))
            elif "items" in schema:
                errors += check(item, schema["items"], root, _child(pointer, index))

    for keyword in ("anyOf", "oneOf"):
        if keyword not in schema:
            continue
        results: list[list[Error]] = [check(value, branch, root, pointer) for branch in schema[keyword]]
        passed = sum(not result for result in results)
        if not passed:
            # Report the closest branch: one with the right discriminator, then the fewest errors.
            def distance(result: list[Error]) -> tuple[bool, int]:
                return any(where.endswith("/type") for where, _ in result), len(result)

            closest = min(results, key=distance)
            errors += closest
        elif keyword == "oneOf" and passed > 1:
            errors.append((pointer, f"matches {passed} of the oneOf branches"))
    return errors


def load_schema(name: str) -> dict[str, Any]:
    schema: dict[str, Any] = _read_json(SCHEMA_DIR / f"{name}.schema.json")
    return schema


def _read_json(path: Path) -> Any:
    with path.open(encoding="utf-8") as source:
        return json.load(source)


def _bundle_path(root: Path, value: object) -> Path:
    if not isinstance(value, str) or not value or Path(value).is_absolute():
        raise ValueError("artifact paths must be nonempty relative paths")
    try:
        path = (root / value).resolve()
    except RuntimeError as error:  # a symlink loop before Python 3.13
        raise ValueError("artifact path cannot be resolved") from error
    if not path.is_relative_to(root) or path == root:
        raise ValueError("artifact path leaves the bundle")
    return path


def _reason(error: Exception) -> str:
    if isinstance(error, OSError) and error.strerror:
        return error.strerror
    return str(error)


def check_telemetry(path: Path) -> list[Issue]:
    """The CSV rules that reject a recording. Bad channel values are only shown as unavailable."""
    uint = load_schema("events")["$defs"]["uint64"]

    def fail(line: int | None, message: str) -> list[Issue]:
        return [Issue("error", path.name, "", message if line is None else f"line {line}: {message}")]

    previous = None
    try:
        with path.open(newline="", encoding="utf-8-sig") as source:
            reader = csv.DictReader(source, strict=True)
            header = reader.fieldnames or []
            if "timestamp_us" not in header or len(set(header)) != len(header):
                return fail(None, "expected unique columns including timestamp_us")
            for row in reader:
                for key in ("timestamp_us", "seq"):
                    text = row.get(key)
                    if key == "seq" and text in (None, ""):
                        continue
                    if text is None or check(text, uint):
                        return fail(reader.line_num, f"{key} is not an unsigned 64-bit integer")
                stamp = int(row["timestamp_us"])
                if previous is not None and stamp <= previous:
                    return fail(reader.line_num, "timestamps must strictly increase")
                if None in row or any(value is None for value in row.values()):
                    return fail(reader.line_num, "record does not match the CSV header")
                previous = stamp
    except (OSError, ValueError, csv.Error) as error:
        return fail(None, _reason(error))
    return fail(None, "no telemetry records") if previous is None else []


def _check_track(data: object) -> list[Error]:
    errors = check(data, load_schema("track"))
    features = data.get("features") if isinstance(data, dict) else None
    if not isinstance(features, list):
        return errors
    for index, feature in enumerate(features):
        try:
            if feature["geometry"]["type"] == "Point":
                # One point, one feature: nothing to narrow down.
                continue
        except (KeyError, TypeError):
            pass  # not a usable feature; the schema has reported why
        base = f"/features/{index}"
        points = (f"{base}/geometry/coordinates/", f"{base}/properties/timestamps_us/")
        mine = [e for e in errors if (e[0] + "/").startswith(base + "/")]
        whole = [e for e in mine if not e[0].startswith(points)]
        try:
            coordinates = feature["geometry"]["coordinates"]
            stamps = feature["properties"]["timestamps_us"]
            if isinstance(coordinates, list) and isinstance(stamps, list) and len(coordinates) != len(stamps):
                whole.append((base, "coordinate and timestamp counts differ"))
        except (KeyError, TypeError):
            pass
        if whole:
            # The reviewer skips the whole feature, so errors about its points would only mislead.
            errors = [e for e in errors if e not in mine] + whole
            continue
        previous = None
        bad = {pointer for pointer, _ in mine}
        for position, stamp in enumerate(feature["properties"]["timestamps_us"]):
            point = f"{base}/geometry/coordinates/{position}"
            time = f"{base}/properties/timestamps_us/{position}"
            if time in bad or any((p + "/").startswith(point + "/") for p in bad):
                previous = None
            elif previous is not None and int(stamp) <= previous:
                errors.append((time, "track timestamps must strictly increase within a feature"))
                previous = None
            else:
                previous = int(stamp)
    return errors


def validate(source: Path) -> list[Issue]:
    """Validate one input the way the reviewer reads it: a bundle, its manifest, or a bare CSV."""
    source = source.resolve()
    if not (source.is_dir() or source.name == "manifest.json"):
        return check_telemetry(source)
    root = source if source.is_dir() else source.parent
    try:
        manifest = _read_json(root / "manifest.json")
        errors = check(manifest, load_schema("manifest"))
    except (OSError, ValueError, RecursionError) as error:
        return [Issue("error", "manifest.json", "", _reason(error))]
    issues = [Issue("error", "manifest.json", pointer, message) for pointer, message in errors]
    if not isinstance(manifest, dict):
        return issues

    if "telemetry" in manifest and not any(pointer == "/telemetry" for pointer, _ in errors):
        try:
            issues += check_telemetry(_bundle_path(root, manifest["telemetry"]))
        except (OSError, ValueError) as error:
            issues.append(Issue("error", "manifest.json", "/telemetry", _reason(error)))

    for name in ARTIFACTS:
        if name not in manifest:
            continue
        try:
            path = _bundle_path(root, manifest[name])
        except (OSError, ValueError) as error:
            issues.append(Issue("warning", "manifest.json", f"/{name}", _reason(error), name))
            continue
        relative = path.relative_to(root).as_posix()
        try:
            data = _read_json(path)
            found = _check_track(data) if name == "track" else check(data, load_schema(name))
        except (OSError, ValueError, RecursionError) as error:
            found = [("", f"unreadable: {_reason(error)}")]
        issues += [Issue("warning", relative, pointer, message, name) for pointer, message in found]
    return issues


def run_corpus(corpus: Path) -> int:
    """Check that every fixture passes or fails as its expected.json says."""
    cases = sorted(path for path in corpus.iterdir() if path.is_dir())
    wrong = 0
    for case in cases:
        expected = json.loads((case / "expected.json").read_text(encoding="utf-8"))
        issues = validate(case / expected.get("input", "."))
        verdict = "error" if any(issue.severity == "error" for issue in issues) else "ok"
        agrees = verdict == expected["verdict"]
        wrong += not agrees
        print(f"{case.name}: {verdict}{'' if agrees else ' (expected ' + expected['verdict'] + ')'}")
        for issue in issues:
            print(f"  {issue}")
    return 1 if wrong or not cases else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate an offline review bundle.")
    parser.add_argument("input", type=Path, help="bundle directory, manifest.json or legacy CSV")
    parser.add_argument(
        "--corpus", action="store_true", help="input is a fixture directory; compare each case with its expected.json"
    )
    args = parser.parse_args(argv)
    if args.corpus:
        return run_corpus(args.input)
    issues = validate(args.input)
    for issue in issues:
        print(issue)
    errors = sum(issue.severity == "error" for issue in issues)
    print(f"{args.input}: {errors} error(s), {len(issues) - errors} warning(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
