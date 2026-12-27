#!/usr/bin/env python3
"""Review local synthetic telemetry and export reports without device or network access."""

from __future__ import annotations

import argparse
import base64
from bisect import bisect_left, bisect_right
import csv
import hashlib
from html.parser import HTMLParser
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import statistics
import sys
import tempfile
import textwrap
from typing import Any

from report import write_pdf_lines


TEMPLATE = Path(__file__).with_name("offline_review") / "viewer.html"
SCHEMA_PATH = Path(__file__).resolve().parents[1] / "schemas" / "telemetry.fields.json"
VERSION = 1
UNIT_FACTORS = {"m/s": 1.0, "km/h": 3.6}
CHANNELS = (
    ("altitude_m", "Recorded altitude (reference unspecified)"),
    ("pitch_deg", "Pitch from vertical"),
    ("roll_deg", "Roll"),
    ("gyro_x", "Gyro X"),
    ("gyro_y", "Gyro Y"),
    ("gyro_z", "Gyro Z"),
    ("vertical_speed_mps", "Vertical speed (+up)"),
    ("mach", "Mach"),
    ("thrust_n", "Simulated thrust"),
    ("mass_kg", "Modeled total mass"),
)


class ReviewError(ValueError):
    """An invalid bundle or unsupported review request."""


def read_json(path: Path) -> Any:
    with path.open(encoding="utf-8") as source:
        return json.load(source)


def bundle_file(root: Path, value: object) -> Path:
    if not isinstance(value, str) or not value or Path(value).is_absolute():
        raise ReviewError("artifact paths must be nonempty relative paths")
    path = (root / value).resolve()
    if not path.is_relative_to(root) or path == root:
        raise ReviewError("artifact path leaves the bundle")
    return path


def parse_uint(value: object) -> int:
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int or not 0 <= value < 2**64:
        raise ValueError("expected an unsigned 64-bit integer")
    return value


def finite(value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError("expected a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("expected a finite number")
    return number


def read_telemetry(
    path: Path, fields: dict[str, Any], warnings: list[str],
) -> tuple[list[int], list[int | None], list[bool], list[dict[str, Any]]]:
    timestamps: list[int] = []
    sequences: list[int | None] = []
    gaps: list[bool] = []
    channels: list[dict[str, Any]] = [
        {"key": key, "label": label, "unit": fields[key]["unit"], "samples": []}
        for key, label in CHANNELS
    ]
    invalid_channels = 0
    with path.open(newline="", encoding="utf-8-sig") as source:
        reader = csv.DictReader(source, strict=True)
        header = reader.fieldnames or []
        if "timestamp_us" not in header or len(set(header)) != len(header):
            raise ReviewError(f"{path.name}: expected unique columns including timestamp_us")
        for row in reader:
            try:
                timestamp = parse_uint(row["timestamp_us"])
                seq = parse_uint(row["seq"]) if row.get("seq") not in (None, "") else None
                if timestamps and timestamp <= timestamps[-1]:
                    raise ValueError("timestamps must strictly increase")
                if None in row or any(value is None for value in row.values()):
                    raise ValueError("record does not match the CSV header")
            except ValueError as error:
                raise ReviewError(f"{path.name}:{reader.line_num}: {error}") from error

            previous = sequences[-1] if sequences else None
            gap = previous is not None and seq is not None and seq != previous + 1
            timestamps.append(timestamp)
            sequences.append(seq)
            gaps.append(gap)
            for channel in channels:
                value = row.get(channel["key"])
                try:
                    sample = finite(value) if value not in (None, "") else None
                    field = fields[channel["key"]]
                    if sample is not None and not field["min"] <= sample <= field["max"]:
                        raise ValueError("outside telemetry schema bounds")
                except (ValueError, OverflowError):
                    sample = None
                    invalid_channels += 1
                    if invalid_channels <= 5:
                        warnings.append(
                            f"{path.name}:{reader.line_num}: invalid {channel['key']} shown as unavailable."
                        )
                channel["samples"].append(sample)

    if not timestamps:
        raise ReviewError(f"{path.name}: no telemetry records")
    if invalid_channels > 5:
        warnings.append(f"{path.name}: {invalid_channels} invalid channel values in total.")
    if any(gaps):
        warnings.append(f"Sequence discontinuities occur before {sum(gaps)} recorded samples.")
    return timestamps, sequences, gaps, channels


def display_string(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected nonempty text")
    return value


def read_events(data: object, field: str, origin: int, warnings: list[str]) -> list[dict[str, Any]]:
    if not isinstance(data, list):
        raise ReviewError("expected an array")
    rows = []
    seen = set()
    duplicate_count = 0
    reordered = False
    previous = None
    for line, row in enumerate(data, 1):
        try:
            if not isinstance(row, dict):
                raise ValueError("expected an object")
            timestamp = parse_uint(row.get("timestamp_us"))
            if field == "events":
                details = {"label": display_string(row.get("label"))}
            else:
                details = {key: display_string(row.get(key)) for key in ("source", "status")}
                note = row.get("note", "")
                if not isinstance(note, str):
                    raise ValueError("expected text note")
                details["note"] = note
            identity = (timestamp, *details.values())
            duplicate_count += identity in seen
            seen.add(identity)
            reordered |= previous is not None and timestamp < previous
            previous = timestamp
            rows.append({
                "time": (timestamp - origin) / 1_000_000,
                "timestamp_us": str(timestamp),
                **details,
            })
        except ValueError as error:
            warnings.append(f"{field}, entry {line}: {error}; skipped.")
    if duplicate_count:
        warnings.append(f"{field}: {duplicate_count} duplicate entries retained.")
    if reordered:
        warnings.append(f"{field}: entries shown in timestamp order, with source order for ties.")
    return sorted(rows, key=lambda row: int(row["timestamp_us"]))


def track_segments(data: object, origin: int, gap_times: list[int], warnings: list[str]) -> list[dict[str, Any]]:
    if not isinstance(data, dict) or data.get("type") != "FeatureCollection":
        raise ReviewError("expected a GeoJSON FeatureCollection")
    features = data.get("features")
    if not isinstance(features, list):
        raise ReviewError("expected a GeoJSON features array")
    result = []
    for index, feature in enumerate(features, 1):
        try:
            if not isinstance(feature, dict) or feature.get("type") != "Feature":
                raise ValueError("expected a GeoJSON Feature")
            geometry = feature.get("geometry")
            properties = feature.get("properties") or {}
            if not isinstance(geometry, dict) or not isinstance(properties, dict):
                raise ValueError("expected geometry and properties objects")
            coordinates = geometry.get("coordinates")
            timestamps = properties.get("timestamps_us")
            if geometry.get("type") == "Point":
                coordinates = [coordinates]
                if timestamps is None:
                    timestamps = [properties.get("timestamp_us")]
            elif geometry.get("type") != "LineString":
                raise ValueError("expected Point or LineString")
            if not isinstance(coordinates, list) or not isinstance(timestamps, list):
                raise ValueError("coordinates and timestamps_us are required")
            if len(coordinates) != len(timestamps):
                raise ValueError("coordinate and timestamp counts differ")
        except ValueError as error:
            warnings.append(f"Track feature {index}: {error}; skipped.")
            continue

        segments = []
        segment: list[dict[str, Any]] = []
        previous: int | None = None
        for position, (coords, stamp) in enumerate(zip(coordinates, timestamps, strict=True), 1):
            try:
                timestamp = parse_uint(stamp)
                if not isinstance(coords, list) or len(coords) < 2:
                    raise ValueError("expected [longitude, latitude, altitude?]")
                lon, lat = finite(coords[0]), finite(coords[1])
                alt = finite(coords[2]) if len(coords) > 2 and coords[2] is not None else None
                if not (-180 <= lon <= 180 and -90 <= lat <= 90):
                    raise ValueError("longitude or latitude outside bounds")
                if previous is not None and timestamp <= previous:
                    raise ValueError("track timestamps must strictly increase within a feature")
            except (ValueError, TypeError, OverflowError) as error:
                warnings.append(f"Track feature {index}, point {position}: {error}; path broken.")
                if segment:
                    segments.append(segment)
                segment = []
                previous = None
                continue
            if (segment and previous is not None
                    and bisect_right(gap_times, previous) < bisect_right(gap_times, timestamp)):
                segments.append(segment)
                segment = []
            segment.append({
                "time": (timestamp - origin) / 1_000_000, "timestamp_us": str(timestamp),
                "lon": lon, "lat": lat, "alt": alt,
            })
            previous = timestamp
        if segment:
            segments.append(segment)
        if segments:
            result.append({"segments": segments})
    return result


def load_bundle(source: Path) -> dict[str, Any]:
    """Read a manifest bundle or telemetry CSV into a common analysis model."""
    source = source.resolve()
    root = source if source.is_dir() else source.parent
    is_bundle = source.is_dir() or source.name == "manifest.json"
    manifest = read_json(root / "manifest.json") if is_bundle else {}
    schema = read_json(SCHEMA_PATH)
    schema_version = schema["schema_version"]
    if not isinstance(manifest, dict):
        raise ReviewError("manifest must be an object")
    if is_bundle and (type(manifest.get("version")) is not int or manifest["version"] != VERSION):
        raise ReviewError(f"unsupported bundle version; expected {VERSION}")
    if is_bundle and manifest.get("telemetry_schema") != schema_version:
        raise ReviewError(f"unsupported telemetry schema; expected {schema_version}")
    if manifest.get("time_reference", "utc_epoch_us") != "utc_epoch_us":
        raise ReviewError("unsupported time reference; expected utc_epoch_us")

    telemetry = bundle_file(root, manifest.get("telemetry")) if is_bundle else source
    warnings: list[str] = []
    timestamps, sequences, gaps, channels = read_telemetry(
        telemetry, {field["name"]: field for field in schema["fields"]}, warnings,
    )
    origin = timestamps[0]
    gap_times = [stamp for stamp, gap in zip(timestamps, gaps, strict=True) if gap]
    artifacts = {"telemetry": "Imported recording"}
    optional: dict[str, list[dict[str, Any]] | None] = {}
    for field in ("events", "status", "track"):
        if field not in manifest:
            artifacts[field] = "Absent"
            optional[field] = [] if field == "events" else None
            warnings.append(f"No optional {field} artifact was supplied.")
            continue
        try:
            raw = read_json(bundle_file(root, manifest[field]))
            optional[field] = (
                track_segments(raw, origin, gap_times, warnings) if field == "track"
                else read_events(raw, field, origin, warnings)
            )
            artifacts[field] = "Synthetic fixture" if field == "status" else "Imported recording"
        except (OSError, ValueError, RecursionError) as error:
            warnings.append(f"Optional {field} artifact unreadable: {error}")
            artifacts[field] = "Unreadable"
            optional[field] = [] if field == "events" else None

    title = manifest.get("title", source.name)
    provenance = manifest.get("provenance", "Synthetic recording")
    attribution = manifest.get("track_attribution", "Local coordinate grid")
    return {
        "title": display_string(title),
        "provenance": display_string(provenance),
        "track_attribution": display_string(attribution),
        "telemetry_schema": manifest.get("telemetry_schema", "Legacy CSV (unversioned)"),
        "bundle_version": manifest.get("version"),
        "origin_us": str(origin),
        "timestamps_us": [str(stamp) for stamp in timestamps],
        "times": [(stamp - origin) / 1_000_000 for stamp in timestamps],
        "sequences": [seq if seq is None or seq < 2**53 else str(seq) for seq in sequences],
        "gaps": gaps,
        "channels": channels,
        "warnings": warnings,
        "artifacts": artifacts,
        **optional,
    }


def protected_destination(source: Path, destination: Path) -> Path:
    source = source.resolve()
    if source.name == "manifest.json" and source.is_file():
        source = source.parent
    target = destination.parent.resolve() / destination.name
    if target == source or (source.is_dir() and target.is_relative_to(source)):
        raise ReviewError("choose an output outside the imported recording")
    return target


CSP_MARKER = "__VINOGRAD_CSP__"
DATA_MARKER = "__VINOGRAD_DATA__"
SCRIPT_BLOCK = re.compile(r"<script\b([^>]*)>(.*?)</script\s*>", re.IGNORECASE | re.DOTALL)
STYLE_BLOCK = re.compile(r"<style\b[^>]*>(.*?)</style\s*>", re.IGNORECASE | re.DOTALL)
DATA_BLOCK_TYPE = re.compile(r"""\stype\s*=\s*["']?application/json["']?""", re.IGNORECASE)


def embed_json(data: object) -> str:
    """Serialize data for a <script type="application/json"> block.

    Escaping every <, > and & keeps </script, <!-- and --> sequences out of the block, so
    bundle-derived text cannot end the data element or change how the HTML parser reads it.
    """
    text = json.dumps(data, allow_nan=False, separators=(",", ":"))
    return text.replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")


def csp_hash(text: str) -> str:
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    return "'sha256-" + base64.b64encode(digest).decode("ascii") + "'"


class _MarkupAudit(HTMLParser):
    """Collect start-tag names and attributes outside script and style text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, list[tuple[str, str | None]]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, attrs))

    handle_startendtag = handle_starttag


def content_security_policy(page: str) -> str:
    """Build a hash-based policy for the inline script and style text in the assembled page."""
    scripts = [body for attrs, body in SCRIPT_BLOCK.findall(page) if not DATA_BLOCK_TYPE.search(attrs)]
    styles = STYLE_BLOCK.findall(page)
    if not scripts or not styles:
        raise ReviewError("viewer template must contain an inline script and style")
    return "; ".join([
        "default-src 'none'",
        "script-src " + " ".join(dict.fromkeys(map(csp_hash, scripts))),
        "style-src " + " ".join(dict.fromkeys(map(csp_hash, styles))),
        "img-src data:",
        "font-src data:",
        "connect-src 'none'",
        "base-uri 'none'",
        "form-action 'none'",
    ])


def render_view(data: dict[str, Any]) -> str:
    """Return the standalone review page with embedded data and a hash-based CSP."""
    template = TEMPLATE.read_text(encoding="utf-8")
    for marker in (DATA_MARKER, CSP_MARKER):
        if template.count(marker) != 1:
            raise ReviewError(f"viewer template must have exactly one {marker} placeholder")
    audit = _MarkupAudit()
    audit.feed(template)
    audit.close()
    for tag, attrs in audit.tags:
        for name, _ in attrs:
            if name.startswith("on") or name == "style":
                raise ReviewError(f"viewer template has an inline {name} attribute on <{tag}>; "
                                  "use addEventListener or a class so the CSP can stay hash-based")
    csp_meta = ("meta", [("http-equiv", "Content-Security-Policy"), ("content", CSP_MARKER)])
    if [tag for tag, _ in audit.tags[:2]] != ["html", "head"] or audit.tags[2:3] != [csp_meta]:
        raise ReviewError("the CSP meta element must be the first element in <head>")

    # Hash the final script and style text, after the data has been inserted.
    page = template.replace(DATA_MARKER, embed_json(data))
    return page.replace(CSP_MARKER, content_security_policy(page))


def write_view(data: dict[str, Any], output: Path) -> None:
    page = render_view(data).encode("utf-8")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as stage:
        draft = Path(stage) / output.name
        # Write bytes so no newline translation can change the hashed script text.
        draft.write_bytes(page)
        draft.replace(output)


def summarize(
    data: dict[str, Any], start: float | None, end: float | None, speed_unit: str,
) -> tuple[float, float, int, list[dict[str, Any]]]:
    times = data["times"]
    start = times[0] if start is None else start
    end = times[-1] if end is None else end
    if not (times[0] <= start <= end <= times[-1]):
        raise ReviewError("window must use elapsed seconds within the recording")
    first, stop = bisect_left(times, start), bisect_right(times, end)
    metrics = []
    for channel in data["channels"]:
        values = channel["samples"]
        indices = [index for index in range(first, stop) if values[index] is not None]
        unit = speed_unit if channel["key"] == "vertical_speed_mps" else channel["unit"]
        scale = UNIT_FACTORS[unit] if channel["key"] == "vertical_speed_mps" else 1
        minimum = min(indices, key=values.__getitem__) if indices else None
        maximum = max(indices, key=values.__getitem__) if indices else None
        metrics.append({
            "metric": channel["label"],
            "unit": unit,
            "valid": len(indices),
            "missing": stop - first - len(indices),
            "min": values[minimum] * scale if minimum is not None else None,
            "min_time_s": times[minimum] if minimum is not None else None,
            "max": values[maximum] * scale if maximum is not None else None,
            "max_time_s": times[maximum] if maximum is not None else None,
            "mean": statistics.fmean(values[index] for index in indices) * scale if indices else None,
        })
    return start, end, stop - first, metrics


def plain(value: object) -> str:
    if value is None:
        return "Unavailable"
    if isinstance(value, float):
        return format(value, ".9g")
    return " ".join(str(value).split())


def md(value: object) -> str:
    text = plain(value)
    return "".join(f"\\{char}" if char in "\\`*_{}[]<>()#+!|&~" else char for char in text)


def write_export_files(
    data: dict[str, Any], stage: Path, start: float | None, end: float | None, speed_unit: str,
) -> None:
    start, end, count, metrics = summarize(data, start, end, speed_unit)
    metadata = {
        "Report version": VERSION, "Telemetry schema": data["telemetry_schema"],
        "Bundle version": data["bundle_version"], "Source": data["provenance"],
        "Time origin (UTC epoch microseconds)": data["origin_us"],
        "Window start (s)": start, "Window end (s)": end, "Window duration (s)": end - start,
        "Records in window": count, "Vertical speed unit": speed_unit,
        "Ground speed": None, "Airspeed": None, "Fuel quantity": None,
    }
    metadata.update({f"Artifact {key}": value for key, value in data["artifacts"].items()})
    names = list(metrics[0])
    headers = [
        "Channel", "Unit", "Valid", "Missing", "Minimum", "Min time (s)",
        "Maximum", "Max time (s)", "Mean",
    ]
    csv_metadata = {
        "report_version": VERSION,
        "telemetry_schema": data["telemetry_schema"],
        "bundle_version": data["bundle_version"],
        "origin_us": data["origin_us"],
        "window_start_s": start,
        "window_end_s": end,
        "window_duration_s": end - start,
        "records": count,
    }
    with (stage / "report.csv").open("w", newline="", encoding="utf-8") as target:
        writer = csv.DictWriter(target, fieldnames=[*names, *csv_metadata])
        writer.writeheader()
        for row in metrics:
            writer.writerow({key: plain(value) for key, value in (row | csv_metadata).items()})

    lines = [f"# {md(data['title'])}", ""]
    pdf = [plain(data["title"]), ""]
    for key, value in metadata.items():
        lines.append(f"- {key} — {md(value)}")
        pdf.append(f"{key} - {plain(value)}")
    lines.extend(["", "## Recorded channels", "", "| " + " | ".join(headers) + " |",
                  "| " + " | ".join("---" for _ in headers) + " |"])
    pdf.extend(["", "Recorded channels"])
    for row in metrics:
        lines.append("| " + " | ".join(md(row[key]) for key in names) + " |")
        pdf.extend([
            f"{plain(row['metric'])} ({row['unit']}) - {row['valid']} valid, {row['missing']} missing",
            f"  Min {plain(row['min'])} @ {plain(row['min_time_s'])} s, "
            f"max {plain(row['max'])} @ {plain(row['max_time_s'])} s, mean {plain(row['mean'])}",
        ])

    for heading, field in [("Recorded events", "events"), ("Mock status fixture", "status")]:
        lines.extend(["", f"## {heading}", ""])
        pdf.extend(["", heading])
        rows = [row for row in data[field] or [] if start <= row["time"] <= end]
        if not rows:
            lines.append("No entries in the selected interval.")
            pdf.append(lines[-1])
        for row in rows:
            details = [value for key, value in row.items() if key not in ("time", "timestamp_us") and value]
            lines.append(f"- {plain(row['time'])} s — " + " / ".join(md(value) for value in details))
            pdf.append(f"{plain(row['time'])} s - " + " / ".join(plain(value) for value in details))

    if data["warnings"]:
        lines.extend(["", "## Import warnings", ""])
        pdf.extend(["", "Import warnings"])
        for warning in data["warnings"]:
            lines.append(f"- {md(warning)}")
            pdf.append(plain(warning))
    (stage / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    wrapped = [segment for line in pdf for segment in (textwrap.wrap(line, width=86) or [""])]
    write_pdf_lines(wrapped, stage / "report.pdf")


def publish_export(data: dict[str, Any], output: Path, start: float | None, end: float | None, speed_unit: str) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    prefix = f".{output.name}-export-"
    if output.is_symlink():
        current = os.readlink(output)
        if Path(current).name != current or not current.startswith(prefix):
            raise ReviewError("export destination points to an unmanaged location")
    elif output.exists():
        raise ReviewError("choose a new directory name or a previous Vinograd export")
    stage = Path(tempfile.mkdtemp(prefix=prefix, dir=output.parent))
    published = False
    try:
        write_export_files(data, stage, start, end, speed_unit)
        with tempfile.TemporaryDirectory(dir=output.parent) as links:
            link = Path(links) / "publish"
            link.symlink_to(stage.name, target_is_directory=True)
            link.replace(output)
            published = True
    finally:
        if not published:
            for path in stage.iterdir():
                path.unlink()
            stage.rmdir()


def import_run(data: dict[str, Any], database: Path) -> str:
    payload = json.dumps(data, allow_nan=False, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    database.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(database)
    try:
        with conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS offline_runs "
                "(digest TEXT PRIMARY KEY, title TEXT NOT NULL, payload TEXT NOT NULL)"
            )
            conn.execute(
                "INSERT INTO offline_runs (digest, title, payload) VALUES (?, ?, ?) "
                "ON CONFLICT (digest) DO NOTHING",
                (digest, data["title"], payload),
            )
    finally:
        conn.close()
    return digest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    view = commands.add_parser("view", help="write a standalone HTML viewer")
    export = commands.add_parser("export", help="publish CSV, Markdown and PDF")
    ingest = commands.add_parser("import", help="save a completed recording in a local SQLite archive")
    for command in (view, export, ingest):
        command.add_argument("input", type=Path, help="bundle directory, manifest.json or legacy CSV")
    view.add_argument("--output", type=Path, required=True)
    export.add_argument("--output", type=Path, required=True)
    export.add_argument("--start", type=float, help="start of analysis window in elapsed seconds")
    export.add_argument("--end", type=float, help="end of analysis window in elapsed seconds")
    export.add_argument("--speed-unit", choices=UNIT_FACTORS, default="m/s")
    ingest.add_argument("--database", type=Path, required=True)
    args = parser.parse_args(argv)
    stage = "import recording"
    try:
        data = load_bundle(args.input)
        if args.command == "import":
            stage = "save recording"
            destination = protected_destination(args.input, args.database)
            if destination.is_symlink():
                raise ReviewError("choose a database path without a symbolic link")
            result = {"database": str(destination), "digest": import_run(data, destination)}
        else:
            stage = "create viewer" if args.command == "view" else "export report"
            destination = protected_destination(args.input, args.output)
            if args.command == "view":
                write_view(data, destination)
            else:
                publish_export(data, destination, args.start, args.end, args.speed_unit)
            result = {"output": str(destination)}
    except (OSError, ValueError, OverflowError, RecursionError, csv.Error, sqlite3.Error) as error:
        print(f"vinograd offline: {stage}: {error}", file=sys.stderr)
        return 1
    print(json.dumps({**result, "warnings": data["warnings"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
