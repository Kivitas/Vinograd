#!/usr/bin/env python3
"""Review local synthetic telemetry and export reports without device or network access.

An export first builds one report object, writes it as report.json (validated against
schemas/report.schema.json), and renders CSV, Markdown and PDF from that object alone.

Exports are reproducible: the same recording and options give byte-identical files. The
"generated" date (also the PDF CreationDate, ModDate and ID) never comes from the clock.
It is SOURCE_DATE_EPOCH when that is set. Otherwise it is a placeholder derived from the
SHA-256 of the imported recording: 2000-01-01 UTC plus the hash modulo 20 years. It tells
two recordings apart but says nothing about when anything happened, and the human
formats label it as such.
"""

from __future__ import annotations

import argparse
import base64
from bisect import bisect_left, bisect_right
import csv
from datetime import UTC, datetime, timedelta
import hashlib
from html.parser import HTMLParser
from io import StringIO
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

from report import REPORT_SCHEMA, validate_schema, write_pdf_lines


TEMPLATE = Path(__file__).with_name("offline_review") / "viewer.html"
SCHEMA_PATH = Path(__file__).resolve().parents[1] / "schemas" / "telemetry.fields.json"
VERSION = 1


def app_version() -> str:
    """Application version from the sibling VERSION file, or "unknown" in a standalone package."""
    try:
        return (Path(__file__).resolve().parents[1] / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return "unknown"
UNIT_FACTORS = {"m/s": 1.0, "km/h": 3.6}
DEFAULT_KEEP = 3
# Pages embed raw samples up to this many rows; above it only reduced levels.
RAW_EMBED_LIMIT = 20_000
# M4 is pixel-exact (first, min, max, last per column) and needs ~4 points per
# column. The coarsest level uses this many columns; finer levels are x4 steps.
M4_COARSE_COLUMNS = 1000
REPORT_FILES = ("report.json", "report.csv", "report.md", "report.pdf")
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
    try:
        path = (root / value).resolve()
    except (OSError, RuntimeError) as error:  # before 3.13 a symlink loop is a RuntimeError
        raise ReviewError("artifact path cannot be resolved") from error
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
    artifact_paths: dict[str, str] = {}
    if is_bundle:
        for field in ("telemetry", "events", "status", "track"):
            value = manifest.get(field)
            if isinstance(value, str):
                artifact_paths[field] = value
    integrity = (
        verify_integrity(root, manifest, artifact_paths) if is_bundle
        else {"status": "unverified",
              "message": "A bare CSV has no manifest checksum map; integrity is unverified.",
              "files": []}
    )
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
            # Name the file, not its absolute path: reports must not depend on where the bundle sits.
            reason = (f"{error.strerror}: {Path(str(error.filename)).name}"
                      if isinstance(error, OSError) and error.filename else str(error))
            warnings.append(f"Optional {field} artifact unreadable: {reason}")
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
        "integrity": integrity,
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


def verify_integrity(root: Path, manifest: dict[str, Any], paths: dict[str, str]) -> dict[str, Any]:
    """Check the optional manifest ``files`` SHA-256 map against the bundle files."""
    files = manifest.get("files")
    entries: list[dict[str, Any]] = []
    if not isinstance(files, dict):
        for rel in paths.values():
            entries.append({"path": rel, "status": "unverified"})
        return {
            "status": "unverified",
            "message": "Manifest has no files checksum map; bundle integrity is unverified.",
            "files": entries,
        }
    status = "verified"
    for rel in paths.values():
        expected = files.get(rel)
        if not isinstance(expected, str) or len(expected) != 64:
            entries.append({"path": rel, "status": "unverified"})
            if status == "verified":
                status = "unverified"
            continue
        try:
            digest = hashlib.sha256(bundle_file(root, rel).read_bytes()).hexdigest()
        except (OSError, ReviewError):
            digest = ""
        if digest == expected.lower():
            entries.append({"path": rel, "status": "verified"})
        else:
            entries.append({"path": rel, "status": "mismatch",
                            "expected": expected.lower(), "actual": digest})
            status = "mismatch"
    messages = {
        "verified": "All listed files match their SHA-256 checksums.",
        "unverified": "Some files are not listed in the manifest checksum map; integrity is unverified.",
        "mismatch": "At least one file does not match its manifest SHA-256 checksum.",
    }
    return {"status": status, "message": messages[status], "files": entries}


def channel_summary(times: list[float], channel: dict[str, Any]) -> dict[str, Any]:
    """Summary computed from the original samples, never from a reduced level."""
    values = channel["samples"]
    valid = [(index, value) for index, value in enumerate(values) if value is not None]
    if not valid:
        return {"min": None, "max": None, "mean": None, "valid": 0, "missing": len(values),
                "min_time_s": None, "max_time_s": None}
    low = min(valid, key=lambda pair: pair[1])
    high = max(valid, key=lambda pair: pair[1])
    return {
        "min": low[1], "max": high[1],
        "mean": statistics.fmean(value for _, value in valid),
        "valid": len(valid), "missing": len(values) - len(valid),
        "min_time_s": times[low[0]], "max_time_s": times[high[0]],
    }


def m4_indices(x: list[float], y: list[float], columns: int) -> list[int]:
    """Return M4 indices: first, min, max and last per pixel column, in order."""
    n = len(x)
    if columns <= 0 or n <= columns * 4 or n < 3:
        return list(range(n))
    chosen: list[int] = []
    x0, x1 = x[0], x[-1]
    span = x1 - x0
    scale = (columns - 1) / span if span > 0 else 0.0

    def column_of(index: int) -> int:
        return round((x[index] - x0) * scale) if span > 0 else 0

    start = 0
    while start < n:
        column = column_of(start)
        stop, low, high = start, start, start
        while stop < n and column_of(stop) == column:
            if y[stop] < y[low]:
                low = stop
            if y[stop] > y[high]:
                high = stop
            stop += 1
        chosen.extend(sorted({start, low, high, stop - 1}))
        start = stop
    return chosen


def reduced_series(times: list[float], samples: list[float | None], columns: int) -> dict[str, list[Any]]:
    """Reduce one channel to M4 columns per contiguous finite segment.

    A gap (a run of missing samples) is stored as an explicit null point at
    the next recorded time so the chart breaks the line there.
    """
    t_out: list[float] = []
    v_out: list[float | None] = []
    n = len(times)
    span_total = (times[-1] - times[0]) if n > 1 else 0.0
    index = 0
    while index < n:
        if samples[index] is None:
            index += 1
            continue
        start = index
        while index < n and samples[index] is not None:
            index += 1
        stop = index
        t_seg = times[start:stop]
        v_seg = [v for v in samples[start:stop] if v is not None]
        if span_total > 0:
            seg_cols = max(1, round(columns * (t_seg[-1] - t_seg[0] or span_total) / span_total))
        else:
            seg_cols = columns
        for i in m4_indices(t_seg, v_seg, seg_cols):
            t_out.append(round(t_seg[i], 6))
            v_out.append(v_seg[i])
        if stop < n:
            # find the next recorded value to anchor the gap break
            nxt = stop
            while nxt < n and samples[nxt] is None:
                nxt += 1
            if nxt < n:
                t_out.append(round(times[nxt], 6))
                v_out.append(None)
    return {"t": t_out, "v": v_out}


def build_levels(times: list[float], channels: list[dict[str, Any]], rows: int) -> list[dict[str, Any]]:
    """Export-time pyramid levels, coarsest first. Empty for small recordings."""
    if rows <= 2_000:
        return []
    columns_list = [M4_COARSE_COLUMNS]
    while columns_list[-1] * 4 < rows and len(columns_list) < 3:
        columns_list.append(columns_list[-1] * 4)
    return [
        {"columns": columns,
         "channels": {ch["key"]: reduced_series(times, ch["samples"], columns) for ch in channels}}
        for columns in columns_list
    ]


def view_payload(data: dict[str, Any]) -> dict[str, Any]:
    """The JSON embedded in the review page: summaries, levels, integrity."""
    payload = dict(data)
    times = data["times"]
    payload["summary"] = {ch["key"]: channel_summary(times, ch) for ch in data["channels"]}
    payload["integrity"] = data.get("integrity") or {
        "status": "unverified", "message": "Bundle integrity was not checked.", "files": [],
    }
    rows = len(times)
    raw = rows <= RAW_EMBED_LIMIT
    payload["raw_embedded"] = raw
    payload["levels"] = build_levels(times, data["channels"], rows)
    if not raw:
        payload["times"] = []
        payload["timestamps_us"] = []
        payload["sequences"] = []
        payload["gaps"] = []
        payload["channels"] = [
            {"key": ch["key"], "label": ch["label"], "unit": ch["unit"], "samples": []}
            for ch in data["channels"]
        ]
    return payload


def compare_payload(base: dict[str, Any], other: dict[str, Any]) -> dict[str, Any]:
    """Both runs aligned at t=0, reduced for overlay. The browser parses no files."""
    runs = []
    for run in (base, other):
        rows = len(run["times"])
        raw = rows <= 2_000
        channels = {
            ch["key"]: ({"t": [round(t, 6) for t in run["times"]], "v": list(ch["samples"])}
                        if raw else reduced_series(run["times"], ch["samples"], M4_COARSE_COLUMNS))
            for ch in run["channels"]
        }
        runs.append({
            "title": run["title"],
            "raw": raw,
            "channels": channels,
            "summary": {ch["key"]: channel_summary(run["times"], ch) for ch in run["channels"]},
        })
    return {"alignment": "t0", "runs": runs}


def strip_location(data: dict[str, Any]) -> dict[str, Any]:
    """Return a copy with the recorded track and its attribution removed."""
    stripped = dict(data)
    stripped["track"] = None
    stripped["track_attribution"] = "Location stripped"
    stripped["artifacts"] = {**data["artifacts"], "track": "Removed (--strip-location)"}
    stripped["warnings"] = [*data["warnings"], "Track coordinates were removed (--strip-location)."]
    if "compare" in stripped:
        stripped["compare"] = None
    return stripped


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
    page = template.replace(DATA_MARKER, embed_json(view_payload(data)))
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


def content_digest(data: dict[str, Any]) -> tuple[str, str]:
    """Return the canonical JSON of an imported recording and its SHA-256."""
    payload = json.dumps(data, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return payload, hashlib.sha256(payload.encode("utf-8")).hexdigest()


def generated_stamp(digest: str) -> dict[str, str]:
    """Date a report without reading the clock; the module docstring explains the choice."""
    base = datetime(1970, 1, 1, tzinfo=UTC)
    value = os.environ.get("SOURCE_DATE_EPOCH", "")
    if value:
        # 253402300799 is the last second of year 9999.
        if not (value.isascii() and value.isdecimal() and int(value) <= 253_402_300_799):
            raise ReviewError("SOURCE_DATE_EPOCH must be a whole number of seconds from 1970 to year 9999")
        seconds, basis = int(value), "source_date_epoch"
    else:
        # 946684800 is 2000-01-01; 631152000 seconds are the following 20 years.
        seconds, basis = 946_684_800 + int(digest, 16) % 631_152_000, "content_hash"
    moment = base + timedelta(seconds=seconds)
    return {"utc": moment.strftime("%Y-%m-%dT%H:%M:%SZ"), "basis": basis}


def build_report(data: dict[str, Any], start: float | None, end: float | None, speed_unit: str) -> dict[str, Any]:
    """Collect everything any export format shows. This is the content of report.json."""
    start, end, count, metrics = summarize(data, start, end, speed_unit)
    digest = content_digest(data)[1]

    def in_window(field: str, keys: tuple[str, ...]) -> list[dict[str, Any]]:
        return [
            {"time_s": row["time"], "timestamp_us": row["timestamp_us"], **{key: row[key] for key in keys}}
            for row in data[field] if start <= row["time"] <= end
        ]

    return {
        "report_version": VERSION,
        "content_sha256": digest,
        "generated": generated_stamp(digest),
        "title": data["title"],
        "provenance": data["provenance"],
        "telemetry_schema": data["telemetry_schema"],
        "bundle_version": data["bundle_version"],
        "origin_us": data["origin_us"],
        "window": {"start_s": start, "end_s": end, "duration_s": end - start},
        "records": count,
        "vertical_speed_unit": speed_unit,
        "ground_speed": None,
        "airspeed": None,
        "fuel_quantity": None,
        "artifacts": dict(data["artifacts"]),
        "channels": [
            {"key": channel["key"], **metric} for channel, metric in zip(data["channels"], metrics, strict=True)
        ],
        "events": in_window("events", ("label",)),
        "status": None if data["status"] is None else in_window("status", ("source", "status", "note")),
        "warnings": list(data["warnings"]),
    }


# Renderers take the report object and nothing else, and name every key they read so that
# the key order of a parsed report.json (sorted) cannot change their output.
METRIC_KEYS = ("metric", "unit", "valid", "missing", "min", "min_time_s", "max", "max_time_s", "mean")
HEADERS = ("Channel", "Unit", "Valid", "Missing", "Minimum", "Min time (s)", "Maximum", "Max time (s)", "Mean")


def report_metadata(report: dict[str, Any]) -> list[tuple[str, object]]:
    generated = report["generated"]
    note = " (placeholder from recording content, not the export time)"
    window = report["window"]
    return [
        ("Generated (UTC)", generated["utc"] + (note if generated["basis"] == "content_hash" else "")),
        ("Report version", report["report_version"]),
        ("Telemetry schema", report["telemetry_schema"]),
        ("Bundle version", report["bundle_version"]),
        ("Source", report["provenance"]),
        ("Time origin (UTC epoch microseconds)", report["origin_us"]),
        ("Window start (s)", window["start_s"]),
        ("Window end (s)", window["end_s"]),
        ("Window duration (s)", window["duration_s"]),
        ("Records in window", report["records"]),
        ("Vertical speed unit", report["vertical_speed_unit"]),
        ("Ground speed", report["ground_speed"]),
        ("Airspeed", report["airspeed"]),
        ("Fuel quantity", report["fuel_quantity"]),
        *((f"Artifact {name}", report["artifacts"][name]) for name in ("telemetry", "events", "status", "track")),
    ]


def report_entries(report: dict[str, Any]) -> list[tuple[str, list[tuple[object, list[str]]]]]:
    """Events and status rows as (heading, [(time, details)])."""
    return [
        (heading, [(row["time_s"], [row[key] for key in keys if row[key]]) for row in report[field] or []])
        for heading, field, keys in (
            ("Recorded events", "events", ("label",)),
            ("Mock status fixture", "status", ("source", "status", "note")),
        )
    ]


def render_csv(report: dict[str, Any]) -> str:
    window = report["window"]
    shared = {
        "report_version": report["report_version"],
        "telemetry_schema": report["telemetry_schema"],
        "bundle_version": report["bundle_version"],
        "origin_us": report["origin_us"],
        "window_start_s": window["start_s"],
        "window_end_s": window["end_s"],
        "window_duration_s": window["duration_s"],
        "records": report["records"],
    }
    target = StringIO(newline="")
    writer = csv.DictWriter(target, fieldnames=[*METRIC_KEYS, *shared])
    writer.writeheader()
    for row in report["channels"]:
        writer.writerow({key: plain(value) for key, value in ({k: row[k] for k in METRIC_KEYS} | shared).items()})
    return target.getvalue()


def render_markdown(report: dict[str, Any]) -> str:
    lines = [f"# {md(report['title'])}", ""]
    lines.extend(f"- {key} — {md(value)}" for key, value in report_metadata(report))
    lines.extend(["", "## Recorded channels", "", "| " + " | ".join(HEADERS) + " |",
                  "| " + " | ".join("---" for _ in HEADERS) + " |"])
    lines.extend("| " + " | ".join(md(row[key]) for key in METRIC_KEYS) + " |" for row in report["channels"])
    for heading, entries in report_entries(report):
        lines.extend(["", f"## {heading}", ""])
        if not entries:
            lines.append("No entries in the selected interval.")
        lines.extend(f"- {plain(time)} s — " + " / ".join(map(md, details)) for time, details in entries)
    if report["warnings"]:
        lines.extend(["", "## Import warnings", ""])
        lines.extend(f"- {md(warning)}" for warning in report["warnings"])
    return "\n".join(lines) + "\n"


def render_pdf(report: dict[str, Any], target: Path) -> None:
    lines = [plain(report["title"]), ""]
    lines.extend(f"{key} - {plain(value)}" for key, value in report_metadata(report))
    lines.extend(["", "Recorded channels"])
    for row in report["channels"]:
        lines.extend([
            f"{plain(row['metric'])} ({row['unit']}) - {row['valid']} valid, {row['missing']} missing",
            f"  Min {plain(row['min'])} @ {plain(row['min_time_s'])} s, "
            f"max {plain(row['max'])} @ {plain(row['max_time_s'])} s, mean {plain(row['mean'])}",
        ])
    for heading, entries in report_entries(report):
        lines.extend(["", heading])
        if not entries:
            lines.append("No entries in the selected interval.")
        lines.extend(f"{plain(time)} s - " + " / ".join(map(plain, details)) for time, details in entries)
    if report["warnings"]:
        lines.extend(["", "Import warnings", *map(plain, report["warnings"])])
    wrapped = [segment for line in lines for segment in (textwrap.wrap(line, width=86) or [""])]
    date = datetime.strptime(report["generated"]["utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    write_pdf_lines(wrapped, target, date)


def write_export_files(
    data: dict[str, Any], stage: Path, start: float | None, end: float | None, speed_unit: str,
) -> None:
    built = build_report(data, start, end, speed_unit)
    validate_schema(built, REPORT_SCHEMA)
    text = json.dumps(built, allow_nan=False, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    # Render from the parsed file content, so the other formats cannot hold anything it lacks.
    report = json.loads(text)
    # Bytes, so no platform newline translation can change the output.
    (stage / "report.json").write_bytes(text.encode("utf-8"))
    (stage / "report.csv").write_bytes(render_csv(report).encode("utf-8"))
    (stage / "report.md").write_bytes(render_markdown(report).encode("utf-8"))
    render_pdf(report, stage / "report.pdf")


def generation_pattern(output: Path) -> re.Pattern[str]:
    """Match the generation directory names of this export path; group 1 is the sequence number."""
    # Exports made before retention have no sequence number. The suffix is mkdtemp's.
    return re.compile(rf"\.{re.escape(output.name)}-export-(?:([0-9]{{8,}})-)?[a-z0-9_]{{8}}")


def is_generation(path: Path) -> bool:
    """A real directory holding a complete set of report files and nothing else."""
    if path.is_symlink() or not path.is_dir():
        return False
    entries = list(path.iterdir())
    names = {entry.name for entry in entries}
    return ({"report.csv", "report.md", "report.pdf"} <= names <= set(REPORT_FILES)
            and all(not entry.is_symlink() and entry.is_file() for entry in entries))


def prune_exports(output: Path, keep: int) -> list[str]:
    """Delete all but the newest generations; return a warning for each one left by an error."""
    pattern = generation_pattern(output)
    warnings: list[str] = []
    try:
        current = os.readlink(output)
        found = []
        for path in output.parent.iterdir():
            match = pattern.fullmatch(path.name)
            if match and path.name != current and is_generation(path):
                found.append((int(match[1] or -1), path.lstat().st_mtime_ns, path.name, path))
    except OSError as error:
        return [f"Old export generations were not removed: {error}"]
    # The published generation is one of the kept ones and is never a candidate.
    for *_, path in sorted(found, reverse=True)[keep - 1:]:
        try:
            # is_generation() saw only regular files, and unlink never follows a link.
            for entry in path.iterdir():
                entry.unlink()
            path.rmdir()
        except OSError as error:
            warnings.append(f"Old export generation {path.name} was not removed: {error}")
    return warnings


def publish_export(
    data: dict[str, Any], output: Path, start: float | None, end: float | None, speed_unit: str,
    keep: int = DEFAULT_KEEP,
) -> list[str]:
    """Publish a new generation behind the output link, then prune old ones; return warnings."""
    if keep < 1:
        raise ReviewError("keep at least one export generation")
    output.parent.mkdir(parents=True, exist_ok=True)
    prefix = f".{output.name}-export-"
    if output.is_symlink():
        current = os.readlink(output)
        if Path(current).name != current or not current.startswith(prefix):
            raise ReviewError("export destination points to an unmanaged location")
    elif output.exists():
        raise ReviewError("choose a new directory name or a previous Vinograd export")
    pattern = generation_pattern(output)
    matches = (pattern.fullmatch(path.name) for path in output.parent.iterdir())
    sequence = 1 + max((int(match[1]) for match in matches if match and match[1]), default=0)
    stage = Path(tempfile.mkdtemp(prefix=f"{prefix}{sequence:08d}-", dir=output.parent))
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
    return prune_exports(output, keep)


def import_run(data: dict[str, Any], database: Path) -> str:
    payload, digest = content_digest(data)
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


def keep_count(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    view = commands.add_parser("view", help="write a standalone HTML viewer")
    export = commands.add_parser("export", help="publish JSON, CSV, Markdown and PDF, or MCAP/Parquet")
    ingest = commands.add_parser("import", help="save a completed recording in a local SQLite archive")
    for command in (view, export, ingest):
        command.add_argument("input", type=Path, help="bundle directory, manifest.json or legacy CSV")
    view.add_argument("--output", type=Path, required=True)
    view.add_argument("--compare", type=Path,
                      help="second bundle to overlay, aligned at t=0 (parsed here, not in the browser)")
    view.add_argument("--strip-location", action="store_true",
                      help="remove the recorded track from the page before writing it")
    export.add_argument("--output", type=Path, required=True)
    export.add_argument("--format", choices=("report", "mcap", "parquet"), default="report",
                        help="report: JSON/CSV/Markdown/PDF directory (default); "
                             "mcap or parquet: one file for the whole recording")
    export.add_argument("--strip-location", action="store_true",
                        help="remove the recorded track from the report artifacts")
    export.add_argument("--start", type=float, help="start of analysis window in elapsed seconds")
    export.add_argument("--end", type=float, help="end of analysis window in elapsed seconds")
    export.add_argument("--speed-unit", choices=UNIT_FACTORS, default="m/s")
    export.add_argument("--keep", type=keep_count, default=DEFAULT_KEEP,
                        help="export generations to retain, including the new one (default: %(default)s)")
    ingest.add_argument("--database", type=Path, required=True)
    args = parser.parse_args(argv)
    stage = "import recording"
    notices: list[str] = []
    try:
        data = load_bundle(args.input)
        if getattr(args, "strip_location", False):
            data = strip_location(data)
        if getattr(args, "compare", None) is not None:
            stage = "load comparison bundle"
            other = load_bundle(args.compare)
            if getattr(args, "strip_location", False):
                other = strip_location(other)
            data = dict(data, compare=compare_payload(data, other))
        if args.command == "import":
            stage = "save recording"
            destination = protected_destination(args.input, args.database)
            if destination.is_symlink():
                raise ReviewError("choose a database path without a symbolic link")
            result = {"database": str(destination), "digest": import_run(data, destination)}
        else:
            destination = protected_destination(args.input, args.output)
            if args.command == "view":
                stage = "create viewer"
                write_view(data, destination)
                result = {"output": str(destination)}
            elif args.format in ("mcap", "parquet"):
                stage = f"export {args.format}"
                if (args.start is not None or args.end is not None
                        or args.speed_unit != "m/s" or args.keep != DEFAULT_KEEP):
                    raise ReviewError(
                        f"--format {args.format} exports the whole recording; "
                        "do not pass --start, --end, --speed-unit or --keep"
                    )
                from vinograd_extras import write_interchange
                write_interchange(data, destination, args.format, app_version())
                result = {"output": str(destination), "format": args.format}
            else:
                stage = "export report"
                notices = publish_export(data, destination, args.start, args.end, args.speed_unit, args.keep)
                result = {"output": str(destination)}
    except (OSError, ValueError, OverflowError, RuntimeError, csv.Error, sqlite3.Error) as error:
        print(f"vinograd offline: {stage}: {error}", file=sys.stderr)
        return 1
    print(json.dumps({**result, "warnings": data["warnings"] + notices}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
