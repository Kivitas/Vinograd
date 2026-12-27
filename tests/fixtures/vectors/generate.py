#!/usr/bin/env python3
"""Regenerate the telemetry golden-vector corpus.

Every case is a directory under telemetry/ with input.csv and expected.json.
Rows are built from the schema header (schemas/telemetry.fields.json) and the
first rows of examples/telemetry.csv, so a schema change is one rerun away.

Usage: python3 tests/fixtures/vectors/generate.py
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent / "telemetry"
FIELDS = [f["name"] for f in json.loads((ROOT / "schemas/telemetry.fields.json").read_text())["fields"]]
HEADER = ",".join(FIELDS)
EXAMPLE = (ROOT / "examples/telemetry.csv").read_text().splitlines()
assert EXAMPLE[0] == HEADER, "examples/telemetry.csv header drifted from the schema"
BASE = [line.split(",") for line in EXAMPLE[1:4]]
# Float edges go in gyro_x: a bounded f64 (-2000..2000) that every validator,
# including the Python offline reviewer's channel subset, actually checks.
EDGE_COL = FIELDS.index("gyro_x")


def rows(edit: dict[int, str] | None = None, row: int = 1) -> list[list[str]]:
    out = [list(r) for r in BASE]
    for col, value in (edit or {}).items():
        out[row][col] = value
    return out


def doc(body: list[list[str]], header: str = HEADER, eol: str = "\n") -> str:
    return eol.join([header, *(",".join(r) for r in body)]) + eol


def drop(col: int) -> str:
    keep = [i for i in range(len(FIELDS)) if i != col]
    header = ",".join(FIELDS[i] for i in keep)
    return doc([[r[i] for i in keep] for r in BASE], header=header)


def edge(value: str) -> str:
    return doc(rows({EDGE_COL: value}))


# case -> (input text, expected verdict, reason substring or None, known disagreements, note)
# The verdict is the intended strict-contract answer: a cell is a finite, plain
# ASCII decimal number within schema bounds; anything else rejects the file.
# known_disagreement records what validators do *today* where they differ; it
# documents behaviour for the maintainer and is not an endorsement.
CASES: dict[str, tuple[str, str, str | None, dict[str, str], str]] = {
    "valid-baseline": (doc(rows()), "accept", None, {}, "Three rows from examples/telemetry.csv."),
    "valid-crlf": (doc(rows(), eol="\r\n"), "accept", None, {}, "Baseline with CRLF line endings."),
    "valid-negative-zero": (edge("-0.0"), "accept", None, {}, "-0.0 is a finite in-range value."),
    "valid-denormal": (edge("1e-320"), "accept", None, {}, "Subnormal double; finite and in range."),
    "valid-plus-sign": (edge("+1"), "accept", None, {}, "Explicit leading plus sign."),
    "valid-leading-dot": (edge(".5"), "accept", None, {}, "No digit before the decimal point."),
    "valid-trailing-spaces": (edge("2.5  "), "accept", None,
                              {"go": "reject"},
                              "Whitespace after a number; Go splits after trimming only the whole line."),
    "reject-overflow-1e309": (edge("1e309"), "reject", "gyro_x", {}, "Overflows to +inf."),
    "reject-nan-upper": (edge("NaN"), "reject", "gyro_x", {}, "NaN."),
    "reject-nan-lower": (edge("nan"), "reject", "gyro_x", {}, "nan (lower case)."),
    "reject-infinity": (edge("Infinity"), "reject", "gyro_x", {}, "Infinity spelled out."),
    "reject-msvc-inf": (edge("1.#INF"), "reject", "gyro_x", {}, "MSVC printf infinity."),
    "reject-locale-comma": (edge("1,5"), "reject", None, {}, "Unquoted decimal comma adds a column."),
    "reject-quoted-locale-comma": (edge('"1,5"'), "reject", None, {}, "Quoted decimal comma."),
    "reject-underscore-digits": (edge("1_000"), "reject", "gyro_x",
                                 {"go": "accept", "python": "accept"},
                                 "Digit separator; Go strconv.ParseFloat and Python float() accept it."),
    "reject-fullwidth-digits": (edge("\uff12.\uff15"), "reject", "gyro_x",
                                {"python": "accept"}, "Full-width digits; Python float() accepts them."),
    "reject-empty-cell": (edge(""), "reject", "gyro_x",
                          {"ts": "accept", "python": "accept"},
                          "Empty cell; JS Number('') is 0, the offline reviewer shows it as unavailable."),
    "reject-missing-column": (drop(FIELDS.index("faults")), "reject", None,
                              {"python": "accept"}, "faults column absent from header and rows."),
    "reject-extra-column": (doc([[*r, "0"] for r in BASE], header=HEADER + ",extra"), "reject", None,
                            {"python": "accept"}, "Unknown trailing column."),
    "reject-short-row": (doc([*rows()[:1], BASE[1][:-1]]), "reject", None, {}, "One row lacks its last cell."),
    "reject-empty-file": ("", "reject", None, {"go": "accept"}, "Zero bytes."),
    "reject-header-only": (HEADER + "\n", "reject", None,
                           {"rust": "accept", "ts": "accept", "java": "accept", "go": "accept"},
                           "Header with no records."),
    "reject-timestamp-regression": (doc([BASE[1], [*BASE[0][:1], "2", *BASE[2][2:]]]), "reject", None,
                                    {"java": "accept", "go": "accept"},
                                    "Second timestamp is not strictly greater; Java and Go do not check order."),
}


def main() -> None:
    for name, (text, verdict, reason, known, note) in CASES.items():
        case = OUT / name
        case.mkdir(parents=True, exist_ok=True)
        (case / "input.csv").write_bytes(text.encode("utf-8"))
        expected: dict[str, Any] = {"verdict": verdict, "note": note}
        if reason:
            expected["reason"] = reason
        if known:
            expected["known_disagreement"] = known
        (case / "expected.json").write_text(json.dumps(expected, indent=2) + "\n")
    stale = {p.name for p in OUT.iterdir() if p.is_dir()} - set(CASES)
    if stale:
        raise SystemExit(f"stale cases not in generate.py: {sorted(stale)}")


if __name__ == "__main__":
    main()
