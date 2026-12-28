#!/usr/bin/env python3
"""vinograd · виноград — command-line mission console.

Ground-based simulation console for the vinograd research platform. It
is a COMMAND-LINE UI only: no browser, no graphics. It drives the same
tools the test suite drives, so what you see here is what is tested.

Flow (interactive):
  1. choose a map source: bundled world, a real OSM region download,
     a local .osm.pbf, or an existing index;
  2. load the map and pick an anchor (a named place or coordinates);
  3. configure the mission (duration, guidance experiment, arming);
  4. run the simulation, validate both streams, analyse and report.

EXPERIMENT ONLY. Guidance/actuator output is simulated and interlocked.
Do not use this to control a real rocket. See LICENSE and README.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "simulation", "python-scenarios"))

import osm_fetch  # noqa: E402
import osm_pbf  # noqa: E402

BANNER = r"""
 __   __ _             _
 \ \ / /(_) _ __    __| |  ___   _ __   __ _
  \ V / | || '_ \  / _` | / _ \ | '__| / _` |   виноград
   |_|  |_||_| |_| \__,_| \___/ |_|    \__, |
                                       |___/
 ground-based simulation console · experiment only · not flight software
"""


def say(msg: str) -> None:
    print(msg, flush=True)


def ask(prompt: str, default: str = "") -> str:
    try:
        value = input(f"{prompt}{f' [{default}]' if default else ''}: ").strip()
    except EOFError:
        return default
    return value or default


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=ROOT, text=True, **kw)  # noqa: S603 (argv list, no shell)


# --------------------------------------------------------------------- maps
def index_path() -> str:
    return os.path.join(ROOT, "storage", "vinograd_map.sqlite")


def map_list() -> int:
    print(
        json.dumps(
            {
                "bundled": {
                    "name": "world overview (simplified, offline)",
                    "path": "scenarios/osm/world_overview.geojson",
                },
                "downloadable": [{"key": k, "name": v[1], "size": v[2]} for k, v in sorted(osm_fetch.REGIONS.items())],
                "index": index_path(),
            },
            indent=2,
        )
    )
    return 0


def map_load(
    source: str, quiet: bool = False, bbox: str | None = None, max_features: int | None = None
) -> tuple[bool, str]:
    """Load a map source into the SQLite index. Returns (ok, message).

    `bbox` ("minlat,minlon,maxlat,maxlon") clips indexing to one region
    of a large local file. Only single extracts are downloaded
    (`region:<id>`); the whole planet is never fetched."""
    os.makedirs(os.path.dirname(index_path()), exist_ok=True)
    if source == "world":
        path = os.path.join(ROOT, "scenarios", "osm", "world_overview.geojson")
    elif source.startswith("region:"):
        key = source.split(":", 1)[1]
        rc = osm_fetch.download(key, quiet=quiet)
        if rc != 0:
            return False, "download failed"
        path = osm_fetch.target_path(key)
    elif source.startswith("pbf:") or source.startswith("json:"):
        path = source.split(":", 1)[1]
    else:
        return False, f"unknown map source {source!r}"

    if not os.path.exists(path):
        return False, f"map file not found: {path}"
    # Rebuild the index for a new source (mixing two maps silently would
    # make anchors ambiguous) into a temp file, and swap it in only on
    # success: a failed or interrupted load never destroys the working map.
    new_db = index_path() + ".new"
    if os.path.exists(new_db):
        os.remove(new_db)
    proc_cmd = [sys.executable, os.path.join(HERE, "osm_ingest.py"), path, "--db", new_db]
    if bbox:
        proc_cmd += ["--bbox", bbox]
    if max_features:
        proc_cmd += ["--max-features", str(max_features)]
    proc = run(proc_cmd, capture_output=True)
    if proc.returncode != 0:
        if os.path.exists(new_db):
            os.remove(new_db)
        return False, f"ingest failed: {proc.stderr.strip()[:300]}"
    os.replace(new_db, index_path())
    summary = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else "{}"
    return True, f"{path} -> {summary}"


def query_cell(lat: float, lon: float, limit: int = 8) -> list[dict]:
    import sqlite3

    if not os.path.exists(index_path()):
        return []
    with contextlib.closing(sqlite3.connect(index_path())) as conn:
        rows = conn.execute(
            "SELECT name, kind, centroid_lat, centroid_lon FROM osm_features "
            "WHERE cell_lat=? AND cell_lon=? ORDER BY name LIMIT ?",
            (int(lat // 1), int(lon // 1), limit),
        ).fetchall()
    return [{"name": r[0], "kind": r[1], "lat": r[2], "lon": r[3]} for r in rows]


def nearest_feature(lat: float, lon: float, limit: int = 8) -> list[dict]:
    """Cheap nearest search within the 3x3 degree cell neighbourhood."""
    import sqlite3

    if not os.path.exists(index_path()):
        return []
    cells = [(int(lat // 1) + dy, int(lon // 1) + dx) for dy in (-1, 0, 1) for dx in (-1, 0, 1)]
    best: list[tuple[float, dict]] = []
    with contextlib.closing(sqlite3.connect(index_path())) as conn:
        for cy, cx in cells:
            for name, kind, flat, flon in conn.execute(
                "SELECT name, kind, centroid_lat, centroid_lon FROM osm_features "
                "WHERE cell_lat=? AND cell_lon=? LIMIT 2000",
                (cy, cx),
            ):
                d2 = (flat - lat) ** 2 + (flon - lon) ** 2
                best.append((d2, {"name": name, "kind": kind, "lat": flat, "lon": flon}))
    best.sort(key=lambda p: p[0])
    return [b[1] for b in best[:limit]]


# ------------------------------------------------------------------ mission
def build_scenario(args, anchor: tuple[float, float], path: str) -> None:
    cmd = [
        sys.executable,
        os.path.join(ROOT, "simulation", "python-scenarios", "generate_scenario.py"),
        "--output",
        path,
        "--lat",
        str(anchor[0]),
        "--lon",
        str(anchor[1]),
        "--duration-s",
        str(args.duration),
        "--seed",
        str(args.seed),
        "--name",
        args.name,
    ]
    if args.city:
        cmd = [c for c in cmd]
        cmd += ["--city", args.city]
    if getattr(args, "guidance", False):
        cmd += ["--guidance", "--interlocks", "full"]
    if os.path.exists(index_path()):
        cmd += ["--map-db", index_path()]
    wind_speed = getattr(args, "wind_speed", None)
    if wind_speed is None:
        wind_speed = getattr(args, "wind_speed_mps", None)
    if wind_speed is not None:
        cmd += ["--wind-speed-mps", str(wind_speed)]
    wind_dir = getattr(args, "wind_dir", None)
    if wind_dir is None:
        wind_dir = getattr(args, "wind_dir_deg", None)
    if wind_dir is not None:
        cmd += ["--wind-dir-deg", str(wind_dir)]
    run(cmd, capture_output=True, check=True)


def _append_track_landmarks(track_geojson: str, anchor: tuple[float, float]) -> None:
    import sqlite3

    if not (os.path.exists(track_geojson) and os.path.exists(index_path())):
        return
    conn = sqlite3.connect(index_path())
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(osm_features)")}
        if not {"name", "kind", "centroid_lat", "centroid_lon", "cell_lat", "cell_lon"}.issubset(cols):
            return
        has_subtype = "subtype" in cols
        has_ele = "ele_m" in cols
        sel_cols = [
            "name",
            "kind",
            "centroid_lat",
            "centroid_lon",
            "subtype" if has_subtype else "''",
            "ele_m" if has_ele else "NULL",
        ]
        c_lat = int(anchor[0] // 1)
        c_lon = int(anchor[1] // 1)
        rows = conn.execute(
            f"SELECT {', '.join(sel_cols)} FROM osm_features "  # noqa: S608 (fixed column list)
            "WHERE cell_lat BETWEEN ? AND ? AND cell_lon BETWEEN ? AND ? "
            "AND name IS NOT NULL AND name <> ''",
            (c_lat - 1, c_lat + 1, c_lon - 1, c_lon + 1),
        ).fetchall()
    finally:
        conn.close()

    candidates: list[tuple[float, dict]] = []
    for name, kind, flat, flon, subtype, ele_m in rows:
        dist_m = osm_pbf.haversine_m(anchor[0], anchor[1], float(flat), float(flon))
        if dist_m <= 25000.0:
            candidates.append(
                (
                    dist_m,
                    {
                        "type": "Feature",
                        "properties": {
                            "category": "osm_landmark",
                            "name": str(name),
                            "kind": str(kind or ""),
                            "subtype": str(subtype or ""),
                            "ele_m": ele_m,
                        },
                        "geometry": {
                            "type": "Point",
                            "coordinates": [float(flon), float(flat)],
                        },
                    },
                )
            )
    if not candidates:
        return
    candidates.sort(key=lambda item: item[0])
    landmarks = [feat for _, feat in candidates[:12]]
    try:
        with open(track_geojson, encoding="utf-8") as fh:
            doc = json.load(fh)
        if not isinstance(doc, dict) or not isinstance(doc.get("features"), list):
            return
        doc["features"].extend(landmarks)
        with open(track_geojson, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
            fh.write("\n")
    except (OSError, ValueError):
        return


def mission_run(args) -> int:
    out = os.path.join(ROOT, "build", "vinograd")
    os.makedirs(out, exist_ok=True)
    scenario = os.path.join(out, "mission.json")
    anchor = tuple(float(v) for v in args.anchor.split(","))

    try:
        build_scenario(args, anchor, scenario)
    except subprocess.CalledProcessError as exc:
        print(json.dumps({"error": "scenario_failed", "stderr": (exc.stderr or "")[:400]}), file=sys.stderr)
        return 2

    telemetry = os.path.join(out, "telemetry.csv")
    actuator = os.path.join(out, "actuator.csv")
    track_geojson = os.path.join(out, "track.geojson")
    engine_cmd = [
        os.path.join(ROOT, "build", "bin", "sim-engine"),
        "run",
        "--scenario",
        scenario,
        "--output",
        telemetry,
        "--geojson",
        track_geojson,
        "--events",
        os.path.join(out, "events.json"),
        "--record",
        os.path.join(out, "telemetry.tsr"),
    ]
    if args.guidance:
        engine_cmd += ["--actuator", actuator]
        backend = getattr(args, "backend", "null")
        if backend != "null":
            # Hardware output needs an explicit opt-in, a recorded operator
            # acknowledgement at an interactive TTY, and the hardware build.
            # --realtime is a timing mode and is not a safety gate.
            if not getattr(args, "hardware", False):
                print(
                    "error: hardware output requires --hardware and "
                    '--ack "I have read docs/safety.md" (see docs/safety.md)',
                    file=sys.stderr,
                )
                return 2
            if getattr(args, "ack", None) != "I have read docs/safety.md":
                print('error: hardware output requires --ack "I have read docs/safety.md"', file=sys.stderr)
                return 2
            if not sys.stdin.isatty():
                print("error: hardware output requires an interactive TTY for the operator ack", file=sys.stderr)
                return 2
            engine_cmd += ["--backend", backend, "--hardware", "--ack", "I have read docs/safety.md"]
            hw_cfg = getattr(args, "hardware_config", None)
            if hw_cfg:
                engine_cmd += ["--hardware-config", hw_cfg]
            serial_dev = getattr(args, "serial_device", None)
            if serial_dev:
                engine_cmd += ["--serial-device", serial_dev]
            baud = getattr(args, "baud", None)
            if baud:
                engine_cmd += ["--baud", str(baud)]
    if args.arm:
        # Simulated physical arm switch (full interlock profile only).
        engine_cmd += ["--arm"]
    if getattr(args, "realtime", False):
        engine_cmd += ["--realtime"]
    proc = run(engine_cmd, capture_output=True)
    if proc.returncode != 0:
        print(proc.stderr.strip() or "engine failed", file=sys.stderr)
        return proc.returncode
    _append_track_landmarks(track_geojson, anchor)

    guard = run(
        [os.path.join(ROOT, "build", "bin", "rust-guard"), "validate", telemetry, "--strict"], capture_output=True
    )
    print("telemetry:", guard.stdout.strip() or guard.stderr.strip())
    if guard.returncode != 0:
        return 3
    if args.guidance:
        guard_a = run(
            [os.path.join(ROOT, "build", "bin", "rust-guard"), "validate-actuator", actuator, "--strict"],
            capture_output=True,
        )
        print("actuator :", guard_a.stdout.strip() or guard_a.stderr.strip())
        if guard_a.returncode != 0:
            return 3
        # Second, independent checker (TypeScript). Optional so the CLI
        # still works if node tooling was not built.
        ts_validator = os.path.join(ROOT, "build", "bin", "ts-validate-actuator.js")
        if os.path.exists(ts_validator):
            ts = run(["node", ts_validator, actuator, "--strict"], capture_output=True)
            print("actuator*:", ts.stdout.strip() or ts.stderr.strip())
            if ts.returncode != 0:
                return 3

    record_cmd = [
        sys.executable,
        os.path.join(ROOT, "tools", "record_sqlite.py"),
        telemetry,
        "--db",
        os.path.join(ROOT, "storage", "vinograd.sqlite"),
        "--scenario-name",
        args.name,
        "--seed",
        str(args.seed),
        "--integrity-check",
    ]
    if args.guidance:
        record_cmd += ["--actuator", actuator]
    run(record_cmd, capture_output=True)
    run(
        [
            sys.executable,
            os.path.join(ROOT, "ai", "anomaly.py"),
            telemetry,
            "--output",
            os.path.join(out, "analysis.json"),
        ],
        capture_output=True,
    )
    run(
        [
            sys.executable,
            os.path.join(ROOT, "tools", "report.py"),
            telemetry,
            "--analysis",
            os.path.join(out, "analysis.json"),
            "--out-prefix",
            os.path.join(out, "report"),
            "--title",
            f"vinograd mission: {args.name}",
        ],
        capture_output=True,
    )

    print(
        json.dumps(
            {
                "ok": True,
                "scenario": scenario,
                "telemetry": telemetry,
                "actuator": actuator if args.guidance else None,
                "events": os.path.join(out, "events.json"),
                "report": os.path.join(out, "report.md"),
            },
            indent=2,
        )
    )
    return 0


# -------------------------------------------------------------------- panel
def panel_run(config: str, script: str) -> int:
    bin_path = os.path.join(ROOT, "build", "bin", "panel-sim")
    if not os.path.exists(bin_path):
        print("build first: make", file=sys.stderr)
        return 2
    debounce_us, hold_us = 30000, 1500000
    try:
        with open(os.path.join(ROOT, config), encoding="utf-8") as fh:
            cfg = json.load(fh)
        debounce_us = int(cfg.get("debounce_us", debounce_us))
        hold_us = int(cfg.get("hold_us", hold_us))
    except (OSError, ValueError) as exc:
        print(json.dumps({"warning": "panel_config_unreadable", "reason": str(exc)}), file=sys.stderr)
    with open(script, encoding="utf-8") as fh:
        proc = run(
            [bin_path, "--debounce-us", str(debounce_us), "--hold-us", str(hold_us)],
            input=fh.read(),
            capture_output=True,
        )
    if proc.returncode != 0:
        print(proc.stderr, file=sys.stderr)
        return proc.returncode
    actions = {1: "ARM", 2: "DISARM", 3: "ABORT", 4: "MODE_NEXT", 5: "DEPLOY", 6: "SELFTEST"}
    events = []
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        ev = json.loads(line)
        ev["action_name"] = actions.get(ev["action"], "?")
        events.append(ev)
    print(json.dumps({"config": config, "script": script, "events": events, "count": len(events)}, indent=2))
    return 0


# ------------------------------------------------------------------ devices
def devices_serve(args) -> int:
    sys.path.insert(0, HERE)
    import devicesim

    return devicesim.serve(args)


# ------------------------------------------------------------- interactive
def interactive(args) -> int:
    say(BANNER)
    say("EXPERIMENT ONLY — simulated vehicle. Do not use on real hardware.\n")

    say("1. Map source")
    say("   [1] bundled world overview (offline, instant)")
    say("   [2] download a real OSM region extract")
    say("   [3] load a local .osm.pbf / .geojson file")
    say("   [4] use the existing index")
    # The console builds its own arguments; defaults live here so the
    # guided mission path never sees an attribute the parser would have
    # supplied. (First-run bug: args.seed was missing and the mission
    # crashed right after a successful map download.)
    args.seed = 42
    args.city = None
    args.interlocks = "full"
    args.hardware = False
    args.ack = ""
    args.arm = False
    args.backend = "null"
    args.hardware_config = None
    args.serial_device = None
    args.baud = None

    choice = ask("select", "1")
    if choice == "1":
        ok, msg = map_load("world", quiet=True)
    elif choice == "2":
        keys = sorted(osm_fetch.REGIONS)
        for i, k in enumerate(keys, 1):
            say(f"   [{i}] {k:<16} {osm_fetch.REGIONS[k][1]} ({osm_fetch.REGIONS[k][2]})")
        pick = ask("region key (or number)", "monaco")
        if pick.isdigit() and 1 <= int(pick) <= len(keys):
            pick = keys[int(pick) - 1]
        bbox = None
        if pick == "planet":
            say("   The whole planet is not offered. Use `vinograd.py menu` to browse")
            say("   continent > country > region and download just that extract.")
            return 2
        ok, msg = map_load(f"region:{pick}", quiet=True, bbox=bbox)
    elif choice == "3":
        ok, msg = map_load(f"pbf:{ask('path to .osm.pbf')}", quiet=True)
    else:
        ok, msg = True, "existing index"
    say(f"   map: {msg}")
    if not ok:
        return 2

    lat = float(ask("anchor latitude", "43.7384"))
    lon = float(ask("anchor longitude", "7.4246"))
    nearby = nearest_feature(lat, lon)
    if nearby:
        say("   nearby named places:")
        for i, f in enumerate(nearby[:5], 1):
            say(f"     [{i}] {f['name']} ({f['kind']}) {f['lat']:.4f},{f['lon']:.4f}")
        pick = ask("use one by number, or press Enter to keep coordinates", "")
        if pick.isdigit() and 1 <= int(pick) <= len(nearby):
            lat = nearby[int(pick) - 1]["lat"]
            lon = nearby[int(pick) - 1]["lon"]

    args.anchor = f"{lat},{lon}"
    args.duration = float(ask("simulated duration (s)", "60"))
    args.seed = args.seed or 42
    guidance = ask("run the guidance/actuator experiment? (y/N)", "n").lower() == "y"
    args.guidance = guidance
    if guidance:
        say("   This is a SIMULATED flight computer. Interlocks are always full.")
        args.interlocks = "full"
        args.arm = ask("hold the simulated ARM switch? (type ARM)", "") == "ARM"
        backend = ask("hardware output backend: null/serial/linux", "null")
        args.backend = backend if backend in ("null", "serial", "linux") else "null"
        if args.backend != "null":
            say(
                "   Hardware output is opt-in. Check docs/safety.md, config/hardware.json "
                "and tools/hardware_check.py first. EXPERIMENTAL."
            )
            args.hardware_config = ask("hardware config path", "config/hardware.json")
            if args.backend == "serial":
                args.serial_device = ask("serial device", "/dev/ttyUSB0")
            args.hardware = ask("type --hardware opt-in? (yes/NO)", "NO").strip().lower() == "yes"
            if args.hardware:
                args.ack = ask('type the exact acknowledgement: "I have read docs/safety.md"', "")
            else:
                args.backend = "null"
    args.name = ask("mission name", "vinograd-demo")
    say("")
    return mission_run(args)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="vinograd mission console (experiment only)")
    sub = ap.add_subparsers(dest="command")
    sub.add_parser("map-list", help="list map sources")
    sub.add_parser("interactive", help="interactive console (default)")
    mn = sub.add_parser("menu", help="small-display, four-button dropdown UI (see panel_menu.py)")
    mn.add_argument("--size", default=None, help="panel size COLSxROWS, e.g. 20x4")
    mn.add_argument("--gpio", default=None, help="up=N,down=N,select=N,back=N")
    mn.add_argument("--gpio-base", type=int, default=0)
    mn.add_argument("--offline", action="store_true")
    mn.add_argument("--plain", action="store_true")
    mn.add_argument("--keys", default=None)

    mp = sub.add_parser("map-load", help="load a map source into the local index")
    mp.add_argument("source", help="world | region:KEY | pbf:PATH | json:PATH")
    mp.add_argument("--bbox", default=None, help='clip a large file to "minlat,minlon,maxlat,maxlon"')
    mp.add_argument("--max-features", type=int, default=None)

    mr = sub.add_parser("run", help="run a mission non-interactively")
    mr.add_argument("--anchor", default="43.7384,7.4246")
    mr.add_argument("--city", default=None)
    mr.add_argument("--duration", type=float, default=60.0)
    mr.add_argument("--seed", type=int, default=42)
    mr.add_argument("--name", default="vinograd-demo")
    mr.add_argument("--guidance", action="store_true")
    mr.add_argument("--arm", action="store_true", help="simulated physical ARM switch")
    mr.add_argument(
        "--interlocks",
        choices=["full", "none"],
        default="full",
        help="full (only supported value); --interlocks none was removed in 4.0.0",
    )
    mr.add_argument(
        "--backend",
        choices=["null", "serial", "linux"],
        default="null",
        help="real hardware output backend (default null = simulation only)",
    )
    mr.add_argument(
        "--hardware", action="store_true", help="opt in to real hardware output (independent of --realtime)"
    )
    mr.add_argument("--ack", default="", help='operator acknowledgement: "I have read docs/safety.md"')
    mr.add_argument("--hardware-config", default=None, help="config/hardware.json path")
    mr.add_argument("--serial-device", default=None, help="e.g. /dev/ttyUSB0")
    mr.add_argument("--baud", type=int, default=None)
    mr.add_argument("--wind-speed", type=float, default=0.0, help="ambient wind speed (m/s)")
    mr.add_argument("--wind-dir", type=float, default=270.0, help="ambient wind direction (deg)")
    mr.add_argument("--realtime", action="store_true", help="pace simulation in real time")
    mr.add_argument("--allow-arming", action="store_true", help="legacy no-op kept for old scripts; see --interlocks")

    pp = sub.add_parser("panel", help="drive the C panel-button state machine")
    pp.add_argument("--config", default="config/panel.json")
    pp.add_argument("--script", required=True)

    dp = sub.add_parser("devices", help="serve simulated lidar/sonar/radar/esp32 frames")
    dp.add_argument("--port", type=int, default=47010)
    dp.add_argument("--frames", type=int, default=200)
    dp.add_argument("--keyfile", required=True)
    dp.add_argument("--rate-hz", type=float, default=200.0)

    args = ap.parse_args(argv)
    # Tombstone: --interlocks none still parses, then exits with the reason.
    if getattr(args, "interlocks", None) == "none":
        print(
            "error: --interlocks none was removed in 4.0.0 and cannot be re-enabled.\n"
            "       Interlocks are always full. See docs/safety.md.\n"
            "       (To run without hardware, use --backend null, which is the default.)",
            file=sys.stderr,
        )
        return 2
    if args.command in (None, "interactive"):
        return interactive(args)
    if args.command == "menu":
        import panel_menu

        fwd = [
            f"--{k}={v}"
            for k, v in (
                ("size", args.size),
                ("gpio", args.gpio),
                ("keys", args.keys),
                ("gpio-base", args.gpio_base or None),
            )
            if v is not None
        ]
        fwd += [f"--{f}" for f in ("offline", "plain") if getattr(args, f)]
        return panel_menu.main(fwd)
    if args.command == "map-list":
        return map_list()
    if args.command == "map-load":
        ok, msg = map_load(args.source, bbox=args.bbox, max_features=args.max_features)
        print(json.dumps({"ok": ok, "detail": msg}))
        return 0 if ok else 2
    if args.command == "run":
        return mission_run(args)
    if args.command == "panel":
        return panel_run(args.config, args.script)
    if args.command == "devices":
        return devices_serve(args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
