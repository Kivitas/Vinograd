#!/usr/bin/env python3
"""Record telemetry CSV into SQLite (schemas/sql/sqlite_schema.sql).

Column names/order come from generated_fields.py (generated from
schemas/telemetry.fields.json), so this tool cannot drift from the
C++/Rust/Go/Java/TypeScript contract.

Quarantine policy: a row failing finiteness or range validation is not
inserted into `telemetry`; it is counted and reported. Corrupt input
stays visible in the run summary instead of silently poisoning
historical queries.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import sqlite3
import sys
import time

import generated_actuator as act
from generated_fields import COLUMNS, FLOAT_BOUNDS, HEADER, INT_BOUNDS, SCHEMA_VERSION

HERE = os.path.dirname(os.path.abspath(__file__))
SCHEMA = os.path.join(HERE, "..", "schemas", "sql", "sqlite_schema.sql")

# All CSV columns are stored verbatim; scenario_id is the only extra key.
TELEMETRY_COLUMNS = list(COLUMNS)


def row_is_valid(row: dict) -> tuple[bool, str]:
    """Validate one CSV row against the generated schema bounds."""
    for name, (_idx, lo, hi) in FLOAT_BOUNDS.items():
        try:
            v = float(row[name])
        except (KeyError, TypeError, ValueError):
            return False, f"{name}:not_numeric"
        if not math.isfinite(v):
            return False, f"{name}:non_finite"
        if v < lo or v > hi:
            return False, f"{name}:out_of_range"
    for name, (_idx, lo, hi) in INT_BOUNDS.items():
        try:
            v = int(row[name])
        except (KeyError, TypeError, ValueError):
            return False, f"{name}:not_integer"
        if v < lo or v > hi:
            return False, f"{name}:out_of_range"
    return True, ""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("csv_path")
    ap.add_argument("--db", default=os.path.join("storage", "telemetry.sqlite"))
    ap.add_argument("--scenario-name", default="demo")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--region", default="")
    ap.add_argument("--actuator", default=None, help="actuator CSV for the same mission (guidance experiment)")
    ap.add_argument("--integrity-check", action="store_true", help="run SQLite integrity_check after insert")
    args = ap.parse_args(argv)

    os.makedirs(os.path.dirname(os.path.abspath(args.db)) or ".", exist_ok=True)
    conn = sqlite3.connect(args.db)

    # Refuse to write into a pre-v2 database instead of failing deep inside
    # CREATE INDEX with an opaque "no such column". Archiving/upgrading old
    # runs is an operator decision, not something this tool should guess.
    existing = [row[1] for row in conn.execute("PRAGMA table_info(telemetry)")]
    if existing and "sys_state" not in existing:
        print(
            json.dumps(
                {
                    "error": "incompatible_db_schema",
                    "db": args.db,
                    "hint": "database predates schema 2.0; move it aside or record to a new path",
                }
            ),
            file=sys.stderr,
        )
        return 2

    with open(SCHEMA, encoding="utf-8") as fh:
        conn.executescript(fh.read())

    inserted = quarantined = 0
    reasons: dict[str, int] = {}
    with open(args.csv_path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        header = ",".join(reader.fieldnames or [])
        if header != HEADER:
            print(
                json.dumps({"error": "header_mismatch", "schema_version": SCHEMA_VERSION, "got": header}),
                file=sys.stderr,
            )
            return 2
        cur = conn.execute(
            "INSERT INTO scenarios(name,seed,region,created_at_us) VALUES(?,?,?,?)",
            (args.scenario_name, args.seed, args.region, time.time_ns() // 1000),
        )
        scenario_id = cur.lastrowid

        placeholders = ",".join("?" for _ in range(1 + len(TELEMETRY_COLUMNS)))
        sql = f"INSERT INTO telemetry(scenario_id,{','.join(TELEMETRY_COLUMNS)}) VALUES({placeholders})"
        batch: list[tuple] = []
        for row in reader:
            ok, reason = row_is_valid(row)
            if not ok:
                quarantined += 1
                reasons[reason] = reasons.get(reason, 0) + 1
                continue
            values: list[float | int] = [scenario_id]
            for name in TELEMETRY_COLUMNS:
                values.append(int(row[name]) if name in INT_BOUNDS else float(row[name]))
            batch.append(tuple(values))
            if len(batch) >= 2000:
                # Commit per batch: a killed process must leave durable
                # progress rather than rolling back the whole run.
                conn.executemany(sql, batch)
                conn.commit()
                inserted += len(batch)
                batch.clear()
        if batch:
            conn.executemany(sql, batch)
            inserted += len(batch)
        conn.commit()

    # Actuator commands: applied values after interlocks, one row per record.
    actuator_inserted = 0
    actuator_error = None
    if args.actuator:
        try:
            with open(args.actuator, newline="", encoding="utf-8") as afh:
                areader = csv.DictReader(afh)
                if ",".join(areader.fieldnames or []) != act.HEADER:
                    actuator_error = "actuator_header_mismatch"
                else:
                    asql = (
                        f"INSERT OR REPLACE INTO actuator_commands(scenario_id,"
                        f"{','.join(act.COLUMNS)}) VALUES("
                        f"{','.join('?' for _ in range(1 + len(act.COLUMNS)))})"
                    )
                    abatch = []
                    for row in areader:
                        vals = [scenario_id]
                        for name in act.COLUMNS:
                            vals.append(int(row[name]) if name in act.INT_BOUNDS else float(row[name]))
                        abatch.append(tuple(vals))
                        if len(abatch) >= 2000:
                            conn.executemany(asql, abatch)
                            conn.commit()
                            actuator_inserted += len(abatch)
                            abatch.clear()
                    if abatch:
                        conn.executemany(asql, abatch)
                        actuator_inserted += len(abatch)
                    conn.commit()
        except (OSError, ValueError, KeyError) as exc:
            actuator_error = f"actuator_import_failed:{exc}"

    conn.execute(
        "INSERT INTO audit_log(timestamp_us,actor,action,detail) VALUES(?,?,?,?)",
        (
            time.time_ns() // 1000,
            "record_sqlite.py",
            "record",
            f"scenario={args.scenario_name} inserted={inserted} quarantined={quarantined}",
        ),
    )
    conn.commit()

    integrity = None
    if args.integrity_check:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]

    print(
        json.dumps(
            {
                "scenario_id": scenario_id,
                "inserted": inserted,
                "quarantined": quarantined,
                "quarantine_reasons": reasons,
                "actuator_inserted": actuator_inserted,
                "actuator_error": actuator_error,
                "db": args.db,
                "schema_version": SCHEMA_VERSION,
                "integrity_check": integrity,
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
