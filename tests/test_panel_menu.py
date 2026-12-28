"""Panel menu: small-display fit, GPIO buttons, catalogue tree, single-extract downloads."""

import contextlib
import http.server
import io
import json
import os
import sys
import tempfile
from typing import ClassVar
import threading
import types
import unittest

ROOT = os.path.normpath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "simulation", "python-scenarios"))

import generate_scenario  # noqa: E402
import osm_catalog  # noqa: E402
import osm_fetch  # noqa: E402
import osm_ingest  # noqa: E402
import panel_menu  # noqa: E402
import sqlite3  # noqa: E402
import vinograd  # noqa: E402
import time  # noqa: E402


class TestCatalogue(unittest.TestCase):
    DOC: ClassVar[dict] = {
        "features": [
            {"properties": {"id": "europe", "name": "Europe", "parent": None, "urls": {"pbf": "http://x/europe.pbf"}}},
            {
                "properties": {
                    "id": "monaco",
                    "name": "Monaco",
                    "parent": "europe",
                    "urls": {"pbf": "http://x/monaco.pbf"},
                }
            },
            {"properties": {"id": "us/alabama", "name": "Alabama", "parent": "us", "urls": {"pbf": "http://x/al.pbf"}}},
            {"properties": {"id": "nopbf", "name": "No", "parent": None, "urls": {}}},
        ]
    }

    def test_tree_and_top_level(self):
        nodes = osm_catalog._from_geofabrik_index(self.DOC)
        self.assertNotIn("nopbf", nodes)
        self.assertEqual([n["id"] for n in osm_catalog.children(nodes, "")], ["europe"])
        self.assertTrue(osm_catalog.children(nodes, "")[0]["has_children"])
        self.assertFalse(osm_catalog.children(nodes, "europe")[0]["has_children"])
        self.assertEqual(osm_catalog.path_of(nodes, "monaco"), ["Europe", "Monaco"])

    def test_human_sizes(self):
        self.assertEqual(osm_catalog.human(None), "size ?")
        self.assertEqual(osm_catalog.human(2048), "2 KB")
        self.assertEqual(osm_catalog.human(5 * 1024**3), "5.0 GB")


class TestDownloadScope(unittest.TestCase):
    def test_planet_and_traversal_refused(self):
        for bad in ("planet", "../x", "a/../b", "Europe;rm"):
            with self.assertRaises(SystemExit):
                osm_fetch.target_path(bad)
        self.assertNotIn("planet", osm_fetch.REGIONS)

    def test_progress_and_cancel_keeps_part(self):
        with tempfile.TemporaryDirectory() as tmp:
            payload = b"\x00\x00OSMHeader" + b"x" * (3 << 20)
            srv_dir = os.path.join(tmp, "srv")
            os.makedirs(srv_dir)
            with open(os.path.join(srv_dir, "m.pbf"), "wb") as fh:
                fh.write(payload)

            class Quiet(http.server.SimpleHTTPRequestHandler):
                def __init__(self, *a, **k):
                    super().__init__(*a, directory=srv_dir, **k)

                def log_message(self, *a):
                    pass

            class QuietServer(http.server.ThreadingHTTPServer):
                def handle_error(self, request, client_address):
                    pass  # the cancel case deliberately drops the connection

            httpd = QuietServer(("127.0.0.1", 0), Quiet)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            url = f"http://127.0.0.1:{httpd.server_address[1]}/m.pbf"
            os.environ["VINOGRAD_MAPS"] = os.path.join(tmp, "maps")
            orig = osm_fetch._resolve
            osm_fetch._resolve = lambda key: url
            try:
                calls = []
                with contextlib.redirect_stderr(io.StringIO()):
                    rc = osm_fetch.download("tiny", quiet=True, progress=lambda d, t: calls.append((d, t)))
                self.assertEqual(rc, 0)
                self.assertEqual(calls[-1][0], len(payload))
                self.assertEqual(calls[-1][1], len(payload))
                self.assertTrue(os.path.exists(osm_fetch.target_path("tiny")))

                def cancel(d, t):
                    raise KeyboardInterrupt

                os.remove(osm_fetch.target_path("tiny"))
                with self.assertRaises(KeyboardInterrupt):
                    osm_fetch.download("tiny", quiet=True, progress=cancel)
            finally:
                osm_fetch._resolve = orig
                os.environ.pop("VINOGRAD_MAPS", None)
                httpd.shutdown()
                httpd.server_close()


class TestPanel(unittest.TestCase):
    def _run(self, keys, cols, rows):
        buf = io.StringIO()
        disp = panel_menu.PlainDisplay(cols, rows, out=buf)
        ui = panel_menu.UI(disp, panel_menu.ScriptKeys(keys))
        with contextlib.suppress(panel_menu.Quit):
            panel_menu.App(ui, offline=True, persist=False).main()
        return disp.frames

    def test_every_frame_fits_the_panel(self):
        # About, Network-free paths, mission menu, number spinner, back out.
        keys = "DDDSSBDSSSDDDDDDDBBBB"
        for cols, rows in ((16, 2), (20, 4), (40, 8)):
            frames = self._run(keys, cols, rows)
            self.assertGreater(len(frames), 5)
            for fr in frames:
                self.assertEqual(len(fr), rows)
                for line in fr:
                    self.assertEqual(len(line), cols)

    def test_cursor_wraps_and_back_quits(self):
        frames = self._run("UB", 20, 4)  # UP wraps to last item, BACK quits
        self.assertTrue(
            any(ln.startswith(">Quit") for ln in frames[-1] + frames[0])
            or any(ln.startswith(">Quit") for ln in frames[1])
        )

    def test_number_spinner(self):
        def spin(keys, initial=""):
            ui = panel_menu.UI(panel_menu.PlainDisplay(20, 4, out=io.StringIO()), panel_menu.ScriptKeys(keys))
            return ui.number("t", initial)

        # S adds '0'; UP selects '1'; S adds it; 11 more UPs reach "OK"; S finishes.
        self.assertEqual(spin("SUS" + "U" * 11 + "S"), "01")
        # BACK deletes the last char; BACK on empty cancels.
        self.assertEqual(spin("B" + "D" + "S", "12"), "1")  # D wraps to OK
        self.assertIsNone(spin("B"))

    def test_gpio_buttons_with_fake_sysfs(self):
        with tempfile.TemporaryDirectory() as root:
            for n in (5, 6, 13, 19):
                os.makedirs(f"{root}/class/gpio/gpio{n}")
                with open(f"{root}/class/gpio/gpio{n}/value", "w") as fh:
                    fh.write("1")  # released (pull-up)
            os.makedirs(f"{root}/class/gpio", exist_ok=True)
            os.environ["VINOGRAD_SYSFS_ROOT"] = root
            try:
                g = panel_menu.GpioKeys(
                    {panel_menu.UP: 5, panel_menu.DOWN: 6, panel_menu.SELECT: 13, panel_menu.BACK: 19}, debounce_s=0.0
                )
                self.assertIsNone(g.poll())
                with open(f"{root}/class/gpio/gpio13/value", "w") as fh:
                    fh.write("0")
                self.assertEqual(g.read(timeout=0.5), panel_menu.SELECT)
                self.assertIsNone(g.poll())  # held: SELECT does not repeat
                with open(f"{root}/class/gpio/gpio13/value", "w") as fh:
                    fh.write("1")
                self.assertIsNone(g.poll())
                with open(f"{root}/class/gpio/gpio6/value", "w") as fh:
                    fh.write("0")
                self.assertEqual(g.read(timeout=0.5), panel_menu.DOWN)
            finally:
                os.environ.pop("VINOGRAD_SYSFS_ROOT", None)

    def test_gpio_spec_parser(self):
        self.assertEqual(panel_menu.parse_gpio("up=5,down=6,select=13,back=19")[panel_menu.BACK], 19)
        with self.assertRaises(SystemExit):
            panel_menu.parse_gpio("up=5")


class TestLogic(unittest.TestCase):
    def test_gpio_debounce_rejects_glitch_and_base_offset(self):
        with tempfile.TemporaryDirectory() as root:
            for n in (105, 106, 113, 119):  # pins 5,6,13,19 + base 100
                os.makedirs(f"{root}/class/gpio/gpio{n}")
                with open(f"{root}/class/gpio/gpio{n}/value", "w") as fh:
                    fh.write("1")
            os.environ["VINOGRAD_SYSFS_ROOT"] = root
            try:
                g = panel_menu.GpioKeys(
                    {panel_menu.UP: 5, panel_menu.DOWN: 6, panel_menu.SELECT: 13, panel_menu.BACK: 19},
                    debounce_s=0.05,
                    base=100,
                )
                path = f"{root}/class/gpio/gpio113/value"
                with open(path, "w") as fh:
                    fh.write("0")
                self.assertIsNone(g.poll())  # first sighting only starts the timer
                with open(path, "w") as fh:
                    fh.write("1")  # released inside the debounce window
                self.assertIsNone(g.poll())
                time.sleep(0.07)
                self.assertIsNone(g.poll())  # glitch must not fire later
                with open(path, "w") as fh:
                    fh.write("0")
                self.assertIsNone(g.poll())
                time.sleep(0.07)
                self.assertEqual(g.poll(), panel_menu.SELECT)
            finally:
                os.environ.pop("VINOGRAD_SYSFS_ROOT", None)

    def test_confirm_shows_prompt_on_two_row_panel(self):
        disp = panel_menu.PlainDisplay(16, 2, out=io.StringIO())
        ui = panel_menu.UI(disp, panel_menu.ScriptKeys("S"))
        self.assertTrue(ui.confirm(["Download map?", "Monaco 694 KB"], "Yes", "No"))
        self.assertIn("Download map?", disp.frames[0][0])
        self.assertIn("[Yes]", disp.frames[0][1])

    def test_viewer_wraps_long_lines(self):
        disp = panel_menu.PlainDisplay(16, 4, out=io.StringIO())
        ui = panel_menu.UI(disp, panel_menu.ScriptKeys("DDDS"))
        ui.viewer("R", ['{"ok": true, "telemetry": "build/vinograd/telemetry.csv"}'])
        seen = "".join(ln.strip() for f in disp.frames for ln in f[1:])
        self.assertIn("telemetry.csv", seen)  # wrapped across rows, not clipped
        self.assertNotIn("~", "".join("".join(f) for f in disp.frames))

    def test_bbox_around(self):
        a, b, c, d = (float(x) for x in panel_menu.bbox_around(43.7, 7.4, 25).split(","))
        self.assertAlmostEqual((c - a) / 2, 25 / 111.0, places=3)
        self.assertGreater(d - b, c - a)  # longitude span widens with latitude
        lo = panel_menu.bbox_around(89.9, 0, 500).split(",")
        self.assertLessEqual(float(lo[2]), 90.0)

    def _index_db(self, path, rows):
        conn = sqlite3.connect(path)
        conn.execute(
            "CREATE TABLE osm_features(name TEXT, kind TEXT, centroid_lat REAL, "
            "centroid_lon REAL, cell_lat INT, cell_lon INT)"
        )
        conn.executemany("INSERT INTO osm_features VALUES(?,?,?,?,?,?)", rows)
        conn.commit()
        conn.close()

    def test_map_centre_is_densest_cell_not_average(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "i.sqlite")
            rows = [(f"c{i}", "city", 43.7 + i * 1e-4, 7.4, 43, 7) for i in range(20)]
            rows += [("far", "town", -33.9, 151.2, -34, 151)]  # one far outlier
            self._index_db(db, rows)
            orig = vinograd.index_path
            vinograd.index_path = lambda: db
            try:
                app = panel_menu.App(
                    panel_menu.UI(panel_menu.PlainDisplay(20, 4, out=io.StringIO()), panel_menu.ScriptKeys("")),
                    offline=True,
                    persist=False,
                )
                lat, lon = app.map_centre()
                self.assertAlmostEqual(lat, 43.7, delta=0.01)
                self.assertAlmostEqual(lon, 7.4, delta=0.01)
            finally:
                vinograd.index_path = orig

    def test_failed_map_load_keeps_previous_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "idx.sqlite")
            self._index_db(db, [("keep", "city", 1.0, 1.0, 1, 1)])
            bad = os.path.join(tmp, "bad.json")
            with open(bad, "w") as fh:
                fh.write("this is not geojson")
            orig = vinograd.index_path
            vinograd.index_path = lambda: db
            try:
                ok, _msg = vinograd.map_load("json:" + bad, quiet=True)
                self.assertFalse(ok)
                with contextlib.closing(sqlite3.connect(db)) as conn:
                    names = [r[0] for r in conn.execute("SELECT name FROM osm_features")]
                self.assertEqual(names, ["keep"])
                self.assertFalse(os.path.exists(db + ".new"))
            finally:
                vinograd.index_path = orig

    @unittest.skipUnless(
        os.path.exists(os.path.join(ROOT, "build", "bin", "sim-engine")),
        "needs the compiled C++ engine build/bin/sim-engine (it runs a real mission): "
        "run `make build/bin/sim-engine` or `make` first",
    )
    def test_hardware_output_from_panel_fails_closed_without_opt_in(self):
        # Map>Bundled world, Mission>Output=serial, RUN. The panel does not
        # grant the hardware opt-in, so the run fails closed and says why.
        keys = "SDDSSDSDDDDDSDSDSS"
        disp = panel_menu.PlainDisplay(40, 8, out=io.StringIO())
        ui = panel_menu.UI(disp, panel_menu.ScriptKeys(keys))
        with contextlib.suppress(panel_menu.Quit):
            panel_menu.App(ui, offline=True, persist=False).main()
        text = "\n".join("\n".join(f) for f in disp.frames)
        self.assertIn("Result", text)
        self.assertIn("FAILED rc=2", text)
        self.assertIn("hardware output requires", text)
        self.assertIn("docs/safety.md", text)

    def test_malformed_settings_keep_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = os.path.join(tmp, "panel_settings.json")
            s = panel_menu.Settings()
            for raw in (
                "[1, 2]",
                '{"anchor": [91, 0], "duration": -5}',
                '{"anchor": [true, 1], "duration": true}',
                '{"anchor": ["nan", 0], "duration": "60"}',
            ):
                with self.subTest(raw=raw):
                    with open(st, "w", encoding="utf-8") as fh:
                        fh.write(raw)
                    s.load(st)
                    self.assertEqual(s.anchor, (43.7384, 7.4246))
                    self.assertEqual(s.duration, 60.0)

    def test_settings_persist_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = os.path.join(tmp, "panel_settings.json")
            s1 = panel_menu.Settings()
            s1.anchor = (64.1466, -21.9426)
            s1.duration = 300.0
            s1.backend = "serial"
            s1.serial_device = "/dev/ttyACM0"
            s1.map_label = "Iceland"
            s1.save(st)
            s2 = panel_menu.Settings()
            s2.load(st)
            self.assertEqual(s2.anchor, (64.1466, -21.9426))
            self.assertEqual(s2.duration, 300.0)
            self.assertEqual(s2.interlocks, "full")
            self.assertEqual(s2.backend, "serial")
            self.assertEqual(s2.serial_device, "/dev/ttyACM0")
            self.assertEqual(s2.map_label, "Iceland")

    def test_stored_interlocks_none_loads_as_full_and_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = os.path.join(tmp, "panel_settings.json")
            with open(st, "w", encoding="utf-8") as fh:
                json.dump({"interlocks": "none"}, fh)
            s2 = panel_menu.Settings()
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                s2.load(st)
            self.assertEqual(s2.interlocks, "full")
            self.assertIn("W_CFG_INTERLOCKS_COERCED", err.getvalue())
            self.assertIn("'none'", err.getvalue())
            self.assertEqual(len(s2.interlock_warnings), 1)
            # Saving writes the only supported value back.
            s2.save(st)
            with open(st, encoding="utf-8") as fh:
                self.assertEqual(json.load(fh)["interlocks"], "full")

    def test_gpio_auto_reads_panel_json(self):
        pins = panel_menu.parse_gpio("auto")
        self.assertEqual(set(pins.keys()), {panel_menu.UP, panel_menu.DOWN, panel_menu.SELECT, panel_menu.BACK})

    def test_hardware_screen_safe_frame_over_pty(self):
        import pty
        import select

        master, slave = pty.openpty()
        slave_name = os.ttyname(slave)
        try:
            disp = panel_menu.PlainDisplay(40, 8, out=io.StringIO())
            # Hardware menu: item 1 (Check config), ack, item 2 (Send safe frame), ack, back
            ui = panel_menu.UI(disp, panel_menu.ScriptKeys("DSSDSSB"))
            app = panel_menu.App(ui, offline=True, persist=False)
            app.s.backend = "serial"
            app.s.serial_device = slave_name
            with contextlib.suppress(panel_menu.Quit):
                app.hardware_screen()
            ready, _, _ = select.select([master], [], [], 1.0)
            self.assertTrue(ready, "no safe frame received on PTY")
            data = os.read(master, 256).decode("ascii", "replace")
            self.assertTrue(data.startswith("VG1,4294967295,0,1,0,0,0,0,1000,"), data)
            text = "\n".join("\n".join(f) for f in disp.frames)
            self.assertIn("Status: OK", text)
            self.assertIn("Safe frame sent", text)
        finally:
            os.close(master)
            os.close(slave)

    @staticmethod
    def _read_pty_until(fd, done, timeout=5.0):
        """Accumulate PTY output until done(text) is true or the deadline passes.

        A single os.read can return only the tty echo of what the test wrote,
        so keep reading and return everything collected so far.
        """
        import select

        deadline = time.monotonic() + timeout
        buf = b""
        while True:
            text = buf.decode("ascii", "replace")
            if done(text):
                return text
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return text
            ready, _, _ = select.select([fd], [], [], remaining)
            if not ready:
                continue
            try:
                chunk = os.read(fd, 1024)
            except OSError:
                return text
            if not chunk:
                return text
            buf += chunk

    def test_monitor_peripherals_over_pty(self):
        import pty

        payload = (
            json.dumps(
                {
                    "node": "vinograd-esp32",
                    "radar_m": 120.0,
                    "lidar_m": 42.0,
                    "sonar_m": 1.2,
                    "temp_c": 21.0,
                    "pressure_hpa": 1012.0,
                    "btn_arm": 0,
                    "btn_abort": 0,
                    "crc_errors": 0,
                }
            )
            + "\n"
        )
        for cols, rows in ((20, 4), (16, 2)):
            with self.subTest(size=f"{cols}x{rows}"):
                master, slave = pty.openpty()
                slave_name = os.ttyname(slave)
                try:
                    os.write(master, payload.encode("ascii"))
                    disp = panel_menu.PlainDisplay(cols, rows, out=io.StringIO())
                    # Hardware menu: item 3 (Monitor peripherals), BACK from monitor, BACK from hardware
                    ui = panel_menu.UI(disp, panel_menu.ScriptKeys("DDDSBB"))
                    app = panel_menu.App(ui, offline=True, persist=False)
                    app.s.backend = "serial"
                    app.s.serial_device = slave_name
                    with contextlib.suppress(panel_menu.Quit):
                        app.hardware_screen()
                    for fr in disp.frames:
                        self.assertEqual(len(fr), rows)
                        for line in fr:
                            self.assertEqual(len(line), cols)
                    tx = self._read_pty_until(
                        master,
                        lambda t: any(
                            line.startswith("VG1,4294967295,0,1,0,0,0,0,1000,") for line in t.split("\n")[:-1]
                        ),
                    )
                    self.assertTrue(tx, "no safe frame heartbeat received on PTY")
                    self.assertTrue(
                        any(line.startswith("VG1,4294967295,0,1,0,0,0,0,1000,") for line in tx.splitlines()),
                        tx,
                    )
                    text = "\n".join("\n".join(f) for f in disp.frames)
                    self.assertIn("120", text)
                    self.assertIn("42", text)
                    self.assertIn("1.2", text)
                    self.assertIn("21", text)
                    self.assertIn("1012", text)
                finally:
                    os.close(master)
                    os.close(slave)

    def test_legacy_db_migration_and_pick_place_categories(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "legacy.sqlite")
            self._index_db(
                db,
                [
                    ("Nice", "city", 43.7, 7.26, 43, 7),
                    ("Mont Agel", "peak", 43.77, 7.42, 43, 7),
                ],
            )
            orig = vinograd.index_path
            vinograd.index_path = lambda: db
            try:
                # Unmigrated 6-column DB works in pick_place() without SQL errors.
                disp0 = panel_menu.PlainDisplay(40, 8, out=io.StringIO())
                ui0 = panel_menu.UI(disp0, panel_menu.ScriptKeys("DDSSSS"))
                app0 = panel_menu.App(ui0, offline=True, persist=False)
                with contextlib.suppress(panel_menu.Quit):
                    app0.pick_place()
                self.assertAlmostEqual(app0.s.anchor[0], 43.77, places=2)

                # Auto-migrate 6-column legacy DB via osm_ingest.connect().
                conn = osm_ingest.connect(db)
                try:
                    cols = {r[1] for r in conn.execute("PRAGMA table_info(osm_features)")}
                    self.assertTrue({"subtype", "ele_m", "radius_m"}.issubset(cols))
                    conn.executemany(
                        "INSERT INTO osm_features(name, kind, centroid_lat, centroid_lon, "
                        "cell_lat, cell_lon, subtype, ele_m, radius_m) VALUES(?,?,?,?,?,?,?,?,?)",
                        [
                            ("Cime Peak", "natural", 43.8, 7.45, 43, 7, "peak", 1148.0, 0.0),
                            ("Pad Alpha", "aeroway", 43.73, 7.41, 43, 7, "helipad", 25.0, 10.0),
                        ],
                    )
                    conn.commit()
                finally:
                    conn.close()

                # Category 2 = "Peaks & Terrain" (DDS): shows ele_m and filters out pads/cities.
                disp1 = panel_menu.PlainDisplay(40, 8, out=io.StringIO())
                ui1 = panel_menu.UI(disp1, panel_menu.ScriptKeys("DDSSSS"))
                app1 = panel_menu.App(ui1, offline=True, persist=False)
                with contextlib.suppress(panel_menu.Quit):
                    app1.pick_place()
                rendered1 = "\n".join("\n".join(f) for f in disp1.frames)
                self.assertIn("Cime Peak (peak 1148m)", rendered1)
                self.assertNotIn("Pad Alpha", rendered1)
                self.assertNotIn("Nice", rendered1)
                self.assertAlmostEqual(app1.s.anchor[0], 43.8, places=2)

                # Category 1 = "Aerodromes & Pads" (DS).
                disp2 = panel_menu.PlainDisplay(40, 8, out=io.StringIO())
                ui2 = panel_menu.UI(disp2, panel_menu.ScriptKeys("DSSSS"))
                app2 = panel_menu.App(ui2, offline=True, persist=False)
                with contextlib.suppress(panel_menu.Quit):
                    app2.pick_place()
                rendered2 = "\n".join("\n".join(f) for f in disp2.frames)
                self.assertIn("Pad Alpha (helipad 25m)", rendered2)
                self.assertAlmostEqual(app2.s.anchor[0], 43.73, places=2)
            finally:
                vinograd.index_path = orig

    def test_generate_scenario_map_db_elevation_coupling(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "map.sqlite")
            lat0, lon0 = 43.7384, 7.4246
            conn = osm_ingest.connect(db)
            try:
                # Peak ~4 km away: beyond 750 m peak radius, inside 10 km terrain radius.
                osm_ingest.insert(
                    conn,
                    "test",
                    "Far Peak",
                    "natural",
                    lat0 + 4000.0 / 111000.0,
                    lon0,
                    0,
                    subtype="peak",
                    ele_m=1148.0,
                    radius_m=0.0,
                )
                conn.commit()
            finally:
                conn.close()

            ns_base = dict(
                city=None,
                lat=lat0,
                lon=lon0,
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
                map_db=db,
            )
            sc1 = generate_scenario.build(types.SimpleNamespace(**ns_base))
            self.assertEqual(sc1["ground_elevation_m"], 0.0)
            self.assertEqual(sc1["max_terrain_ele_m"], 1148.0)

            # Nearby pad ~1.5 km away (within 3000 m): lifts ground_elevation_m.
            conn = osm_ingest.connect(db)
            try:
                osm_ingest.insert(
                    conn,
                    "test",
                    "Launch Pad",
                    "aeroway",
                    lat0 + 1500.0 / 111000.0,
                    lon0,
                    1,
                    subtype="helipad",
                    ele_m=42.5,
                    radius_m=15.0,
                )
                conn.commit()
            finally:
                conn.close()

            out_json = os.path.join(tmp, "scenario.json")
            with contextlib.redirect_stdout(io.StringIO()):
                rc = generate_scenario.main(
                    [
                        "--output",
                        out_json,
                        "--lat",
                        str(lat0),
                        "--lon",
                        str(lon0),
                        "--map-db",
                        db,
                        "--wind-speed-mps",
                        "5.5",
                        "--wind-dir-deg",
                        "180.0",
                    ]
                )
            self.assertEqual(rc, 0)
            with open(out_json, encoding="utf-8") as fh:
                sc2 = json.load(fh)
            self.assertEqual(sc2["ground_elevation_m"], 42.5)
            self.assertEqual(sc2["max_terrain_ele_m"], 1148.0)
            self.assertGreater(sc2["nearest_obstacle_dist_m"], 1400.0)
            self.assertLess(sc2["nearest_obstacle_dist_m"], 1600.0)
            self.assertEqual(sc2["wind_speed_mps"], 5.5)
            self.assertEqual(sc2["wind_dir_deg"], 180.0)
            for k, v in sc2.items():
                self.assertIsInstance(v, (str, int, float, bool), f"non-scalar key {k}")


if __name__ == "__main__":
    unittest.main()
