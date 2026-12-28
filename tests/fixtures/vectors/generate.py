#!/usr/bin/env python3
"""Regenerate the telemetry and actuator golden-vector corpora.

Every case is a directory under telemetry/ or actuator/ with input.csv and
expected.json. Telemetry rows are built from the schema header
(schemas/telemetry.fields.json) and the first rows of examples/telemetry.csv;
actuator rows are built from schemas/actuator.fields.json, so a schema change
is one rerun away.

Usage: python3 tests/fixtures/vectors/generate.py
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent / "telemetry"
ACT_OUT = Path(__file__).resolve().parent / "actuator"
ACT_FIELDS = [f["name"] for f in json.loads((ROOT / "schemas/actuator.fields.json").read_text())["fields"]]
ACT_HEADER = ",".join(ACT_FIELDS)
ACT_BASE = [
    ["1000000", "0", "0", "0", "0", "0", "0.0", "0.0", "0.0", "0.0", "0.0", "0.0", "1.0"],
    ["1100000", "1", "2", "3", "1", "0", "10.0", "0.0", "0.0", "0.0", "0.0", "9.8", "2.0"],
    ["1200000", "2", "2", "3", "1", "0", "20.0", "1.0", "0.0", "0.0", "0.0", "9.8", "2.0"],
]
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
    "valid-trailing-spaces": (
        edge("2.5  "),
        "accept",
        None,
        {"go": "reject"},
        "Whitespace after a number; Go splits after trimming only the whole line.",
    ),
    "reject-overflow-1e309": (edge("1e309"), "reject", "gyro_x", {}, "Overflows to +inf."),
    "reject-nan-upper": (edge("NaN"), "reject", "gyro_x", {}, "NaN."),
    "reject-nan-lower": (edge("nan"), "reject", "gyro_x", {}, "nan (lower case)."),
    "reject-infinity": (edge("Infinity"), "reject", "gyro_x", {}, "Infinity spelled out."),
    "reject-msvc-inf": (edge("1.#INF"), "reject", "gyro_x", {}, "MSVC printf infinity."),
    "reject-locale-comma": (edge("1,5"), "reject", None, {}, "Unquoted decimal comma adds a column."),
    "reject-quoted-locale-comma": (edge('"1,5"'), "reject", None, {}, "Quoted decimal comma."),
    "reject-underscore-digits": (
        edge("1_000"),
        "reject",
        "gyro_x",
        {"go": "accept", "python": "accept"},
        "Digit separator; Go strconv.ParseFloat and Python float() accept it.",
    ),
    "reject-fullwidth-digits": (
        edge("\uff12.\uff15"),
        "reject",
        "gyro_x",
        {"python": "accept"},
        "Full-width digits; Python float() accepts them.",
    ),
    "reject-empty-cell": (
        edge(""),
        "reject",
        "gyro_x",
        {"ts": "accept", "python": "accept"},
        "Empty cell; JS Number('') is 0, the offline reviewer shows it as unavailable.",
    ),
    "reject-missing-column": (
        drop(FIELDS.index("faults")),
        "reject",
        None,
        {"python": "accept"},
        "faults column absent from header and rows.",
    ),
    "reject-extra-column": (
        doc([[*r, "0"] for r in BASE], header=HEADER + ",extra"),
        "reject",
        None,
        {"python": "accept"},
        "Unknown trailing column.",
    ),
    "reject-short-row": (doc([*rows()[:1], BASE[1][:-1]]), "reject", None, {}, "One row lacks its last cell."),
    "reject-empty-file": ("", "reject", None, {"go": "accept"}, "Zero bytes."),
    "reject-header-only": (
        HEADER + "\n",
        "reject",
        None,
        {"rust": "accept", "ts": "accept", "java": "accept", "go": "accept"},
        "Header with no records.",
    ),
    "reject-timestamp-regression": (
        doc([BASE[1], [*BASE[0][:1], "2", *BASE[2][2:]]]),
        "reject",
        None,
        {"java": "accept", "go": "accept"},
        "Second timestamp is not strictly greater; Java and Go do not check order.",
    ),
}


def act_single(**changes: str) -> list[list[str]]:
    out = [list(ACT_BASE[0])]
    for field, value in changes.items():
        out[0][ACT_FIELDS.index(field)] = value
    return out


def act_pair(first: dict[str, str], second: dict[str, str]) -> list[list[str]]:
    out = [list(ACT_BASE[0]), list(ACT_BASE[1])]
    for row, changes in enumerate((first, second)):
        for field, value in changes.items():
            out[row][ACT_FIELDS.index(field)] = value
    return out


def act_doc(body: list[list[str]], header: str = ACT_HEADER, eol: str = "\n") -> str:
    return eol.join([header, *(",".join(r) for r in body)]) + eol


# case -> (input text, expected verdict, reason substring or None, known disagreements, note)
ACT_CASES: dict[str, tuple[str, str, str | None, dict[str, str], str]] = {
    "valid-baseline": (act_doc(ACT_BASE), "accept", None, {}, "Three valid actuator records."),
    "valid-crlf": (act_doc(ACT_BASE, eol="\r\n"), "accept", None, {}, "Baseline with CRLF line endings."),
    "reject-empty-file": ("", "reject", "header_mismatch", {}, "Zero bytes; header mismatch on both validators."),
    "reject-header-mismatch": (
        act_doc(ACT_BASE, header=ACT_HEADER.replace("g_load", "gl")),
        "reject",
        "header_mismatch",
        {},
        "Header does not match the actuator schema.",
    ),
    "reject-field-count": (
        act_doc([ACT_BASE[0], ACT_BASE[1][:-1]]),
        "reject",
        "field_count",
        {},
        "One record lacks its last cell.",
    ),
    "reject-empty-throttle": (
        act_doc(act_pair({}, {"throttle_pct": ""})),
        "reject",
        "throttle_pct",
        {},
        "Empty cell must not parse as zero.",
    ),
    "reject-bounds": (act_doc(act_single(g_load="31.0")), "reject", "g_load", {}, "g_load above 30 g."),
    "reject-bad-int": (act_doc(act_single(armed="2")), "reject", "armed", {}, "armed is not 0 or 1."),
    "reject-motion-while-disarmed": (
        act_doc(act_single(throttle_pct="10.0")),
        "reject",
        "motion_while_disarmed",
        {},
        "Throttle while armed=0.",
    ),
    "reject-abort-with-throttle": (
        act_doc(act_single(flight_phase="8", guidance_mode="4", abort="1", throttle_pct="10.0", parachute_pct="100.0")),
        "reject",
        "abort_with_throttle",
        {},
        "Abort must cut throttle.",
    ),
    "reject-abort-without-recovery": (
        act_doc(act_single(flight_phase="8", guidance_mode="4", abort="1", parachute_pct="50.0")),
        "reject",
        "abort_without_recovery",
        {},
        "Abort must deploy full recovery.",
    ),
    "reject-abort-phase-without-flag": (
        act_doc(act_single(flight_phase="8", armed="1")),
        "reject",
        "abort_phase_without_flag",
        {},
        "ABORT phase without abort=1.",
    ),
    "reject-abort-mode-without-flag": (
        act_doc(act_single(guidance_mode="4", armed="1")),
        "reject",
        "abort_mode_without_flag",
        {},
        "ABORT guidance mode without abort=1.",
    ),
    "reject-seq-gap": (
        act_doc(act_pair({}, {"seq": "2"})),
        "reject",
        "seq_gap",
        {},
        "Sequence jumps from 0 to 2.",
    ),
    "reject-timestamp-not-monotonic": (
        act_doc(act_pair({}, {"timestamp_us": "1000000"})),
        "reject",
        "timestamp_not_monotonic",
        {},
        "Equal timestamp on consecutive records.",
    ),
    "reject-throttle-rate": (
        act_doc(act_pair({"armed": "1"}, {"timestamp_us": "1500000", "throttle_pct": "100.0"})),
        "reject",
        "throttle_rate_exceeded",
        {},
        "100 % throttle in 0.5 s is 200 %/s, above the 150 %/s HAL limit.",
    ),
    "reject-servo-rate": (
        act_doc(act_pair({"armed": "1"}, {"tvc_pitch_deg": "15.0"})),
        "reject",
        "rate_exceeded",
        {},
        "15 deg TVC in 0.1 s is 150 deg/s, above the 90 deg/s HAL limit.",
    ),
    "reject-parachute-retraction": (
        act_doc(
            act_pair(
                {"armed": "1", "flight_phase": "6", "parachute_pct": "100.0"},
                {"armed": "1", "flight_phase": "6", "parachute_pct": "50.0", "timestamp_us": "2000000"},
            )
        ),
        "reject",
        "parachute_retracted_in_flight",
        {},
        "Recovery deployment is one-way after full deployment.",
    ),
}


def write_corpus(out: Path, cases: dict[str, tuple[str, str, str | None, dict[str, str], str]]) -> None:
    for name, (text, verdict, reason, known, note) in cases.items():
        case = out / name
        case.mkdir(parents=True, exist_ok=True)
        (case / "input.csv").write_bytes(text.encode("utf-8"))
        expected: dict[str, Any] = {"verdict": verdict, "note": note}
        if reason:
            expected["reason"] = reason
        if known:
            expected["known_disagreement"] = known
        (case / "expected.json").write_text(json.dumps(expected, indent=2) + "\n")
    stale = {p.name for p in out.iterdir() if p.is_dir()} - set(cases)
    if stale:
        raise SystemExit(f"stale cases not in generate.py: {sorted(stale)}")


def main() -> None:
    write_corpus(OUT, CASES)
    write_corpus(ACT_OUT, ACT_CASES)


if __name__ == "__main__":
    main()
