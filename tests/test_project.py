"""Python unit tests: OSM maths, scenario generation, validation,
analytics, and report generation (CSV/Markdown/PDF structure)."""

import os
import sys
import tempfile
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "ai"))
sys.path.insert(0, os.path.join(ROOT, "simulation", "python-scenarios"))

import anomaly  # noqa: E402
import hardware_check  # noqa: E402
import osm_world  # noqa: E402
import record_sqlite  # noqa: E402
import report  # noqa: E402
from generate_scenario import build  # noqa: E402
from generated_fields import APP_VERSION, COLUMNS, FLOAT_BOUNDS, INT_BOUNDS, SCHEMA_VERSION  # noqa: E402

IDENTITY = {name: "1" for name in COLUMNS}


def make_row(**over):
    row = dict(IDENTITY)
    row.update(
        {
            "timestamp_us": "1000",
            "seq": "0",
            "lat_deg": "37.0",
            "lon_deg": "-122.0",
            "altitude_m": "100",
            "gnss_hdop": "1.0",
            "satellites": "10",
            "accel_x": "0.0",
            "accel_y": "0.0",
            "accel_z": "9.8",
            "gyro_x": "0.0",
            "gyro_y": "0.0",
            "gyro_z": "0.0",
            "mag_x": "0.4",
            "mag_y": "0.0",
            "mag_z": "0.9",
            "temp_c": "20.0",
            "pressure_hpa": "1010.0",
            "humidity_pct": "40.0",
            "vibration_mm_s": "1.5",
            "battery_pct": "95.0",
            "bus_voltage_v": "27.8",
            "cpu_temp_c": "45.0",
            "ram_used_pct": "30.0",
            "sys_state": "1",
            "faults": "0",
        }
    )
    row.update(over)
    return row


class TestGeneratedContract(unittest.TestCase):
    def test_generated_app_version_matches_version_file(self):
        with open(os.path.join(ROOT, "VERSION"), encoding="utf-8") as fh:
            self.assertEqual(APP_VERSION, fh.read().strip())

    def test_header_matches_columns(self):
        self.assertEqual(len(COLUMNS), 36)
        self.assertEqual(COLUMNS[0], "timestamp_us")
        self.assertIn("sys_state", COLUMNS)
        self.assertIn("lat_deg", FLOAT_BOUNDS)
        self.assertIn("faults", INT_BOUNDS)

    def test_every_bounded_column_is_float_or_int(self):
        for name, (_idx, lo, hi) in FLOAT_BOUNDS.items():
            self.assertLess(lo, hi, name)
        for name, (_idx, lo, hi) in INT_BOUNDS.items():
            self.assertLess(lo, hi, name)


class TestOsmWorld(unittest.TestCase):
    def test_tile_contains_point(self):
        x, y = osm_world.latlon_to_tile(37.7749, -122.4194, 10)
        min_lat, min_lon, max_lat, max_lon = osm_world.tile_bounds(x, y, 10)
        self.assertTrue(min_lat <= 37.7749 <= max_lat)
        self.assertTrue(min_lon <= -122.4194 <= max_lon)

    def test_antimeridian_clamped(self):
        x, _y = osm_world.latlon_to_tile(0.0, 180.0, 5)
        self.assertEqual(x, 31)

    def test_region_lookup(self):
        self.assertEqual(osm_world.region_for_point(37.7749, -122.4194), "North America")
        self.assertEqual(osm_world.region_for_point(-33.8688, 151.2093), "Oceania")

    def test_invalid_lat_rejected(self):
        with self.assertRaises(ValueError):
            osm_world.latlon_to_tile(999.0, 0.0, 3)


class TestRecorderValidation(unittest.TestCase):
    def test_valid_row(self):
        ok, reason = record_sqlite.row_is_valid(make_row())
        self.assertTrue(ok, reason)

    def test_nan_row_quarantined(self):
        ok, reason = record_sqlite.row_is_valid(make_row(accel_x="nan"))
        self.assertFalse(ok)
        self.assertIn("non_finite", reason)

    def test_lat_out_of_range(self):
        ok, reason = record_sqlite.row_is_valid(make_row(lat_deg="999"))
        self.assertFalse(ok)
        self.assertIn("lat_deg", reason)

    def test_battery_out_of_range(self):
        ok, _ = record_sqlite.row_is_valid(make_row(battery_pct="101"))
        self.assertFalse(ok)


class TestAnomaly(unittest.TestCase):
    def test_clean_rows_no_findings(self):
        rows = [make_row(seq=str(i), timestamp_us=str(1000 + i * 100)) for i in range(30)]
        result = anomaly.analyse(rows)
        self.assertEqual(result["finding_count"], 0, result["findings"][:3])
        self.assertEqual(result["state_counts"], {"NOMINAL": 30})

    def test_high_vibration_finding_explained(self):
        rows = [make_row(seq=str(i)) for i in range(20)]
        rows.append(make_row(seq="20", vibration_mm_s="42.0", faults="32"))
        result = anomaly.analyse(rows)
        kinds = [f["kind"] for f in result["findings"]]
        self.assertIn("high_vibration", kinds)
        finding = next(f for f in result["findings"] if f["kind"] == "high_vibration")
        self.assertIn("42.0", finding["why"])
        self.assertTrue(finding["contributors"])

    def test_safe_state_flagged(self):
        rows = [make_row(seq=str(i)) for i in range(10)]
        rows.append(make_row(seq="10", sys_state="3"))
        kinds = [f["kind"] for f in anomaly.analyse(rows)["findings"]]
        self.assertIn("non_nominal_state", kinds)

    def test_drift_and_maintenance_reported(self):
        rows = []
        for i in range(60):
            battery = 100.0 - i * 0.5
            rows.append(make_row(seq=str(i), battery_pct=f"{battery:.2f}"))
        result = anomaly.analyse(rows)
        self.assertIn("standardised_shift", result["drift"])
        self.assertIn("records_to_20pct_battery", result["maintenance"])
        self.assertLess(result["maintenance"]["battery_slope_pct_per_record"], 0)

    def test_backends_reported_honestly(self):
        result = anomaly.analyse([make_row()])
        backends = result["model"]["backends_available"]
        self.assertEqual(set(backends), {"onnxruntime", "pytorch", "tensorflow"})
        self.assertIn("kind", result["model"])


class TestReport(unittest.TestCase):
    def _write_csv(self, path, rows):
        import csv

        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=COLUMNS)
            writer.writeheader()
            writer.writerows(rows)

    def test_summary_and_pdf_structure(self):
        with tempfile.TemporaryDirectory() as td:
            csv_path = os.path.join(td, "t.csv")
            self._write_csv(csv_path, [make_row(seq=str(i)) for i in range(5)])
            table = report.summary_rows(csv_path)
            metrics = {r["metric"] for r in table}
            self.assertIn("battery_pct", metrics)
            self.assertEqual(next(r for r in table if r["metric"] == "records")["min"], 5)
            pdf_path = os.path.join(td, "out.pdf")
            report.write_pdf_report(table, None, pdf_path, "Unit test")
            with open(pdf_path, "rb") as fh:
                data = fh.read()
            self.assertTrue(data.startswith(b"%PDF-1.4"))
            self.assertTrue(data.rstrip().endswith(b"%%EOF"))
            self.assertGreater(len(data), 500)


class TestScenarioBuild(unittest.TestCase):
    def test_city_anchor_and_region(self):
        args = types.SimpleNamespace(
            city="Tokyo",
            lat=0.0,
            lon=0.0,
            seed=7,
            altitude_m=100.0,
            heading=0.0,
            speed=10.0,
            vertical_speed=0.0,
            turn_rate=0.0,
            temp_c=15.0,
            humidity=50.0,
            satellites=9,
            hdop=1.0,
            duration_s=10.0,
            step_us=100000,
            fault_mask=0,
            fault_start=-1,
            fault_end=-1,
            name=None,
            accelerate=1,
            load_pct=45.0,
            recharge_watts=10.0,
        )
        scenario = build(args)
        self.assertEqual(scenario["region"], "Asia")
        self.assertAlmostEqual(scenario["start_lat_deg"], 35.6762)
        self.assertEqual(scenario["schema_version"], SCHEMA_VERSION)


class TestHardwareCheck(unittest.TestCase):
    def test_malformed_config_values_are_problems_not_tracebacks(self):
        self.assertEqual(hardware_check.check([1, 2]), (False, ["config must be a JSON object"]))
        ok, problems = hardware_check.check({"baud": float("inf")})
        self.assertFalse(ok)
        self.assertTrue(any("unsupported baud" in problem for problem in problems))
        pins = {"backend": "linux", "throttle_pin": 1.5}
        pins.update({key: 1 for key in ("pitch_pin", "yaw_pin", "fin_pin", "parachute_pin")})
        ok, problems = hardware_check.check(pins)
        self.assertFalse(ok)
        self.assertIn("linux backend needs throttle_pin", problems)


if __name__ == "__main__":
    unittest.main()
