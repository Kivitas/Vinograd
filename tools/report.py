#!/usr/bin/env python3
"""Generate CSV, Markdown and PDF test/telemetry reports.

The PDF writer is intentionally minimal (one Helvetica text page per
section) but structurally correct: it writes a real xref table whose
byte offsets are re-verified against the produced bytes before the file
is accepted. That mechanical check is the honest guarantee we can make
without a PDF viewer; visual layout is not claimed.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from typing import Any


def summary_rows(csv_path: str) -> list[dict[str, Any]]:
    import statistics
    with open(csv_path, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        raise SystemExit("empty telemetry csv")

    def col(name: str) -> list[float]:
        out = []
        for r in rows:
            try:
                v = float(r[name])
            except (KeyError, ValueError):
                continue
            out.append(v)
        return out

    def stat(name: str) -> tuple[float, float, float]:
        v = col(name)
        if not v:
            return (0.0, 0.0, 0.0)
        return (min(v), max(v), statistics.fmean(v))

    table = []
    for name in ("lat_deg", "lon_deg", "altitude_m", "temp_c", "pressure_hpa",
                 "humidity_pct", "vibration_mm_s", "battery_pct",
                 "bus_voltage_v", "cpu_temp_c", "ram_used_pct"):
        lo, hi, mean = stat(name)
        table.append({"metric": name, "min": round(lo, 4),
                      "max": round(hi, 4), "mean": round(mean, 4)})
    fault_rows = sum(1 for r in rows if r.get("faults", "0") not in ("0", ""))
    table.append({"metric": "records", "min": len(rows), "max": len(rows),
                  "mean": len(rows)})
    table.append({"metric": "fault_rows", "min": fault_rows, "max": fault_rows,
                  "mean": fault_rows})
    return table


def write_csv_report(table: list[dict[str, Any]], path: str) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["metric", "min", "max", "mean"])
        w.writeheader()
        w.writerows(table)


def write_markdown(table: list[dict[str, Any]], analysis: dict[str, Any] | None, path: str,
                   title: str) -> None:
    lines = [f"# {title}", "",
             "Simulated aerospace telemetry demonstrator - ground-based only.", "",
             "| metric | min | max | mean |", "|---|---|---|---|"]
    for r in table:
        lines.append(f"| {r['metric']} | {r['min']} | {r['max']} | {r['mean']} |")
    if analysis:
        lines += ["", "## Analytics", "",
                  f"- findings: {analysis.get('finding_count', 0)}",
                  f"- drift: {analysis.get('drift', {}).get('status', 'n/a')}",
                  f"- degradation (heuristic): {analysis.get('maintenance', {}).get('degradation_score', 'n/a')}",
                  f"- advice: {analysis.get('maintenance', {}).get('advice', 'n/a')}"]
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def _pdf_escape(text: str) -> str:
    return text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")


def write_pdf_report(table: list[dict[str, Any]], analysis: dict[str, Any] | None, path: str,
                     title: str) -> None:
    """Write a minimal multi-section PDF and verify its xref offsets."""
    lines: list[str] = [title, ""]
    lines += ["metric                  min            max           mean"]
    for r in table:
        lines.append(f"{r['metric']:<22}{r['min']:>12}{r['max']:>15}{r['mean']:>15}")
    if analysis:
        lines += ["", "ANALYTICS",
                  f"findings: {analysis.get('finding_count', 0)}",
                  f"drift: {analysis.get('drift', {}).get('status', 'n/a')}",
                  f"degradation: {analysis.get('maintenance', {}).get('degradation_score', 'n/a')}",
                  f"advice: {analysis.get('maintenance', {}).get('advice', 'n/a')}"]
    write_pdf_lines(lines, path)


def write_pdf_lines(lines: list[str], path: str | os.PathLike[str]) -> None:
    """Write paginated text to PDF and verify its cross-reference table."""
    # Split into pages of 48 lines; text content uses BT/ET with TL/Td.
    pages = [lines[i:i + 48] for i in range(0, len(lines), 48)] or [["(empty)"]]

    objects: list[bytes] = []
    # 1: Catalog, 2: Pages, then per page: page object + content object.
    kids = []
    for i in range(len(pages)):
        kids.append(f"{3 + i * 2} 0 R")
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(pages)} >>".encode())

    for i, page_lines in enumerate(pages):
        page_num = 3 + i * 2
        content_num = page_num + 1
        stream_parts = ["BT", "/F1 10 Tf", "12 TL", "40 780 Td"]
        for line in page_lines:
            stream_parts.append(f"({_pdf_escape(line)}) Tj T*")
        stream_parts.append("ET")
        stream = "\n".join(stream_parts).encode("latin-1", "replace")
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            f"/Resources << /Font << /F1 << /Type /Font /Subtype /Type1 "
            f"/BaseFont /Helvetica >> >> >> /Contents {content_num} 0 R >>".encode())
        objects.append(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n"
                       + stream + b"\nendstream")

    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for idx, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{idx} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_at = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_at}\n%%EOF\n").encode()

    # Mechanical verification: re-read the xref and confirm each offset
    # actually points at the "<n> 0 obj" header it claims.
    text = bytes(out)
    if not (text.startswith(b"%PDF-1.4") and text.rstrip().endswith(b"%%EOF")):
        raise RuntimeError("pdf header or trailer missing")
    xref_pos = int(text.rsplit(b"startxref\n", 1)[1].split(b"\n", 1)[0])
    xref_block = text[xref_pos:].split(b"\n")
    entries = xref_block[3:3 + len(objects)]
    for idx, entry in enumerate(entries, start=1):
        offset = int(entry.split(b" ")[0])
        expected = f"{idx} 0 obj".encode()
        if not text[offset:offset + len(expected)] == expected:
            raise RuntimeError(f"pdf xref offset mismatch at object {idx}")

    with open(path, "wb") as fh:
        fh.write(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("csv_path")
    ap.add_argument("--analysis", help="JSON from ai/anomaly.py")
    ap.add_argument("--out-prefix", default=os.path.join("build", "report"))
    ap.add_argument("--title", default="Telemetry report")
    args = ap.parse_args(argv)

    analysis = None
    if args.analysis and os.path.exists(args.analysis):
        with open(args.analysis, encoding="utf-8") as fh:
            analysis = json.load(fh)

    table = summary_rows(args.csv_path)
    os.makedirs(os.path.dirname(os.path.abspath(args.out_prefix)) or ".", exist_ok=True)
    csv_path = args.out_prefix + ".csv"
    md_path = args.out_prefix + ".md"
    pdf_path = args.out_prefix + ".pdf"
    write_csv_report(table, csv_path)
    write_markdown(table, analysis, md_path, args.title)
    write_pdf_report(table, analysis, pdf_path, args.title)
    print(json.dumps({"csv": csv_path, "markdown": md_path, "pdf": pdf_path,
                      "metrics": len(table)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
