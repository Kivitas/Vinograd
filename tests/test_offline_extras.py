"""MCAP and Parquet interchange exporters for the offline reviewer."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import importlib.util
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest import mock
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import vinograd_extras as extras  # noqa: E402
import vinograd_offline as review  # noqa: E402

MAGIC = b"\x89MCAP0\r\n"
EXAMPLE = ROOT / "examples" / "offline"
HAS_PYARROW = importlib.util.find_spec("pyarrow") is not None


def read_string(blob: bytes, offset: int) -> tuple[str, int]:
    (length,) = struct.unpack_from("<I", blob, offset)
    start = offset + 4
    return blob[start : start + length].decode("utf-8"), start + length


def parse_mcap(blob: bytes) -> dict:
    assert blob.startswith(MAGIC) and blob.endswith(MAGIC)
    body = blob[len(MAGIC) : -len(MAGIC)]
    offset = 0
    records = []
    while offset < len(body):
        opcode, length = struct.unpack_from("<BQ", body, offset)
        start = offset
        offset += 9
        content = body[offset : offset + length]
        assert len(content) == length
        offset += length
        records.append((opcode, start + len(MAGIC), content))
    parsed = {"records": records, "schemas": {}, "channels": {}, "messages": []}
    for opcode, file_offset, content in records:
        if opcode == extras.OP_SCHEMA:
            (schema_id,) = struct.unpack_from("<H", content, 0)
            name, pos = read_string(content, 2)
            encoding, pos = read_string(content, pos)
            data, _ = read_string(content, pos)
            parsed["schemas"][schema_id] = {"name": name, "encoding": encoding, "data": json.loads(data)}
        elif opcode == extras.OP_CHANNEL:
            channel_id, schema_id = struct.unpack_from("<HH", content, 0)
            topic, pos = read_string(content, 4)
            encoding, pos = read_string(content, pos)
            (count,) = struct.unpack_from("<I", content, pos)
            pos += 4
            metadata = {}
            for _ in range(count):
                key, pos = read_string(content, pos)
                value, pos = read_string(content, pos)
                metadata[key] = value
            parsed["channels"][channel_id] = {
                "schema_id": schema_id,
                "topic": topic,
                "encoding": encoding,
                "metadata": metadata,
            }
        elif opcode == extras.OP_MESSAGE:
            channel_id, sequence, log_time, publish_time = struct.unpack_from("<HIQQ", content, 0)
            parsed["messages"].append(
                {
                    "channel_id": channel_id,
                    "sequence": sequence,
                    "log_time": log_time,
                    "publish_time": publish_time,
                    "payload": json.loads(content[22:].decode("utf-8")),
                }
            )
        elif opcode == extras.OP_DATA_END:
            (crc,) = struct.unpack_from("<I", content, 0)
            parsed["data_crc"] = crc
            parsed["data_end_offset"] = file_offset
    return parsed


def run_cli(*args: str) -> tuple[int, str, str]:
    out, err = StringIO(), StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = review.main(list(args))
    return code, out.getvalue(), err.getvalue()


class McapExportTest(unittest.TestCase):
    def test_example_bundle_exports_to_valid_mcap(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "review.mcap"
            code, out, err = run_cli("export", str(EXAMPLE), "--format", "mcap", "--output", str(target))
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(out)["format"], "mcap")
            blob = target.read_bytes()
            parsed = parse_mcap(blob)
            opcodes = [opcode for opcode, _, _ in parsed["records"]]
            self.assertEqual(opcodes[0], extras.OP_HEADER)
            self.assertEqual(opcodes[-1], extras.OP_FOOTER)
            self.assertEqual(opcodes[-2], extras.OP_DATA_END)
            # CRC-32 covers every byte from the start of the file up to Data End.
            self.assertEqual(parsed["data_crc"], zlib.crc32(blob[: parsed["data_end_offset"]]) & 0xFFFFFFFF)
            schema_names = {schema["name"] for schema in parsed["schemas"].values()}
            self.assertEqual(schema_names, {"vinograd/telemetry", "vinograd/events", "vinograd/status"})
            self.assertTrue(all(schema["encoding"] == "jsonschema" for schema in parsed["schemas"].values()))
            telemetry = [c for c in parsed["channels"].values() if c["topic"].startswith("/vinograd/telemetry/")]
            self.assertTrue(telemetry)
            self.assertTrue(all(c["encoding"] == "json" for c in parsed["channels"].values()))
            self.assertTrue(all(c["metadata"].get("unit") is not None for c in telemetry))

            data = review.load_bundle(EXAMPLE)
            expected_telemetry = sum(
                1 for channel in data["channels"] for value in channel["samples"] if value is not None
            )
            counts = {}
            for message in parsed["messages"]:
                counts[message["channel_id"]] = counts.get(message["channel_id"], 0) + 1
            channels = parsed["channels"]
            telemetry_ids = [cid for cid, ch in channels.items() if ch["topic"].startswith("/vinograd/telemetry/")]
            self.assertEqual(sum(counts.get(cid, 0) for cid in telemetry_ids), expected_telemetry)
            events_id = next(cid for cid, ch in channels.items() if ch["topic"] == "/vinograd/events")
            status_id = next(cid for cid, ch in channels.items() if ch["topic"] == "/vinograd/status")
            self.assertEqual(counts.get(events_id, 0), len(data["events"]))
            self.assertEqual(counts.get(status_id, 0), len(data["status"]))
            first = next(message for message in parsed["messages"] if message["channel_id"] == telemetry_ids[0])
            self.assertEqual(first["log_time"], int(data["timestamps_us"][0]) * 1000)
            self.assertEqual(first["publish_time"], first["log_time"])
            self.assertIn("value", first["payload"])
            self.assertIn("unit", first["payload"])

    def test_event_and_status_log_times_use_absolute_epoch_nanoseconds(self):
        data = review.load_bundle(EXAMPLE)
        parsed = parse_mcap(extras.mcap_bytes(data))
        channels = parsed["channels"]
        for topic, field in (("/vinograd/events", "events"), ("/vinograd/status", "status")):
            channel_id = next(cid for cid, channel in channels.items() if channel["topic"] == topic)
            messages = [message for message in parsed["messages"] if message["channel_id"] == channel_id]
            self.assertEqual(
                [message["log_time"] for message in messages],
                [int(row["timestamp_us"]) * 1000 for row in data[field]],
                topic,
            )
            self.assertEqual(messages, sorted(messages, key=lambda message: message["log_time"]))

    def test_export_is_deterministic_and_has_no_track(self):
        with tempfile.TemporaryDirectory() as tmp:
            first, second = Path(tmp) / "a.mcap", Path(tmp) / "b.mcap"
            self.assertEqual(run_cli("export", str(EXAMPLE), "--format", "mcap", "--output", str(first))[0], 0)
            self.assertEqual(run_cli("export", str(EXAMPLE), "--format", "mcap", "--output", str(second))[0], 0)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            stripped = Path(tmp) / "stripped.mcap"
            code, _, err = run_cli(
                "export", str(EXAMPLE), "--format", "mcap", "--strip-location", "--output", str(stripped)
            )
            self.assertEqual(code, 0, err)
            # The track is not part of the MCAP channels; stripping does not change the data section.
            self.assertEqual(first.read_bytes(), stripped.read_bytes())

    def test_window_options_are_rejected_for_interchange_formats(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _, err = run_cli(
                "export", str(EXAMPLE), "--format", "mcap", "--start", "0", "--output", str(Path(tmp) / "x.mcap")
            )
            self.assertEqual(code, 1)
            self.assertIn("exports the whole recording", err)
            code, _, err = run_cli(
                "export", str(EXAMPLE), "--format", "parquet", "--keep", "2", "--output", str(Path(tmp) / "x.parquet")
            )
            self.assertEqual(code, 1)
            self.assertIn("exports the whole recording", err)

    def test_telemetry_only_and_legacy_csv_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_path = root / "legacy.csv"
            csv_path.write_text("timestamp_us,altitude_m\n1000000,10\n1010000,11\n", encoding="utf-8")
            target = root / "legacy.mcap"
            code, out, err = run_cli("export", str(csv_path), "--format", "mcap", "--output", str(target))
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(out)["format"], "mcap")
            parsed = parse_mcap(target.read_bytes())
            channels = parsed["channels"].values()
            telemetry = [c for c in channels if c["topic"].startswith("/vinograd/telemetry/")]
            self.assertTrue(telemetry)
            # No timestamps_us or events in a bare CSV: elapsed time in ns, no events/status channels.
            self.assertFalse(any(c["topic"] == "/vinograd/events" for c in channels))
            telemetry_id = next(
                cid for cid, ch in parsed["channels"].items() if ch["topic"].startswith("/vinograd/telemetry/")
            )
            messages = [m for m in parsed["messages"] if m["channel_id"] == telemetry_id]
            self.assertEqual(len(messages), 2)
            # The CSV timestamp_us column becomes MCAP nanoseconds; no events/status files exist.
            self.assertEqual(messages[0]["log_time"], 1_000_000 * 1000)
            self.assertEqual(messages[1]["log_time"], 1_010_000 * 1000)

    def test_optional_mcap_python_package_reads_the_file(self):
        if importlib.util.find_spec("mcap") is None:
            self.skipTest("mcap Python package is not installed")
        from mcap.reader import make_reader  # type: ignore[import-not-found]

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "pkg.mcap"
            self.assertEqual(run_cli("export", str(EXAMPLE), "--format", "mcap", "--output", str(target))[0], 0)
            with target.open("rb") as stream:
                reader = make_reader(stream)
                header = reader.get_header()
                self.assertIn("vinograd-offline", header.library)
                seen = {"messages": 0, "schemas": set(), "channels": set()}
                for schema, channel, message in reader.iter_messages():
                    seen["messages"] += 1
                    seen["schemas"].add(schema.name if schema else None)
                    seen["channels"].add(channel.topic)
                    json.loads(message.data)
            self.assertGreater(seen["messages"], 0)
            self.assertIn("vinograd/telemetry", seen["schemas"])
            self.assertIn("/vinograd/events", seen["channels"])


class ParquetExportTest(unittest.TestCase):
    def test_missing_pyarrow_gives_a_clear_error(self):
        data = review.load_bundle(EXAMPLE)
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch("importlib.import_module", side_effect=ImportError("no pyarrow")),
        ):
            with self.assertRaises(extras.ExtraUnavailable) as caught:
                extras.write_parquet(data, Path(tmp) / "out.parquet")
            self.assertIn("pyarrow", str(caught.exception))
        # Outside the mock: without the optional package the CLI reports the missing extra.
        if not HAS_PYARROW:
            with tempfile.TemporaryDirectory() as tmp:
                code, _, err = run_cli(
                    "export", str(EXAMPLE), "--format", "parquet", "--output", str(Path(tmp) / "x.parquet")
                )
                self.assertEqual(code, 1)
                self.assertIn("pyarrow", err)

    @unittest.skipUnless(HAS_PYARROW, "pyarrow is not installed (optional extra)")
    def test_parquet_export_with_pyarrow(self):
        import pyarrow.parquet as pq  # type: ignore[import-not-found]

        data = review.load_bundle(EXAMPLE)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "review.parquet"
            code, out, err = run_cli("export", str(EXAMPLE), "--format", "parquet", "--output", str(target))
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(out)["format"], "parquet")
            table = pq.read_table(target)
            self.assertEqual(table.num_rows, len(data["times"]))
            names = set(table.column_names)
            self.assertTrue({"elapsed_s", "timestamp_us", "sequence"} <= names)
            for channel in data["channels"]:
                self.assertIn(channel["key"], names)
                column = table.column(channel["key"]).to_pylist()
                missing = sum(1 for value in channel["samples"] if value is None)
                self.assertEqual(sum(1 for value in column if value is None), missing)
                present = [(index, value) for index, value in enumerate(channel["samples"]) if value is not None]
                self.assertEqual([column[index] for index, _ in present], [value for _, value in present])
            metadata = table.schema.metadata
            expected_version = (ROOT / "VERSION").read_text(encoding="utf-8").strip().encode()
            self.assertEqual(metadata[b"vinograd.version"], expected_version)
            self.assertIn(b"vinograd.title", metadata)


if __name__ == "__main__":
    unittest.main()
