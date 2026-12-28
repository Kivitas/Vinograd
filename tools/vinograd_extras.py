"""Optional interchange exporters for the offline reviewer.

MCAP (https://mcap.dev/spec) is written with the standard library only:
magic, Header, JSON-Schema schemas, one JSON-encoded channel per telemetry
channel plus events and status, Data End with a CRC-32 over everything from
the start of the file, Footer and trailing magic. No chunking or summary
index is written; readers that stream the data section (Foxglove,
PlotJuggler, the `mcap` Python package) read it directly.

Parquet export needs the optional `pyarrow` package. It writes one table:
elapsed_s, timestamp_us, sequence and one float64 column per telemetry
channel, with nulls for missing samples. Events and status stay in the
bundle JSON files and the report export.

Both exporters write the whole recording. `--strip-location` removes the
track before export; MCAP and Parquet carry no track data either way.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
import struct
import tempfile
from typing import Any
import zlib

MCAP_MAGIC = b"\x89MCAP0\r\n"
OP_HEADER = 0x01
OP_FOOTER = 0x02
OP_SCHEMA = 0x03
OP_CHANNEL = 0x04
OP_MESSAGE = 0x05
OP_DATA_END = 0x0F

TELEMETRY_SCHEMA: dict[str, Any] = {
    "title": "Vinograd telemetry sample",
    "type": "object",
    "properties": {
        "timestamp_us": {"type": ["integer", "null"]},
        "value": {"type": "number"},
        "unit": {"type": "string"},
    },
    "required": ["value"],
}
EVENT_SCHEMA: dict[str, Any] = {
    "title": "Vinograd recorded event",
    "type": "object",
    "properties": {"elapsed_s": {"type": "number"}, "label": {"type": "string"}},
    "required": ["elapsed_s", "label"],
}
STATUS_SCHEMA: dict[str, Any] = {
    "title": "Vinograd synthetic status message",
    "type": "object",
    "properties": {
        "elapsed_s": {"type": "number"},
        "source": {"type": "string"},
        "status": {"type": "string"},
        "note": {"type": "string"},
    },
    "required": ["elapsed_s", "source", "status"],
}


class ExtraUnavailable(RuntimeError):
    """Raised when an optional export dependency (pyarrow) is not installed."""


def _string(value: str | bytes) -> bytes:
    raw = value.encode("utf-8") if isinstance(value, str) else value
    return struct.pack("<I", len(raw)) + raw


def _metadata(values: dict[str, str]) -> bytes:
    out = bytearray(struct.pack("<I", len(values)))
    for key in sorted(values):
        out += _string(key)
        out += _string(values[key])
    return bytes(out)


def _record(opcode: int, body: bytes) -> bytes:
    return struct.pack("<BQ", opcode, len(body)) + body


def _schema_record(schema_id: int, name: str, schema: dict[str, Any]) -> bytes:
    data = json.dumps(schema, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return _record(OP_SCHEMA, struct.pack("<H", schema_id) + _string(name) + _string("jsonschema") + _string(data))


def _channel_record(channel_id: int, schema_id: int, topic: str, metadata: dict[str, str]) -> bytes:
    return _record(
        OP_CHANNEL,
        struct.pack("<HH", channel_id, schema_id) + _string(topic) + _string("json") + _metadata(metadata),
    )


def _message_record(channel_id: int, sequence: int, log_time: int, payload: dict[str, Any]) -> bytes:
    data = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    header = struct.pack("<HIQQ", channel_id, sequence & 0xFFFFFFFF, log_time, log_time)
    return _record(OP_MESSAGE, header + data)


def _log_time(elapsed: float, t0: float, absolute_us: int | None) -> int:
    """MCAP timestamps are nanoseconds. Use epoch microseconds when known, else elapsed-time ns."""
    if absolute_us is not None:
        return absolute_us * 1000
    return round((elapsed - t0) * 1_000_000_000)


def mcap_bytes(data: dict[str, Any], library: str = "vinograd-offline") -> bytes:
    """Serialize a loaded recording (or stripped copy) as an MCAP file."""
    times: list[float] = list(data["times"])
    t0 = times[0] if times else 0.0
    raw_stamps = data.get("timestamps_us") or []
    raw_sequences = data.get("sequences") or []
    stamps: list[int | None] = [int(value) if value is not None else None for value in raw_stamps]
    sequences: list[int | None] = [int(value) if value is not None else None for value in raw_sequences]

    records = bytearray()
    records += _record(OP_HEADER, _string("") + _string(library))
    records += _schema_record(1, "vinograd/telemetry", TELEMETRY_SCHEMA)

    channel_id = 1
    for channel in data["channels"]:
        records += _channel_record(
            channel_id,
            1,
            "/vinograd/telemetry/" + str(channel["key"]),
            {"key": str(channel["key"]), "label": str(channel["label"]), "unit": str(channel["unit"])},
        )
        samples: list[float | None] = channel["samples"]
        unit = str(channel["unit"])
        for index, value in enumerate(samples):
            if value is None:
                continue
            stamp = stamps[index] if index < len(stamps) else None
            log_time = _log_time(times[index], t0, stamp)
            recorded_sequence = sequences[index] if index < len(sequences) else None
            sequence = recorded_sequence if recorded_sequence is not None else index
            payload = {"timestamp_us": stamp, "unit": unit, "value": value}
            records += _message_record(channel_id, sequence, log_time, payload)
        channel_id += 1

    events: list[dict[str, Any]] = list(data.get("events") or [])
    if events:
        schema_id = 2
        records += _schema_record(schema_id, "vinograd/events", EVENT_SCHEMA)
        records += _channel_record(channel_id, schema_id, "/vinograd/events", {})
        for index, event in enumerate(events):
            absolute = event.get("timestamp_us")
            log_time = _log_time(float(event["time"]), t0, int(absolute) if absolute is not None else None)
            payload = {"elapsed_s": round(float(event["time"]) - t0, 6), "label": str(event["label"])}
            records += _message_record(channel_id, index, log_time, payload)
        channel_id += 1

    statuses: list[dict[str, Any]] = list(data.get("status") or [])
    if statuses:
        schema_id = 3
        records += _schema_record(schema_id, "vinograd/status", STATUS_SCHEMA)
        records += _channel_record(channel_id, schema_id, "/vinograd/status", {})
        for index, status in enumerate(statuses):
            absolute = status.get("timestamp_us")
            log_time = _log_time(float(status["time"]), t0, int(absolute) if absolute is not None else None)
            payload = {
                "elapsed_s": round(float(status["time"]) - t0, 6),
                "note": str(status.get("note") or ""),
                "source": str(status["source"]),
                "status": str(status["status"]),
            }
            records += _message_record(channel_id, index, log_time, payload)
        channel_id += 1

    # CRC-32 of every byte from the start of the file up to the Data End record.
    data_crc = zlib.crc32(MCAP_MAGIC + bytes(records)) & 0xFFFFFFFF
    data_end = _record(OP_DATA_END, struct.pack("<I", data_crc))
    footer = _record(OP_FOOTER, struct.pack("<QQI", 0, 0, 0))
    return MCAP_MAGIC + bytes(records) + data_end + footer + MCAP_MAGIC


def _atomic_write(output: Path, payload: bytes) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as stage:
        draft = Path(stage) / output.name
        draft.write_bytes(payload)
        draft.replace(output)


def write_mcap(data: dict[str, Any], output: Path, library: str = "vinograd-offline") -> None:
    _atomic_write(output, mcap_bytes(data, library))


def parquet_columns(data: dict[str, Any]) -> dict[str, list[Any]]:
    """Column layout of the Parquet export. Missing samples stay as None (null)."""
    times: list[float] = list(data["times"])
    rows = len(times)
    stamps = data.get("timestamps_us") or []
    sequences = data.get("sequences") or []
    columns: dict[str, list[Any]] = {
        "elapsed_s": times,
        "timestamp_us": (
            [int(value) if value is not None else None for value in stamps] + [None] * (rows - len(stamps))
        ),
        "sequence": (
            [int(value) if value is not None else None for value in sequences] + [None] * (rows - len(sequences))
        ),
    }
    for channel in data["channels"]:
        columns[str(channel["key"])] = list(channel["samples"])
    return columns


def write_parquet(data: dict[str, Any], output: Path, app_version: str = "unknown") -> None:
    try:
        pa = importlib.import_module("pyarrow")
        pq = importlib.import_module("pyarrow.parquet")
    except ImportError as error:
        raise ExtraUnavailable("Parquet export needs the optional pyarrow package (pip install pyarrow)") from error
    arrays: dict[str, Any] = {}
    for name, values in parquet_columns(data).items():
        if name in ("timestamp_us", "sequence"):
            arrays[name] = pa.array(values, type=pa.int64())
        else:
            arrays[name] = pa.array(values, type=pa.float64())
    table: Any = pa.table(arrays)
    metadata = dict(table.schema.metadata or {})
    metadata.update(
        {
            b"vinograd.version": app_version.encode("utf-8"),
            b"vinograd.telemetry_schema": str(data.get("telemetry_schema") or "4.0").encode("utf-8"),
            b"vinograd.title": str(data["title"]).encode("utf-8"),
        }
    )
    table = table.replace_schema_metadata(metadata)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as stage:
        draft = Path(stage) / output.name
        pq.write_table(table, draft)
        draft.replace(output)


def write_interchange(data: dict[str, Any], output: Path, output_format: str, app_version: str = "unknown") -> None:
    if output_format == "mcap":
        write_mcap(data, output, f"vinograd-offline/{app_version}" if app_version != "unknown" else "vinograd-offline")
    elif output_format == "parquet":
        write_parquet(data, output, app_version)
    else:
        raise ValueError(f"unknown interchange format: {output_format}")
