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
from collections.abc import Callable, Iterator, Sequence
import csv
from datetime import UTC, datetime, timedelta
import hashlib
from html.parser import HTMLParser
from io import StringIO
from itertools import pairwise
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

import downsample
from downsample import ReviewError as ReviewError  # defined there so downsample.py stands alone
from report import REPORT_SCHEMA, validate_schema, write_pdf_lines


TEMPLATE = Path(__file__).with_name("offline_review") / "viewer.html"
SCHEMA_PATH = Path(__file__).resolve().parents[1] / "schemas" / "telemetry.fields.json"
VERSION = 1


def app_version() -> str:
    """Application version from the sibling VERSION file, or "unknown" if absent or malformed."""
    try:
        text = (Path(__file__).resolve().parents[1] / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return "unknown"
    return text if re.fullmatch(r"\d+\.\d+\.\d+", text) else "unknown"


UNIT_FACTORS = {"m/s": 1.0, "km/h": 3.6}
DEFAULT_KEEP = 3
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
    path: Path,
    fields: dict[str, Any],
    warnings: list[str],
) -> tuple[list[int], list[int | None], list[bool], list[dict[str, Any]]]:
    timestamps: list[int] = []
    sequences: list[int | None] = []
    gaps: list[bool] = []
    channels: list[dict[str, Any]] = [
        {"key": key, "label": label, "unit": fields[key]["unit"], "samples": []} for key, label in CHANNELS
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
            rows.append(
                {
                    "time": (timestamp - origin) / 1_000_000,
                    "timestamp_us": str(timestamp),
                    **details,
                }
            )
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
            if (
                segment
                and previous is not None
                and bisect_right(gap_times, previous) < bisect_right(gap_times, timestamp)
            ):
                segments.append(segment)
                segment = []
            segment.append(
                {
                    "time": (timestamp - origin) / 1_000_000,
                    "timestamp_us": str(timestamp),
                    "lon": lon,
                    "lat": lat,
                    "alt": alt,
                }
            )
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
    # Schema 3.0 is a legacy label: older files may lack columns added in 4.0,
    # and those are shown as unavailable. No other schema label loads.
    label = manifest.get("telemetry_schema")
    if is_bundle and (not isinstance(label, str) or label not in (schema_version, "3.0")):
        raise ReviewError(f"unsupported telemetry schema; expected {schema_version} or legacy 3.0")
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
        verify_integrity(root, manifest, artifact_paths)
        if is_bundle
        else {
            "status": "unverified",
            "message": "A bare CSV has no manifest checksum map; integrity is unverified.",
            "files": [],
        }
    )
    warnings: list[str] = []
    timestamps, sequences, gaps, channels = read_telemetry(
        telemetry,
        {field["name"]: field for field in schema["fields"]},
        warnings,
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
                track_segments(raw, origin, gap_times, warnings)
                if field == "track"
                else read_events(raw, field, origin, warnings)
            )
            artifacts[field] = "Synthetic fixture" if field == "status" else "Imported recording"
        except (OSError, ValueError, RecursionError) as error:
            # Name the file, not its absolute path: reports must not depend on where the bundle sits.
            reason = (
                f"{error.strerror}: {Path(str(error.filename)).name}"
                if isinstance(error, OSError) and error.filename
                else str(error)
            )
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
    return "; ".join(
        [
            "default-src 'none'",
            "script-src " + " ".join(dict.fromkeys(map(csp_hash, scripts))),
            "style-src " + " ".join(dict.fromkeys(map(csp_hash, styles))),
            "img-src data:",
            "font-src data:",
            "connect-src 'none'",
            "base-uri 'none'",
            "form-action 'none'",
        ]
    )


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
        if not isinstance(expected, str) or re.fullmatch(r"[0-9a-fA-F]{64}", expected) is None:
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
            entries.append({"path": rel, "status": "mismatch", "expected": expected.lower(), "actual": digest})
            status = "mismatch"
    messages = {
        "verified": "All listed files match their SHA-256 checksums.",
        "unverified": "Some files are not listed in the manifest checksum map; integrity is unverified.",
        "mismatch": "At least one file does not match its manifest SHA-256 checksum.",
    }
    return {"status": status, "message": messages[status], "files": entries}


def strip_location(data: dict[str, Any]) -> dict[str, Any]:
    """Return a copy with the recorded track and its attribution removed."""
    stripped = dict(data)
    stripped["track"] = None
    stripped["track_attribution"] = "Location stripped"
    stripped["artifacts"] = {**data["artifacts"], "track": "Removed (--strip-location)"}
    stripped["warnings"] = [*data["warnings"], "Track coordinates were removed (--strip-location)."]
    return stripped


def checked_template() -> str:
    """Read the viewer template and refuse one that would need a weaker CSP."""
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
                raise ReviewError(
                    f"viewer template has an inline {name} attribute on <{tag}>; "
                    "use addEventListener or a class so the CSP can stay hash-based"
                )
    csp_meta = ("meta", [("http-equiv", "Content-Security-Policy"), ("content", CSP_MARKER)])
    if [tag for tag, _ in audit.tags[:2]] != ["html", "head"] or audit.tags[2:3] != [csp_meta]:
        raise ReviewError("the CSP meta element must be the first element in <head>")
    return template


def assemble_page(template: str, page: dict[str, Any]) -> str:
    # The hash-based policy covers only executable script and style blocks. The JSON
    # data block is excluded by its type and embed_json escapes its markup, so the
    # policy does not depend on the data and needs no copy of the payload. Replace
    # the CSP marker before inserting data so bundle text that equals a marker is
    # never rewritten a second time.
    policy = content_security_policy(template)
    return template.replace(CSP_MARKER, policy).replace(DATA_MARKER, embed_json(page))


# Page data (ADR 0001). The generator decides what the browser receives: per-channel
# {t, v, gaps} arrays at one or more reduced levels, and the raw samples (level "raw") only
# when the whole page then stays within the size budget. Summaries come from raw samples.
PAGE_VERSION = 2
MEGABYTE = 1_000_000
DEFAULT_BUDGET_MB = 16.0  # real recordings; the demo page must stay within 2 MB (tests enforce it)
# ADR 0001 acceptance: at 2000 columns on a 10^5-row noisy channel, MinMaxLTTB differs from the
# full trace on 17-30% of line pixels at 1x bins and 7-13% at 2x bins, over the 5% limit, so the
# page uses M4 at 1x bins (0% mismatch, at most 4 points per column).
PAGE_METHOD = "m4"
PAGE_MULTIPLIER = 1
LEVEL_STEP = 4  # each finer level has 4 x the columns of the one before it
SUMMARY_KEYS = ("valid", "missing", "min", "min_time_s", "max", "max_time_s", "mean")


def points_per_bin(method: str) -> int:
    return 4 if method == "m4" else 1


Level = tuple[dict[str, Any], list[dict[str, Any]]]  # (description, per-channel {t, v, gaps})


def reduced_levels(data: dict[str, Any], method: str, multiplier: int) -> Iterator[Level]:
    """Yield reduced levels, coarsest first, while a level would hold fewer points than raw."""
    times = data["times"]
    breaks = [index for index, gap in enumerate(data["gaps"]) if gap]
    downsample.check_times(times)
    runs = [downsample.segments(times, channel["samples"], breaks, checked=True) for channel in data["channels"]]
    bins = downsample.DESIGN_BINS
    while bins * multiplier * points_per_bin(method) < len(times):
        # Every channel shares the timeline, so the column of each time is worked out once.
        column_of = downsample.column_index(times, bins * multiplier) if method == "m4" else None
        channels = []
        for channel, channel_runs in zip(data["channels"], runs, strict=True):
            samples = channel["samples"]
            reduction = downsample.reduce(
                times,
                samples,
                bins,
                method,
                multiplier,
                runs=channel_runs,
                column_of=column_of,
            )
            channels.append(
                {
                    "t": [times[index] for index in reduction.indices],
                    "v": [samples[index] for index in reduction.indices],
                    "gaps": reduction.gaps,
                }
            )
        yield {"method": method, "bins": bins, "multiplier": multiplier}, channels
        bins *= LEVEL_STEP


def record_quality(times: Sequence[float], sequences: Sequence[int | str | None]) -> dict[str, Any]:
    """Sequence gaps and timestamp problems of a recording; every channel shares these records.

    A sequence gap is a pair of neighbouring records whose numbers are not consecutive, as the
    importer marks them. ``longest_gap`` is the one spanning the most time. load_bundle refuses
    timestamps that do not strictly increase, so a loaded recording has no regressions or
    duplicates; they are counted here so the figures never rest on that assumption.
    """
    gaps = regressions = duplicates = 0
    numbered = False
    longest: dict[str, Any] | None = None
    problem: float | None = None
    for index in range(len(times)):
        number = sequences[index]
        numbered = numbered or number is not None
        if index == 0:
            continue
        before, now = times[index - 1], times[index]
        if now <= before:
            regressions += now < before
            duplicates += now == before
            problem = now if problem is None else problem
        previous = sequences[index - 1]
        if previous is None or number is None or int(number) == int(previous) + 1:
            continue
        gaps += 1
        if longest is None or now - before > longest["duration_s"]:
            longest = {
                "start_s": before,
                "end_s": now,
                "duration_s": now - before,
                "skipped": max(0, int(number) - int(previous) - 1),
            }
    return {
        "sequence_gaps": gaps if numbered else None,
        "longest_gap": longest,
        "timestamp_regressions": regressions,
        "timestamp_duplicates": duplicates,
        "first_timestamp_problem_s": problem,
    }


def sample_rate(times: Sequence[float]) -> tuple[float | None, float | None]:
    """Effective rate (Hz) over these sample times, and the standard deviation of the intervals (ms)."""
    intervals = len(times) - 1
    if intervals < 1 or not times[-1] > times[0]:
        return None, None
    mean = (times[-1] - times[0]) / intervals
    variance = math.fsum((b - a - mean) ** 2 for a, b in pairwise(times)) / intervals
    return 1 / mean, math.sqrt(variance) * 1000


def data_quality(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Per-channel quality figures, computed from every raw sample."""
    times = data["times"]
    shared = record_quality(times, data["sequences"])
    complete_rate: tuple[float | None, float | None] | None = None
    result = []
    for channel in data["channels"]:
        samples = channel["samples"]
        present = [time for time, value in zip(times, samples, strict=True) if not downsample.is_missing(value)]
        missing = len(samples) - len(present)
        if missing:
            rate, jitter = sample_rate(present)
            first = next(t for t, value in zip(times, samples, strict=True) if downsample.is_missing(value))
        else:
            # Channels with no missing value share the record times: work their rate out once.
            complete_rate = sample_rate(present) if complete_rate is None else complete_rate
            rate, jitter = complete_rate
            first = None
        result.append(
            {
                "key": channel["key"],
                "label": channel["label"],
                "samples": len(present),
                "missing": missing,
                "first_missing_s": first,
                "rate_hz": rate,
                "jitter_ms": jitter,
                **shared,
            }
        )
    return result


def compare_summaries(
    data: dict[str, Any],
    first: list[dict[str, Any]],
    second: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Per-channel summaries of two runs and their differences (second minus first)."""
    rows = []
    for channel, a, b in zip(data["channels"], first, second, strict=True):
        rows.append(
            {
                "key": channel["key"],
                "label": channel["label"],
                "a": {key: a[key] for key in SUMMARY_KEYS},
                "b": {key: b[key] for key in SUMMARY_KEYS},
                "delta": {
                    key: None if a[key] is None or b[key] is None else b[key] - a[key]
                    for key in ("valid", "missing", "min", "max", "mean")
                },
            }
        )
    return rows


def page_data(
    data: dict[str, Any],
    levels: list[Level],
    raw: bool,
    summaries: list[dict[str, Any]],
    notes: list[str],
) -> dict[str, Any]:
    times = data["times"]
    descriptions = [{**info, "points": sum(len(channel["t"]) for channel in channels)} for info, channels in levels]
    if raw:
        descriptions.append(
            {
                "method": "raw",
                "bins": None,
                "multiplier": None,
                "points": sum(len(channel["samples"]) for channel in data["channels"]),
            }
        )
    channels = []
    for position, (channel, summary) in enumerate(zip(data["channels"], summaries, strict=True)):
        channel_levels = [level_channels[position] for _, level_channels in levels]
        if raw:
            # Raw samples share the page timeline's t and gaps; null marks a missing value.
            channel_levels.append({"v": channel["samples"]})
        channels.append(
            {
                "key": channel["key"],
                "label": channel["label"],
                "unit": channel["unit"],
                "summary": {key: summary[key] for key in SUMMARY_KEYS},
                "levels": channel_levels,
            }
        )
    return {
        "page_version": PAGE_VERSION,
        "title": data["title"],
        "provenance": data["provenance"],
        "track_attribution": data["track_attribution"],
        "telemetry_schema": data["telemetry_schema"],
        "bundle_version": data["bundle_version"],
        "origin_us": data["origin_us"],
        "records": len(times),
        "start_s": times[0],
        "end_s": times[-1],
        "gap_spans": [[times[index - 1], times[index]] for index, gap in enumerate(data["gaps"]) if gap],
        "timeline": {
            "t": times,
            "sequences": data["sequences"],
            "gaps": [index for index, gap in enumerate(data["gaps"]) if gap],
        }
        if raw
        else None,
        "levels": descriptions,
        "channels": channels,
        "quality": data_quality(data),
        "notes": notes,
        "warnings": data["warnings"],
        "artifacts": data["artifacts"],
        "integrity": data.get("integrity")
        or {
            "status": "unverified",
            "message": "Bundle integrity was not checked.",
            "files": [],
        },
        "events": data["events"],
        "status": data["status"],
        "track": data["track"],
    }


def raw_size_estimate(data: dict[str, Any]) -> int:
    """Approximate bytes the raw level adds, from a prefix of every array."""
    count = len(data["times"])
    sample = min(count, 2000)
    arrays = [data["times"], data["sequences"], *(channel["samples"] for channel in data["channels"])]
    prefix = sum(len(embed_json(values[:sample])) for values in arrays)
    return prefix * count // sample


def select_levels(
    data: dict[str, Any],
    budget: int,
    render: Callable[[list[Level], bool], str],
    method: str,
    multiplier: int,
) -> tuple[str, list[Level], bool]:
    """Choose what one run embeds within ``budget`` bytes of ``render`` output.

    The coarsest reduced level always, then the raw samples if they fit; otherwise as many finer
    reduced levels as fit. Returns the rendered text, the reduced levels and whether raw is in.
    """
    generator = reduced_levels(data, method, multiplier)
    levels = [level for level in [next(generator, None)] if level is not None]
    if not levels:
        return render(levels, True), levels, True
    page, raw = render(levels, False), False
    if len(page.encode("utf-8")) + raw_size_estimate(data) <= budget * 1.1:
        with_raw = render(levels, True)
        if len(with_raw.encode("utf-8")) <= budget:
            page, raw = with_raw, True
    while not raw and len(page.encode("utf-8")) <= budget:
        finer = next(generator, None)
        if finer is None:
            break
        levels.append(finer)
        candidate = render(levels, False)
        if len(candidate.encode("utf-8")) > budget:
            levels.pop()
            break
        page = candidate
    return page, levels, raw


def embedded_levels(levels: list[Level], raw: bool) -> list[dict[str, Any]]:
    return [{"method": info["method"], "bins": info["bins"]} for info, _ in levels] + (
        [{"method": "raw", "bins": None}] if raw else []
    )


def budget_bytes(budget_mb: float) -> int:
    if not (math.isfinite(budget_mb) and budget_mb > 0):
        raise ReviewError("the page budget must be a positive number of megabytes")
    return int(budget_mb * MEGABYTE)


def over_budget_note(size: int, budget_mb: float) -> str:
    return f"This page is {size / MEGABYTE:.1f} MB, over the {budget_mb:g} MB budget."


def build_view(
    data: dict[str, Any],
    budget_mb: float = DEFAULT_BUDGET_MB,
    method: str = PAGE_METHOD,
    multiplier: int = PAGE_MULTIPLIER,
) -> tuple[str, dict[str, Any]]:
    """Return the review page and a description of what it embeds.

    The page holds the coarsest reduced level, then the raw samples if the page stays within
    ``budget_mb``; otherwise as many finer reduced levels as fit.
    """
    budget = budget_bytes(budget_mb)
    template = checked_template()
    summaries = summarize(data, None, None, "m/s")[3]

    def render(levels: list[Level], raw: bool, notes: tuple[str, ...] = ()) -> str:
        return assemble_page(template, page_data(data, levels, raw, summaries, list(notes)))

    page, levels, raw = select_levels(data, budget, render, method, multiplier)
    size = len(page.encode("utf-8"))
    if size > budget:
        page = render(levels, raw, (over_budget_note(size, budget_mb),))
        size = len(page.encode("utf-8"))
    return page, {
        "page_bytes": size,
        "budget_bytes": budget,
        "raw_embedded": raw,
        "levels": embedded_levels(levels, raw),
    }


def build_compare_view(
    data: dict[str, Any],
    other: dict[str, Any],
    budget_mb: float = DEFAULT_BUDGET_MB,
    method: str = PAGE_METHOD,
    multiplier: int = PAGE_MULTIPLIER,
) -> tuple[str, dict[str, Any]]:
    """Return one page holding two runs, aligned on elapsed time.

    Both runs go through the same level selection, each with half of what the budget leaves
    after the viewer itself and the difference table. The second run carries no events, status
    or track: the page shows those for the first run only.
    """
    budget = budget_bytes(budget_mb)
    template = checked_template()
    runs: list[dict[str, Any]] = [data, {**other, "events": [], "status": None, "track": None}]
    summaries = [summarize(run, None, None, "m/s")[3] for run in runs]
    comparison = compare_summaries(data, summaries[0], summaries[1])
    shell = len(assemble_page(template, {"comparison": comparison}).encode("utf-8"))
    share = max(0, (budget - shell) // 2)
    selected: list[tuple[list[Level], bool]] = []
    for run, summary in zip(runs, summaries, strict=True):

        def render(
            levels: list[Level], raw: bool, run: dict[str, Any] = run, summary: list[dict[str, Any]] = summary
        ) -> str:
            return embed_json(page_data(run, levels, raw, summary, []))

        _, levels, raw = select_levels(run, share, render, method, multiplier)
        selected.append((levels, raw))

    def assemble(notes: list[str]) -> str:
        first, second = (
            page_data(run, levels, raw, summary, notes if position == 0 else [])
            for position, (run, summary, (levels, raw)) in enumerate(zip(runs, summaries, selected, strict=True))
        )
        return assemble_page(template, {**first, "compare": second, "comparison": comparison})

    page = assemble([])
    size = len(page.encode("utf-8"))
    if size > budget:
        page = assemble([over_budget_note(size, budget_mb)])
        size = len(page.encode("utf-8"))
    (levels_a, raw_a), (levels_b, raw_b) = selected
    return page, {
        "page_bytes": size,
        "budget_bytes": budget,
        "raw_embedded": raw_a,
        "levels": embedded_levels(levels_a, raw_a),
        "compare": {"raw_embedded": raw_b, "levels": embedded_levels(levels_b, raw_b)},
    }


def render_view(data: dict[str, Any], budget_mb: float = DEFAULT_BUDGET_MB) -> str:
    """Return the standalone review page with embedded data and a hash-based CSP."""
    return build_view(data, budget_mb)[0]


def write_view(
    data: dict[str, Any],
    output: Path,
    budget_mb: float = DEFAULT_BUDGET_MB,
    compare: dict[str, Any] | None = None,
) -> dict[str, Any]:
    html, info = build_view(data, budget_mb) if compare is None else build_compare_view(data, compare, budget_mb)
    page = html.encode("utf-8")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as stage:
        draft = Path(stage) / output.name
        # Write bytes so no newline translation can change the hashed script text.
        draft.write_bytes(page)
        draft.replace(output)
    return info


def summarize(
    data: dict[str, Any],
    start: float | None,
    end: float | None,
    speed_unit: str,
) -> tuple[float, float, int, list[dict[str, Any]]]:
    times = data["times"]
    start = times[0] if start is None else start
    end = times[-1] if end is None else end
    if not (times[0] <= start <= end <= times[-1]):
        raise ReviewError("window must use elapsed seconds within the recording")
    first, stop = bisect_left(times, start), bisect_right(times, end)
    metrics = []
    for channel in data["channels"]:
        # Index 0 of the window is record ``first``; index() finds the earliest extreme.
        window = channel["samples"][first:stop]
        present = [value for value in window if value is not None]
        unit = speed_unit if channel["key"] == "vertical_speed_mps" else channel["unit"]
        scale = UNIT_FACTORS[unit] if channel["key"] == "vertical_speed_mps" else 1
        low = min(present) if present else None
        high = max(present) if present else None
        low_time = times[first + window.index(low)] if present else None
        high_time = times[first + window.index(high)] if present else None
        metrics.append(
            {
                "metric": channel["label"],
                "unit": unit,
                "valid": len(present),
                "missing": len(window) - len(present),
                "min": low * scale if low is not None else None,
                "min_time_s": low_time,
                "max": high * scale if high is not None else None,
                "max_time_s": high_time,
                # A list, not a generator, lets fmean use len() instead of counting: same value, faster.
                "mean": statistics.fmean(present) * scale if present else None,
            }
        )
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


# Longest run of array items encoded into one string while hashing.
DIGEST_BATCH = 4096


def canonical_json(value: object) -> str:
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":"))


def canonical_chunks(value: object) -> Iterator[str]:
    """Yield canonical_json(value) in pieces, so a long recording is never one string.

    Objects must have string keys, as everything load_bundle returns does. Long arrays are
    cut into slices for the C encoder; JSONEncoder.iterencode would bound memory too, but
    it encodes in pure Python and is several times slower.
    """
    if isinstance(value, dict):
        yield "{"
        for position, key in enumerate(sorted(value)):
            yield f"{',' if position else ''}{canonical_json(key)}:"
            yield from canonical_chunks(value[key])
        yield "}"
    elif isinstance(value, list):
        yield "["
        if len(value) > DIGEST_BATCH:
            for start in range(0, len(value), DIGEST_BATCH):
                if start:
                    yield ","
                yield canonical_json(value[start : start + DIGEST_BATCH])[1:-1]
        else:
            # A short array can still hold long ones (channels, track segments).
            for position, item in enumerate(value):
                if position:
                    yield ","
                yield from canonical_chunks(item)
        yield "]"
    else:
        yield canonical_json(value)


def content_sha256(data: dict[str, Any]) -> str:
    """SHA-256 of the canonical JSON of an imported recording, without building that JSON."""
    digest = hashlib.sha256()
    for chunk in canonical_chunks(data):
        digest.update(chunk.encode("utf-8"))
    return digest.hexdigest()


def content_digest(data: dict[str, Any]) -> tuple[str, str]:
    """Return the canonical JSON of an imported recording and its SHA-256."""
    payload = canonical_json(data)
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
    digest = content_sha256(data)

    def in_window(field: str, keys: tuple[str, ...]) -> list[dict[str, Any]]:
        return [
            {"time_s": row["time"], "timestamp_us": row["timestamp_us"], **{key: row[key] for key in keys}}
            for row in data[field]
            if start <= row["time"] <= end
        ]

    return {
        "report_version": VERSION,
        "app_version": app_version(),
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
        ("Application version", report["app_version"]),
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
    lines.extend(
        [
            "",
            "## Recorded channels",
            "",
            "| " + " | ".join(HEADERS) + " |",
            "| " + " | ".join("---" for _ in HEADERS) + " |",
        ]
    )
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
        lines.extend(
            [
                f"{plain(row['metric'])} ({row['unit']}) - {row['valid']} valid, {row['missing']} missing",
                f"  Min {plain(row['min'])} @ {plain(row['min_time_s'])} s, "
                f"max {plain(row['max'])} @ {plain(row['max_time_s'])} s, mean {plain(row['mean'])}",
            ]
        )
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
    data: dict[str, Any],
    stage: Path,
    start: float | None,
    end: float | None,
    speed_unit: str,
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
    return {"report.csv", "report.md", "report.pdf"} <= names <= set(REPORT_FILES) and all(
        not entry.is_symlink() and entry.is_file() for entry in entries
    )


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
    for *_, path in sorted(found, reverse=True)[keep - 1 :]:
        try:
            # is_generation() saw only regular files, and unlink never follows a link.
            for entry in path.iterdir():
                entry.unlink()
            path.rmdir()
        except OSError as error:
            warnings.append(f"Old export generation {path.name} was not removed: {error}")
    return warnings


def publish_export(
    data: dict[str, Any],
    output: Path,
    start: float | None,
    end: float | None,
    speed_unit: str,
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
                "INSERT INTO offline_runs (digest, title, payload) VALUES (?, ?, ?) ON CONFLICT (digest) DO NOTHING",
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


def budget_megabytes(value: str) -> float:
    number = float(value)
    if not (math.isfinite(number) and number > 0):
        raise argparse.ArgumentTypeError("must be a positive number")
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
    view.add_argument(
        "--budget-mb",
        type=budget_megabytes,
        default=DEFAULT_BUDGET_MB,
        help="largest page to write, in MB (10^6 bytes); raw samples are embedded only "
        "if they fit (default: %(default)s)",
    )
    view.add_argument(
        "--compare",
        type=Path,
        metavar="INPUT",
        help="a second recording, drawn dashed over the first on elapsed time; the budget is split between the two",
    )
    view.add_argument(
        "--strip-location",
        action="store_true",
        help="remove the recorded track from the page (and from the --compare run) before writing it",
    )
    export.add_argument("--output", type=Path, required=True)
    export.add_argument(
        "--format",
        choices=("report", "mcap", "parquet"),
        default="report",
        help="report: JSON/CSV/Markdown/PDF directory (default); mcap or parquet: one file for the whole recording",
    )
    export.add_argument(
        "--strip-location", action="store_true", help="remove the recorded track from the report artifacts"
    )
    export.add_argument("--start", type=float, help="start of analysis window in elapsed seconds")
    export.add_argument("--end", type=float, help="end of analysis window in elapsed seconds")
    export.add_argument("--speed-unit", choices=UNIT_FACTORS, default="m/s")
    export.add_argument(
        "--keep",
        type=keep_count,
        default=DEFAULT_KEEP,
        help="export generations to retain, including the new one (default: %(default)s)",
    )
    ingest.add_argument("--database", type=Path, required=True)
    args = parser.parse_args(argv)
    stage = "import recording"
    notices: list[str] = []
    result: dict[str, Any]
    try:
        data = load_bundle(args.input)
        if getattr(args, "strip_location", False):
            data = strip_location(data)
        if args.command == "import":
            stage = "save recording"
            destination = protected_destination(args.input, args.database)
            if destination.is_symlink():
                raise ReviewError("choose a database path without a symbolic link")
            result = {"database": str(destination), "digest": import_run(data, destination)}
        else:
            stage = "create viewer" if args.command == "view" else "export report"
            destination = protected_destination(args.input, args.output)
            result = {"output": str(destination)}
            if args.command == "view":
                other = None
                if args.compare is not None:
                    stage = "import comparison recording"
                    other = load_bundle(args.compare)
                    if args.strip_location:
                        other = strip_location(other)
                    stage = "create viewer"
                    protected_destination(args.compare, args.output)
                    notices = [f"Run B: {warning}" for warning in other["warnings"]]
                result["page"] = write_view(data, destination, args.budget_mb, other)
            elif args.format in ("mcap", "parquet"):
                stage = f"export {args.format}"
                if (
                    args.start is not None
                    or args.end is not None
                    or args.speed_unit != "m/s"
                    or args.keep != DEFAULT_KEEP
                ):
                    raise ReviewError(
                        f"--format {args.format} exports the whole recording; "
                        "do not pass --start, --end, --speed-unit or --keep"
                    )
                from vinograd_extras import write_interchange

                write_interchange(data, destination, args.format, app_version())
                result["format"] = args.format
            else:
                stage = "export report"
                notices = publish_export(data, destination, args.start, args.end, args.speed_unit, args.keep)
    except (OSError, ValueError, OverflowError, RuntimeError, csv.Error, sqlite3.Error) as error:
        print(f"vinograd offline: {stage}: {error}", file=sys.stderr)
        return 1
    print(json.dumps({**result, "warnings": data["warnings"] + notices}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
