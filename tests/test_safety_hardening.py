"""P0 safety hardening: default build boundary, fail-closed backend, tombstones."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE = os.path.join(ROOT, "build", "bin", "sim-engine")
VINOGRAD = os.path.join(ROOT, "tools", "vinograd.py")
SCENARIO = os.path.join(ROOT, "examples", "demo_scenario.json")


def _flag_usage(note: str) -> None:
    if shutil.which("nm") is None:  # pragma: no cover
        raise unittest.SkipTest(note)


@unittest.skipUnless(os.path.exists(ENGINE), "needs the compiled C++ engine (run `make` first)")
class TestDefaultBuildBoundary(unittest.TestCase):
    """The default binary must have no hardware-output capability at all."""

    def test_no_hardware_symbols_in_static_or_dynamic_tables(self):
        _flag_usage("nm not installed")
        import re

        pattern = r"(?i)sysfs|serial_open|linux_open|pwm_export|/dev/tty"
        for args in (["nm"], ["nm", "-D"]):
            command = [*(shutil.which(tool) or tool for tool in args), ENGINE]
            proc = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIsNone(re.search(pattern, proc.stdout), f"{args} leaked hardware symbols")

    def test_no_hardware_paths_in_strings(self):
        command = [shutil.which("strings") or "strings", ENGINE]
        proc = subprocess.run(command, capture_output=True, text=True, check=True)
        for needle in ("/sys/class/pwm", "/sys/class/gpio", "VINOGRAD_SYSFS_ROOT"):
            self.assertNotIn(needle, proc.stdout)

    def test_no_serial_or_gpio_libraries_linked(self):
        proc = subprocess.run([shutil.which("ldd") or "ldd", ENGINE], capture_output=True, text=True)
        for name in ("libserialport", "libgpiod"):
            self.assertNotIn(name, proc.stdout)

    def test_non_null_backend_exits_ex_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            for extra in (["--backend", "serial"], ["--backend", "linux"], ["--serial-device", "/dev/ttyUSB0"]):
                proc = subprocess.run(
                    [ENGINE, "run", "--scenario", SCENARIO, "--output", os.path.join(tmp, "out.csv"), *extra],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(proc.returncode, 78, (extra, proc.stderr))
                self.assertIn("no hardware backend compiled", proc.stderr)
                self.assertIn("safety.md", proc.stderr)

    def test_null_backend_still_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out.csv")
            proc = subprocess.run(
                [ENGINE, "run", "--scenario", SCENARIO, "--output", out],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(os.path.getsize(out) > 0)

    def test_engine_runs_the_actuator_dead_man_watchdog(self):
        generator = os.path.join(ROOT, "simulation", "python-scenarios", "generate_scenario.py")
        with tempfile.TemporaryDirectory() as tmp:
            for step_us, expected in ((100000, False), (1000000, True)):
                with self.subTest(step_us=step_us):
                    scenario = os.path.join(tmp, f"scenario-{step_us}.json")
                    events = os.path.join(tmp, f"events-{step_us}.json")
                    make = subprocess.run(
                        [
                            sys.executable,
                            generator,
                            "--output",
                            scenario,
                            "--guidance",
                            "--duration-s",
                            "3",
                            "--step-us",
                            str(step_us),
                        ],
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(make.returncode, 0, make.stderr)
                    run = subprocess.run(
                        [
                            ENGINE,
                            "run",
                            "--scenario",
                            scenario,
                            "--output",
                            os.path.join(tmp, f"out-{step_us}.csv"),
                            "--events",
                            events,
                        ],
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(run.returncode, 0, run.stderr)
                    with open(events, encoding="utf-8") as fh:
                        details = [event["detail"] for event in json.load(fh)["events"]]
                    self.assertEqual("faults=16" in details, expected, details)

    def test_scenario_cannot_disable_interlocks(self):
        with open(SCENARIO, encoding="utf-8") as fh:
            scenario = json.load(fh)
        keys = (
            "interlock_arm_switch",
            "interlock_health",
            "interlock_abort_on_unsafe",
            "interlock_geofence",
            "interlock_over_g",
        )
        for key in keys:
            with self.subTest(key=key), tempfile.TemporaryDirectory() as tmp:
                path = os.path.join(tmp, "scenario.json")
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump({**scenario, key: False}, fh)
                proc = subprocess.run(
                    [
                        ENGINE,
                        "run",
                        "--scenario",
                        path,
                        "--output",
                        os.path.join(tmp, "out.csv"),
                        "--arm",
                        "--steps",
                        "5",
                    ],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertIn("interlocks_always_full:" + key, proc.stderr)
        # Explicit true flags are still accepted.
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "scenario.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({**scenario, **{key: True for key in keys}}, fh)
            proc = subprocess.run(
                [ENGINE, "run", "--scenario", path, "--output", os.path.join(tmp, "out.csv"), "--steps", "5"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)


class TestCliTombstones(unittest.TestCase):
    def _run(self, *args: str, stdin=subprocess.DEVNULL) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, VINOGRAD, *args], capture_output=True, text=True, cwd=ROOT, stdin=stdin)

    def test_interlocks_none_removed_with_tombstone(self):
        proc = self._run("run", "--guidance", "--arm", "--interlocks", "none")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("--interlocks none was removed in 4.0.0", proc.stderr)
        self.assertIn("docs/safety.md", proc.stderr)
        self.assertIn("--backend null", proc.stderr)

    def test_hardware_backend_needs_hardware_and_ack(self):
        proc = self._run("run", "--guidance", "--arm", "--backend", "serial")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("hardware output requires --hardware", proc.stderr)
        proc = self._run("run", "--guidance", "--arm", "--backend", "serial", "--hardware")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("requires --ack", proc.stderr)
        proc = self._run(
            "run", "--guidance", "--arm", "--backend", "serial", "--hardware", "--ack", "I have read docs/safety.md"
        )
        # Non-interactive stdin is refused before any hardware is opened.
        self.assertEqual(proc.returncode, 2)
        self.assertIn("interactive TTY", proc.stderr)

    def test_scenario_generator_rejects_interlocks_none(self):
        proc = subprocess.run(
            [
                sys.executable,
                os.path.join(ROOT, "simulation", "python-scenarios", "generate_scenario.py"),
                "--output",
                os.devnull,
                "--interlocks",
                "none",
            ],
            capture_output=True,
            text=True,
            cwd=ROOT,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("removed in 4.0.0", proc.stderr)

    def test_generated_scenario_always_has_full_interlocks(self):
        sys.path.insert(0, os.path.join(ROOT, "simulation", "python-scenarios"))
        import generate_scenario

        scenario = generate_scenario.build(
            generate_scenario.argparse.Namespace(
                city=None,
                lat=0.0,
                lon=0.0,
                altitude_m=0.0,
                duration_s=1.0,
                step_us=100000,
                seed=1,
                name="x",
                guidance=True,
                interlocks="full",
                heading=90.0,
                speed=15.0,
                vertical_speed=0.0,
                turn_rate=2.0,
                temp_c=20.0,
                humidity=45.0,
                satellites=11,
                hdop=0.8,
                accelerate=1,
                load_pct=45.0,
                recharge_watts=10.0,
                dry_mass_kg=18.0,
                prop_mass_kg=6.0,
                thrust_n=900.0,
                burn_time_s=6.0,
                drag_area=0.009,
                target_apogee_m=3000.0,
                geofence_radius_m=2000.0,
                max_g=12.0,
                max_pitch_deg=20.0,
                fault_mask=0,
                fault_start=-1,
                fault_end=-1,
            )
        )
        for key in (
            "interlock_arm_switch",
            "interlock_health",
            "interlock_abort_on_unsafe",
            "interlock_geofence",
            "interlock_over_g",
        ):
            self.assertTrue(scenario[key], key)


if __name__ == "__main__":
    unittest.main()
