"""The bundle schemas and tools/validate_bundle.py must agree with what load_bundle accepts.

Agreement is checked in detail: a validator error means load_bundle raises, and the validator warns about
exactly the artifacts, entries, features and points that load_bundle drops.
"""

import contextlib
import csv
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import validate_bundle as validator  # noqa: E402
import vinograd_offline as review  # noqa: E402

try:
    from hypothesis import given, settings, strategies as st
except ImportError:
    st = None

CORPUS = ROOT / "tests" / "fixtures" / "bundles"
CSV = "timestamp_us,seq,altitude_m\n1000000,1,10\n2000000,2,11\n"
MANIFEST = {
    "version": 1,
    "telemetry_schema": "4.0",
    "telemetry": "telemetry.csv",
    "events": "events.json",
    "status": "status.json",
    "track": "track.geojson",
}
DROPPED = (
    (re.compile(r"Optional (\w+) artifact unreadable"), lambda m: (m[1],)),
    (re.compile(r"(events|status), entry (\d+):.*; skipped\."), lambda m: (m[1], int(m[2]))),
    (re.compile(r"Track feature (\d+): .*; skipped\."), lambda m: ("track", int(m[1]))),
    (re.compile(r"Track feature (\d+), point (\d+):"), lambda m: ("track", int(m[1]), int(m[2]))),
)


def dropped_by_reviewer(warnings):
    return {build(match) for warning in warnings for pattern, build in DROPPED if (match := pattern.match(warning))}


def dropped_by_validator(issues):
    units = set()
    for issue in issues:
        parts = issue.pointer.split("/")[1:]
        name = issue.artifact
        if issue.file == "manifest.json":
            units.add((name,))
        elif name in ("events", "status"):
            units.add((name, int(parts[0]) + 1) if parts else (name,))
        elif len(parts) < 2:
            units.add((name,))
        elif parts[2:4] in (["geometry", "coordinates"], ["properties", "timestamps_us"]) and len(parts) > 4:
            units.add(("track", int(parts[1]) + 1, int(parts[4]) + 1))
        else:
            units.add(("track", int(parts[1]) + 1))
    return units


def collapse_points(units, track):
    """A Point feature has one point, so dropping the point and dropping the feature are the same thing."""
    features = track.get("features") if isinstance(track, dict) else None

    def is_point(number):
        try:
            return features[number - 1]["geometry"]["type"] == "Point"
        except (KeyError, TypeError, IndexError):
            return False

    return {unit[:2] if unit[0] == "track" and len(unit) == 3 and is_point(unit[1]) else unit for unit in units}


class Agreement(unittest.TestCase):
    def assert_agrees(self, source, track=None):
        issues = validator.validate(source)
        errors = [issue for issue in issues if issue.severity == "error"]
        try:
            data = review.load_bundle(source)
        except (ValueError, OSError, csv.Error, RecursionError) as error:
            self.assertTrue(errors, f"reviewer rejects ({error}) but the validator does not")
            return
        self.assertEqual(errors, [], "validator rejects what the reviewer loads")
        self.assertEqual(
            collapse_points(dropped_by_validator(issues), track),
            collapse_points(dropped_by_reviewer(data["warnings"]), track),
            [str(issue) for issue in issues] + data["warnings"],
        )

    def bundle(self, root, manifest=MANIFEST, telemetry=CSV, **files):
        """Write a bundle; a str file is written as is, anything else as JSON."""
        contents = {"events": [], "status": [], "track": {"type": "FeatureCollection", "features": []}, **files}
        names = {"events": "events.json", "status": "status.json", "track": "track.geojson"}
        texts = {names[key]: value for key, value in contents.items()}
        texts["manifest.json"] = manifest
        texts["telemetry.csv"] = telemetry
        for name, value in texts.items():
            text = value if isinstance(value, str) else json.dumps(value)
            (root / name).write_text(text, encoding="utf-8", newline="")
        return contents["track"]

    def check_case(self, **kwargs):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            track = self.bundle(root, **kwargs)
            self.assert_agrees(root, None if isinstance(track, str) else track)


def line(coordinates, stamps):
    return {
        "type": "Feature",
        "properties": {"timestamps_us": stamps},
        "geometry": {"type": "LineString", "coordinates": coordinates},
    }


def point(coordinates, **properties):
    return {"type": "Feature", "properties": properties, "geometry": {"type": "Point", "coordinates": coordinates}}


def collection(*features):
    return {"type": "FeatureCollection", "features": list(features)}


class AlignmentTest(Agreement):
    def test_fixtures_and_example_match_reviewer_and_expected_verdict(self):
        for case in [ROOT / "examples" / "offline", *sorted(p for p in CORPUS.iterdir() if p.is_dir())]:
            with self.subTest(case=case.name):
                expected_file = case / "expected.json"
                expected = json.loads(expected_file.read_text()) if expected_file.exists() else {"verdict": "ok"}
                source = case / expected.get("input", ".")
                issues = validator.validate(source)
                verdict = "error" if any(i.severity == "error" for i in issues) else "ok"
                self.assertEqual(verdict, expected["verdict"], [str(i) for i in issues])
                track = source / "track.geojson"
                self.assert_agrees(source, json.loads(track.read_text()) if track.is_file() else None)

    def test_manifest_edges(self):
        changes = (
            [{"version": value} for value in (1.0, "1", True, 2, None)]
            + [{"telemetry_schema": value} for value in ("4", 4.0, "2.9", None)]
            + [{"telemetry_schema": "3.0"}]
            + [{"files": value} for value in (None, [], {}, {"telemetry.csv": 5}, {"telemetry.csv": "z" * 64})]
            + [{"time_reference": value} for value in ("utc_epoch_us", "tai", None)]
            + [
                {"telemetry": value}
                for value in ("", "/etc/passwd", ".", "missing.csv", "../x.csv", "./telemetry.csv", 5, None, "a\x00b")
            ]
            + [
                {key: value}
                for key in ("title", "provenance", "track_attribution")
                for value in ("x", " ", "\u00a0", "\x1c", "\ufeff", "", None, 3)
            ]
            + [
                {key: value}
                for key in ("events", "status", "track")
                for value in (None, 5, "", ".", "missing.json", "../x", "/x", "telemetry.csv")
            ]
            + [{"unknown": float("nan")}]
        )
        for change in changes:
            with self.subTest(change=change):
                self.check_case(manifest={**MANIFEST, **change})
        for key in MANIFEST:
            with self.subTest(missing=key):
                self.check_case(manifest={k: v for k, v in MANIFEST.items() if k != key})
        for raw in ("[]", "null", "{", "\ufeff" + json.dumps(MANIFEST)):
            with self.subTest(raw=raw[:10]):
                self.check_case(manifest=raw)

    def test_csv_edges(self):
        cases = [
            "",
            "timestamp_us\n",
            "seq\n1\n",
            "timestamp_us,timestamp_us\n1,1\n",
            "\ufefftimestamp_us\n1\n",
            "timestamp_us\n1\n1\n",
            "timestamp_us\n2\n1\n",
            "timestamp_us\n-1\n",
            "timestamp_us\n1.0\n",
            "timestamp_us\n 1\n",
            "timestamp_us\n\u0661\n",
            f"timestamp_us\n{2**64 - 1}\n",
            f"timestamp_us\n{2**64}\n",
            "timestamp_us,seq\n1,\n",
            "timestamp_us,seq\n1,x\n",
            "timestamp_us,a\n1\n",
            "timestamp_us,a\n1,2,3\n",
            'timestamp_us,a\n1,"2\n',
            "timestamp_us,altitude_m\n1,nonsense\n",
        ]
        for telemetry in cases:
            with self.subTest(telemetry=telemetry):
                self.check_case(telemetry=telemetry)

    def test_event_and_status_edges(self):
        stamps = [
            0,
            -0.0,
            -1,
            5.0,
            5.5,
            True,
            None,
            "7",
            "007",
            "7\n",
            " 7",
            "+7",
            "\u0667",
            "",
            2**64 - 1,
            2**64,
            str(2**64 - 1),
            str(2**64),
            "0" * 30 + "1",
            float("nan"),
            float("inf"),
            [],
            {},
        ]
        events = [{"timestamp_us": stamp, "label": "x"} for stamp in stamps]
        events += [{"timestamp_us": 1, "label": label} for label in ("", " ", "\t\n", 3, None)]
        events += [{"label": "x"}, {"timestamp_us": 1}, [], None, "x", {"timestamp_us": 1, "label": "x", "z": 1}]
        self.check_case(events=events)
        ok = {"timestamp_us": 1, "source": "a", "status": "b"}
        status = [
            ok,
            {**ok, "note": ""},
            {**ok, "note": None},
            {**ok, "note": 1},
            {**ok, "source": " "},
            {**ok, "status": 1},
            {k: v for k, v in ok.items() if k != "source"},
        ]
        self.check_case(status=status)
        for raw in ({}, "null", "[", "\ufeff[]"):
            with self.subTest(raw=raw):
                self.check_case(events=raw, status=raw)

    def test_track_position_edges(self):
        values = [
            0,
            1.5,
            180,
            180.5,
            -181,
            90,
            90.5,
            "1.5",
            " 2 ",
            "1_0",
            "1__0",
            "_1",
            "1.",
            ".5",
            ".",
            "1e1",
            "1e999",
            "nan",
            "inf",
            "0x10",
            "1,5",
            "\u0661",
            "",
            "181",
            "-91",
            True,
            None,
            [],
            {},
            float("nan"),
            float("-inf"),
            10**400,
            10**20,
        ]
        for axis in range(3):
            for value in values:
                with self.subTest(axis=axis, value=str(value)[:20]):
                    position = [1, 2, 3]
                    position[axis] = value
                    self.check_case(track=collection(line([position], [1]), point(position, timestamp_us=1)))
        positions = [[1], [], "12", None, {}, [1, 2], [1, 2, 3, "junk"]]
        self.check_case(track=collection(line(positions, list(range(len(positions))))))

    def test_track_structure_edges(self):
        good = [1, 2]
        features = [
            None,
            [],
            {},
            {"type": "Feature"},
            {**line([good], [1]), "type": "feature"},
            {**line([good], [1]), "geometry": None},
            {**line([good], [1]), "geometry": {"type": "Polygon", "coordinates": []}},
            line([good], [1, 2]),
            line([good, good], [1]),
            line([], []),
            line(None, []),
            line([good], None),
            line([good], "1"),
            line([good, good, good], [2, 2, 3]),
            line([good, good, good, good], [3, 2, 1, 4]),
            line([good, [999, 0], good], [5, 6, 4]),
            line([good, good], ["x", 1]),
            point(good),
            point(good, timestamp_us=1),
            point(good, timestamp_us="x"),
            point(None, timestamp_us=1),
            point(good, timestamps_us=[1]),
            point(good, timestamps_us=[]),
            point(good, timestamps_us=[1, 2]),
            point(good, timestamps_us=None, timestamp_us=1),
            point(good, timestamps_us=None),
            point(good, timestamps_us=[1], timestamp_us="ignored"),
            point(good, timestamps_us=5, timestamp_us=1),
        ]
        features += [{**line([], []), "properties": value} for value in (None, {}, [], 0, "", False, 5, "x")]
        features += [{**point(good), "properties": value} for value in (None, [], 0, "x", float("nan"))]
        for feature in features:
            with self.subTest(feature=feature):
                self.check_case(track=collection(feature, line([good], [1])))
        for raw in (
            [],
            {},
            {"type": "FeatureCollection"},
            {"type": "FeatureCollection", "features": {}},
            {"type": "x", "features": []},
            "null",
            "{",
        ):
            with self.subTest(raw=raw):
                self.check_case(track=raw)


if st is not None:
    scalars = st.one_of(
        st.none(),
        st.booleans(),
        st.integers(-200, 200),
        st.floats(),
        st.text(max_size=4),
        st.sampled_from([2**64 - 1, 2**64, "1", "01", "1.5", " 2", "nan", "1e999", "Point", "LineString", "Feature"]),
    )
    values = st.recursive(
        scalars,
        lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=3), inner, max_size=2),
        max_leaves=6,
    )

    def record(**fields):
        return st.one_of(values, st.fixed_dictionaries({}, optional=fields))

    loose = st.one_of(scalars, values)
    positions = st.one_of(loose, st.lists(loose, max_size=4))
    stamp_lists = st.one_of(loose, st.lists(loose, max_size=4))
    features = record(
        type=st.sampled_from(["Feature", "x"]),
        geometry=record(
            type=st.sampled_from(["Point", "LineString", "x"]),
            coordinates=st.one_of(positions, st.lists(positions, max_size=4)),
        ),
        properties=record(timestamps_us=stamp_lists, timestamp_us=loose),
    )

    class PropertyAlignmentTest(Agreement):
        @settings(max_examples=300, deadline=None)
        @given(
            events=st.lists(record(timestamp_us=loose, label=loose), max_size=4),
            status=st.lists(record(timestamp_us=loose, source=loose, status=loose, note=loose), max_size=3),
            track=st.lists(features, max_size=3),
        )
        def test_generated_artifacts(self, events, status, track):
            self.check_case(events=events, status=status, track=collection(*track))


class ValidatorKeywordTest(unittest.TestCase):
    def assert_pointers(self, value, schema, *pointers):
        self.assertEqual(sorted(pointer for pointer, _ in validator.check(value, schema)), sorted(pointers))

    def test_type(self):
        for name, good, bad in (
            ("object", {}, []),
            ("array", [], {}),
            ("string", "", 1),
            ("boolean", False, 0),
            ("null", None, 0),
            ("integer", 1.0, True),
            ("number", 1.5, float("nan")),
        ):
            with self.subTest(type=name):
                self.assert_pointers(good, {"type": name})
                self.assert_pointers(bad, {"type": name}, "")
        self.assert_pointers(None, {"type": ["string", "null"]})

    def test_const_and_enum_use_json_equality(self):
        self.assert_pointers(1.0, {"const": 1})
        self.assert_pointers(True, {"const": 1}, "")
        self.assert_pointers([0], {"enum": [[False]]}, "")
        self.assert_pointers("b", {"enum": ["a", "b"]})

    def test_bounds_and_pattern(self):
        schema = {"minimum": 0, "maximum": 2, "pattern": "a"}
        for good in (0, 2, "cat", None):
            self.assert_pointers(good, schema)
        for bad in (-1, 3, "dog"):
            self.assert_pointers(bad, schema, "")

    def test_objects(self):
        schema = {"required": ["a"], "properties": {"a": {"type": "string"}}, "additionalProperties": False}
        self.assert_pointers({"a": "x"}, schema)
        self.assert_pointers({}, schema, "")
        self.assert_pointers({"a": 1, "b/~": 2}, schema, "/a", "/b~1~0")
        self.assert_pointers({"b": 1}, {"additionalProperties": {"type": "string"}}, "/b")

    def test_arrays(self):
        schema = {"minItems": 1, "maxItems": 3, "prefixItems": [{"type": "string"}], "items": {"type": "integer"}}
        self.assert_pointers(["a", 1], schema)
        self.assert_pointers([], schema, "")
        self.assert_pointers([1, "a"], schema, "/0", "/1")
        self.assert_pointers(["a", 1, 1, 1], schema, "")

    def test_ref_any_of_and_one_of(self):
        schema = {"items": {"$ref": "#/$defs/n"}, "$defs": {"n": {"type": "integer"}}}
        self.assert_pointers([1, "x"], schema, "/1")
        either = [{"type": "integer"}, {"minimum": 0}]
        self.assert_pointers(-1, {"anyOf": either})
        self.assert_pointers("x", {"oneOf": either})
        self.assert_pointers("x", {"oneOf": [{"type": "integer"}, {"type": "null"}]}, "")
        self.assert_pointers(1, {"oneOf": either}, "")
        self.assert_pointers(-1, {"oneOf": either})

    def test_extensions_and_annotations(self):
        self.assert_pointers(1.0, {"x-integerLiteral": True}, "")
        numeric = {"type": ["number", "string"], "maximum": 5, "x-numericString": True}
        self.assert_pointers("5", numeric)
        for bad in ("6", "nan", "x"):
            self.assert_pointers(bad, numeric, "")
        self.assert_pointers("not a date", {"format": "date-time"})

    def test_unknown_keyword_and_remote_ref_are_rejected(self):
        with self.assertRaises(ValueError):
            validator.check(1, {"minLength": 1})
        with self.assertRaises(ValueError):
            validator.check(1, {"$ref": "other.json#/a"})

    def test_cli_prints_file_and_pointer_and_sets_exit_status(self):
        def run(*args):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                status = validator.main(list(args))
            return status, output.getvalue()

        status, text = run(str(CORPUS / "broken-path-escape"))
        self.assertEqual(status, 1)
        self.assertIn("error: manifest.json#/telemetry:", text)
        status, text = run(str(CORPUS / "broken-nonfinite"))
        self.assertEqual(status, 0)
        self.assertIn("warning: events.json#/0/timestamp_us:", text)
        self.assertEqual(run("--corpus", str(CORPUS))[0], 0)


class SchemaStructureTest(unittest.TestCase):
    def subschemas(self, schema):
        yield schema
        for key in ("properties", "$defs"):
            for child in schema.get(key, {}).values():
                yield from self.subschemas(child)
        for key in ("items", "additionalProperties"):
            if isinstance(schema.get(key), dict):
                yield from self.subschemas(schema[key])
        for key in ("prefixItems", "anyOf", "oneOf"):
            for child in schema.get(key, []):
                yield from self.subschemas(child)

    def test_schemas_are_draft_2020_12_using_supported_keywords(self):
        paths = sorted(validator.SCHEMA_DIR.glob("*.json"))
        self.assertEqual(
            [p.name for p in paths], [f"{name}.schema.json" for name in ("events", "manifest", "status", "track")]
        )
        ids = set()
        for path in paths:
            with self.subTest(schema=path.name):
                schema = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
                ids.add(schema["$id"])
                for node in self.subschemas(schema):
                    self.assertLessEqual(set(node), validator.KEYWORDS)
                    types = node.get("type", [])
                    self.assertLessEqual(
                        set([types] if isinstance(types, str) else types),
                        {"object", "array", "string", "integer", "number", "boolean", "null"},
                    )
                    if "pattern" in node:
                        re.compile(node["pattern"])
                    if "$ref" in node:
                        validator._resolve(schema, node["$ref"])
        self.assertEqual(len(ids), len(paths))

    def test_versions_match_the_reviewer(self):
        properties = validator.load_schema("manifest")["properties"]
        self.assertEqual(properties["version"]["const"], review.VERSION)
        fields = json.loads(review.SCHEMA_PATH.read_text(encoding="utf-8"))
        self.assertEqual(properties["telemetry_schema"]["enum"], ["3.0", fields["schema_version"]])


if __name__ == "__main__":
    unittest.main()
