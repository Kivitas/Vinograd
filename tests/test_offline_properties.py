"""Fixture corpus and property tests for the offline reviewer.

The corpus needs only the standard library, so `make offline-test` runs it too.
The properties need pytest and Hypothesis.
"""

import csv
import itertools
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import vinograd_offline as review  # noqa: E402

try:
    from hypothesis import HealthCheck, assume, given, settings, strategies as st
    import pytest
except ImportError:
    st = None

CORPUS = ROOT / "tests" / "fixtures" / "bundles"


class FixtureCorpusTest(unittest.TestCase):
    def test_every_fixture_matches_its_expected_verdict(self):
        cases = sorted(path for path in CORPUS.iterdir() if path.is_dir())
        self.assertTrue(cases)
        readme = (CORPUS / "README.md").read_text(encoding="utf-8")
        for case in cases:
            with self.subTest(fixture=case.name):
                self.assertIn(f"`{case.name}/`", readme)
                self.check(case, json.loads((case / "expected.json").read_text(encoding="utf-8")))

    def check(self, case, expected):
        source = case / expected.get("input", ".")
        if expected["verdict"] == "error":
            with self.assertRaises((ValueError, OSError, csv.Error)) as caught:
                review.load_bundle(source)
            self.assertIn(expected["error"], str(caught.exception))
            return
        self.assertEqual(expected["verdict"], "ok")
        data = review.load_bundle(source)
        # Each substring must appear, and each warning must be accounted for.
        for substring in expected["warnings"]:
            self.assertTrue(any(substring in warning for warning in data["warnings"]), substring)
        for warning in data["warnings"]:
            self.assertTrue(any(substring in warning for substring in expected["warnings"]), warning)
        channels = {channel["key"]: channel["samples"] for channel in data["channels"]}
        for key, samples in expected.get("samples", {}).items():
            # repr distinguishes -0.0 from 0.0 and a missing value from either.
            self.assertEqual([repr(value) for value in channels[key]], [repr(value) for value in samples], key)
        if "track_points" in expected:
            points = sum(len(segment) for feature in data["track"] for segment in feature["segments"])
            self.assertEqual(points, expected["track_points"])
        json.dumps(data, allow_nan=False)

    def test_float_edges_keep_crlf_line_endings(self):
        raw = (CORPUS / "float-edges" / "telemetry.csv").read_bytes()
        self.assertEqual(raw.count(b"\r\n"), raw.count(b"\n"))


if st is None:

    class PropertyDependenciesTest(unittest.TestCase):
        @unittest.skip("property tests need pytest and hypothesis")
        def test_properties(self):
            pass

else:
    from conftest import (
        artifact_paths,
        bad_uint_text,
        finite_floats,
        increasing_timestamps,
        malformed_text,
        nonfinite_text,
        uint64s,
    )

    SCHEMA = json.loads(review.SCHEMA_PATH.read_text(encoding="utf-8"))
    FIELDS = {field["name"]: field for field in SCHEMA["fields"]}
    KEYS = [key for key, _ in review.CHANNELS]

    def read_csv(header, rows):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "telemetry.csv"
            with path.open("w", newline="", encoding="utf-8") as target:
                writer = csv.writer(target)
                writer.writerow(header)
                writer.writerows(rows)
            warnings = []
            return review.read_telemetry(path, FIELDS, warnings), warnings

    def in_bounds(key):
        low, high = FIELDS[key]["min"], FIELDS[key]["max"]
        return st.floats(low, high) | st.sampled_from([0.0, -0.0, float(low), float(high)]).filter(
            lambda value: low <= value <= high
        )

    @st.composite
    def valid_tables(draw):
        columns = draw(st.lists(st.sampled_from(KEYS), unique=True))
        timestamps = draw(increasing_timestamps)
        rows = [
            (stamp, draw(st.none() | uint64s), {key: draw(st.none() | in_bounds(key)) for key in columns})
            for stamp in timestamps
        ]
        return columns, rows

    @given(valid_tables())
    def test_valid_rows_round_trip_and_missing_is_not_zero(table):
        columns, rows = table
        cells = [
            [stamp, "" if seq is None else seq, *("" if values[key] is None else repr(values[key]) for key in columns)]
            for stamp, seq, values in rows
        ]
        (timestamps, sequences, gaps, channels), warnings = read_csv(["timestamp_us", "seq", *columns], cells)
        assert timestamps == [stamp for stamp, _, _ in rows]
        assert sequences == [seq for _, seq, _ in rows]
        assert gaps == [False] + [
            before is not None and after is not None and after != before + 1
            for before, after in itertools.pairwise(sequences)
        ]
        for channel in channels:
            expected = [values.get(channel["key"]) for _, _, values in rows]
            assert [repr(value) for value in channel["samples"]] == [repr(value) for value in expected]
        assert all("invalid" not in warning for warning in warnings)

    @given(uint64s)
    def test_parse_uint_round_trips(value):
        assert review.parse_uint(value) == value
        assert review.parse_uint(str(value)) == value

    @given(
        bad_uint_text
        | st.integers(max_value=-1)
        | st.integers(min_value=2**64)
        | st.floats()
        | st.booleans()
        | st.none()
    )
    def test_parse_uint_rejects_everything_else(value):
        with pytest.raises(ValueError):
            review.parse_uint(value)

    @given(finite_floats)
    def test_finite_round_trips(value):
        assert repr(review.finite(value)) == repr(value)
        assert repr(review.finite(repr(value))) == repr(value)

    @given(nonfinite_text | malformed_text | st.sampled_from([math.nan, math.inf, -math.inf, True, False, ""]))
    def test_finite_rejects_nonfinite_and_malformed(value):
        with pytest.raises(ValueError):
            review.finite(value)

    @given(st.sampled_from(KEYS), nonfinite_text | malformed_text, st.integers(0, 4))
    def test_bad_channel_value_is_unavailable_and_names_the_row(key, text, position):
        rows = [[index, "0"] for index in range(5)]
        rows[position][1] = text
        (_, _, _, channels), warnings = read_csv(["timestamp_us", key], rows)
        samples = next(channel["samples"] for channel in channels if channel["key"] == key)
        assert samples == [None if index == position else 0.0 for index in range(5)]
        assert warnings == [f"telemetry.csv:{position + 2}: invalid {key} shown as unavailable."]

    @given(st.sampled_from(["timestamp_us", "seq"]), bad_uint_text)
    def test_bad_integer_column_is_an_error_naming_the_row(column, text):
        row = {"timestamp_us": "2", "seq": "2", column: text}
        with pytest.raises(review.ReviewError, match=r"^telemetry\.csv:3: "):
            read_csv(["timestamp_us", "seq"], [["1", "1"], [row["timestamp_us"], row["seq"]]])

    @given(uint64s, uint64s)
    def test_duplicate_or_decreasing_timestamp_is_an_error(first, second):
        first, second = max(first, second), min(first, second)
        with pytest.raises(review.ReviewError, match=r"^telemetry\.csv:3: timestamps must strictly increase"):
            read_csv(["timestamp_us"], [[first], [second]])

    @given(uint64s, uint64s, bad_uint_text)
    def test_bad_event_is_skipped_with_a_warning_naming_the_entry(good, origin, bad):
        warnings = []
        rows = review.read_events(
            [{"timestamp_us": good, "label": "kept"}, {"timestamp_us": bad, "label": "dropped"}],
            "events",
            origin,
            warnings,
        )
        assert [row["timestamp_us"] for row in rows] == [str(good)]
        assert len(warnings) == 1 and warnings[0].startswith("events, entry 2: ")

    @given(uint64s, uint64s)
    def test_track_timestamp_that_does_not_increase_breaks_the_path(first, second):
        assume(first != second)
        first, second = max(first, second), min(first, second)
        warnings = []
        review.track_segments(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"timestamps_us": [first, second]},
                        "geometry": {"type": "LineString", "coordinates": [[0, 0], [0.001, 0]]},
                    }
                ],
            },
            0,
            [],
            warnings,
        )
        assert warnings == [
            "Track feature 1, point 2: track timestamps must strictly increase within a feature; path broken."
        ]

    def make_tree(base):
        """A bundle with links in and out, next to files it must never reach."""
        root = base.resolve() / "bundle"
        if root.exists():
            return root
        (root / "sub").mkdir(parents=True)
        (root / "data.csv").write_text("timestamp_us\n1\n", encoding="utf-8")
        for outside in (base / "secret.csv", base / "bundle-evil" / "secret.csv"):
            outside.parent.mkdir(exist_ok=True)
            outside.write_text("timestamp_us\n1\n", encoding="utf-8")
        (root / "out_dir").symlink_to(base.resolve(), target_is_directory=True)
        (root / "out_file").symlink_to(base.resolve() / "secret.csv")
        (root / "inside").symlink_to("data.csv")
        return root

    @settings(max_examples=500, suppress_health_check=[HealthCheck.function_scoped_fixture])
    @given(artifact_paths)
    def test_bundle_file_never_resolves_outside_the_root(tmp_path, value):
        root = make_tree(tmp_path)
        try:
            path = review.bundle_file(root, value)
        except (ValueError, OSError):  # ReviewError, embedded NUL, name too long
            return
        assert path != root and path.is_relative_to(root)
        assert Path(os.path.realpath(path)).is_relative_to(root)

    @pytest.mark.parametrize(
        "value",
        [
            "..",
            "../secret.csv",
            "../bundle-evil/secret.csv",
            "sub/../../secret.csv",
            "out_file",
            "out_dir/secret.csv",
            "out_dir/bundle/../secret.csv",
            "/etc/passwd",
            "//server/share/x",
            ".",
            "sub/..",
            "",
            "data\x00.csv",
            None,
            1,
        ],
    )
    def test_bundle_file_rejects_known_escapes(tmp_path, value):
        with pytest.raises(ValueError):
            review.bundle_file(make_tree(tmp_path), value)

    def test_bundle_file_follows_links_that_stay_inside(tmp_path):
        root = make_tree(tmp_path)
        assert review.bundle_file(root, "inside") == root / "data.csv"

    def test_bundle_file_symlink_loop_does_not_crash(tmp_path):
        root = make_tree(tmp_path)
        (root / "loop").symlink_to("loop")
        try:
            path = review.bundle_file(root, "loop")
        except (ValueError, OSError):
            return
        assert path.is_relative_to(root)
