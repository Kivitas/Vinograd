#!/usr/bin/env python3
"""Generate a deterministic simulation scenario (flat JSON).

The C++ engine reads exactly these keys (see sim_engine.cpp
load_scenario); keep the two in sync when adding fields. Fault windows
are sequence-number based so a 100k-record benchmark and a 60-second
demo can inject the same fault at the same record index.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools"))
from osm_pbf import haversine_m
from osm_world import CITIES, region_for_point
from generated_fields import SCHEMA_VERSION


def _query_map_context(
    map_db: str | None,
    lat: float,
    lon: float,
    explicit_ele: float | None,
) -> tuple[float, float, float, float]:
    """Query 3x3 cell neighborhood for elevation and obstacle context.

    Hermetic: SQLite is opened only when `map_db` is explicitly provided
    and exists on disk. Supports 6-column legacy osm_features schemas.
    """
    if not map_db or not os.path.exists(map_db):
        ground_ele = float(explicit_ele) if explicit_ele is not None else 0.0
        return ground_ele, ground_ele, 0.0, 0.0

    conn = sqlite3.connect(map_db)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(osm_features)")}
        if not {"kind", "centroid_lat", "centroid_lon", "cell_lat", "cell_lon"}.issubset(cols):
            ground_ele = float(explicit_ele) if explicit_ele is not None else 0.0
            return ground_ele, ground_ele, 0.0, 0.0

        has_subtype = "subtype" in cols
        has_ele = "ele_m" in cols
        sel_cols = [
            "kind",
            "centroid_lat",
            "centroid_lon",
            "subtype" if has_subtype else "''",
            "ele_m" if has_ele else "NULL",
        ]
        c_lat = int(lat // 1)
        c_lon = int(lon // 1)
        rows = conn.execute(
            f"SELECT {', '.join(sel_cols)} FROM osm_features "  # noqa: S608 (fixed column list)
            "WHERE cell_lat BETWEEN ? AND ? AND cell_lon BETWEEN ? AND ?",
            (c_lat - 1, c_lat + 1, c_lon - 1, c_lon + 1),
        ).fetchall()
    finally:
        conn.close()

    best_ele_dist = None
    best_ele_val = None
    ele_within_10km: list[float] = []
    best_obs_dist = None

    for kind, flat, flon, subtype, ele_m in rows:
        dist_m = haversine_m(lat, lon, float(flat), float(flon))
        kind_s = str(kind or "")
        sub_s = str(subtype or "")

        if explicit_ele is None and has_ele and ele_m is not None:
            is_peak = (sub_s == "peak") or (kind_s == "peak")
            max_r = 750.0 if is_peak else 3000.0
            if dist_m <= max_r and (best_ele_dist is None or dist_m < best_ele_dist):
                best_ele_dist = dist_m
                best_ele_val = float(ele_m)

        if dist_m <= 10000.0:
            if has_ele and ele_m is not None:
                ele_within_10km.append(float(ele_m))
            if kind_s in ("man_made", "building", "aeroway") and (
                    best_obs_dist is None or dist_m < best_obs_dist):
                best_obs_dist = dist_m

    ground_ele = (
        float(explicit_ele)
        if explicit_ele is not None
        else (best_ele_val if best_ele_val is not None else 0.0)
    )
    max_terrain = max([ground_ele, *ele_within_10km])
    nearest_obs_dist = round(best_obs_dist, 2) if best_obs_dist is not None else 0.0
    return ground_ele, max_terrain, nearest_obs_dist, 0.0


def _interlock_flags(profile: str) -> dict:
    """Interlock policy flags for the engine. `full` is the only supported
    profile. `none` was removed in 4.0.0; interlocks cannot be disabled."""
    if profile == "none":
        raise SystemExit("--interlocks none was removed in 4.0.0 and cannot be re-enabled; "
                         "interlocks are always full (see docs/safety.md)")
    if profile != "full":
        raise SystemExit(f"unknown interlock profile {profile!r}; expected full")
    on = True
    return {
        "interlock_arm_switch": on,
        "interlock_health": on,
        "interlock_abort_on_unsafe": on,
        "interlock_geofence": on,
        "interlock_over_g": on,
    }


def build(args) -> dict:
    if args.city:
        if args.city not in CITIES:
            raise SystemExit(f"unknown city {args.city!r}; known: {sorted(CITIES)}")
        lat, lon = CITIES[args.city]
    else:
        lat, lon = args.lat, args.lon
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        raise SystemExit("lat/lon out of range")
    if args.step_us <= 0 or args.duration_s <= 0:
        raise SystemExit("step_us and duration_s must be positive")

    explicit_ele = getattr(args, "ground_elevation_m", None)
    map_db = getattr(args, "map_db", None)
    ground_ele_m, max_terrain_ele_m, nearest_obs_dist_m, nearest_obs_height_m = (
        _query_map_context(map_db, lat, lon, explicit_ele)
    )
    raw_wind_speed = getattr(args, "wind_speed_mps", 0.0)
    wind_speed_mps = 0.0 if raw_wind_speed is None else float(raw_wind_speed)
    raw_wind_dir = getattr(args, "wind_dir_deg", 270.0)
    wind_dir_deg = 270.0 if raw_wind_dir is None else float(raw_wind_dir)

    return {
        "schema_version": SCHEMA_VERSION,
        "name": args.name or f"scenario_{args.seed}",
        "seed": args.seed,
        "region": region_for_point(lat, lon) or "unclassified",
        "start_lat_deg": lat,
        "start_lon_deg": lon,
        "start_altitude_m": args.altitude_m,
        "ground_elevation_m": ground_ele_m,
        "wind_speed_mps": wind_speed_mps,
        "wind_dir_deg": wind_dir_deg,
        "max_terrain_ele_m": max_terrain_ele_m,
        "nearest_obstacle_dist_m": nearest_obs_dist_m,
        "nearest_obstacle_height_m": nearest_obs_height_m,
        "heading_deg": args.heading,
        "speed_mps": args.speed,
        "vertical_speed_mps": args.vertical_speed,
        "turn_rate_deg_s": args.turn_rate,
        "ambient_temp_c": args.temp_c,
        "humidity_pct": args.humidity,
        "satellites": args.satellites,
        "gnss_hdop": args.hdop,
        "duration_s": args.duration_s,
        "step_us": args.step_us,
        "accelerate": args.accelerate,
        "load_pct": args.load_pct,
        "recharge_watts": args.recharge_watts,
        # getattr defaults keep programmatic callers (tests, other tools)
        # working when they build a namespace without the guidance knobs.
        "guidance_enabled": bool(getattr(args, "guidance", False)),
        # Every protective rule is a policy flag, and all of them are on.
        # Legacy `allow_arming` is always emitted as true and ignored by the
        # engine. Switching the rules off is no longer possible.
        "allow_arming": True,
        **_interlock_flags(getattr(args, "interlocks", "full")),
        "dry_mass_kg": getattr(args, "dry_mass_kg", 18.0),
        "prop_mass_kg": getattr(args, "prop_mass_kg", 6.0),
        "thrust_n": getattr(args, "thrust_n", 900.0),
        "burn_time_s": getattr(args, "burn_time_s", 6.0),
        "drag_area": getattr(args, "drag_area", 0.009),
        "target_apogee_m": getattr(args, "target_apogee_m", 3000.0),
        "geofence_radius_m": getattr(args, "geofence_radius_m", 2000.0),
        "max_g": getattr(args, "max_g", 12.0),
        "max_pitch_deg": getattr(args, "max_pitch_deg", 20.0),
        "timestamp_base_us": 1767225600000000,  # 2026-01-01T00:00:00Z
        "fault_mask": args.fault_mask,
        "fault_start_seq": args.fault_start if args.fault_mask else -1,
        "fault_end_seq": args.fault_end if args.fault_mask else -1,
        "notes": "SIMULATED ground-based demonstrator. Coordinates are a scenario anchor only; no real navigation.",
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--output", required=True)
    ap.add_argument("--name")
    ap.add_argument("--city", help="named real-world anchor, e.g. 'San Francisco'")
    ap.add_argument("--lat", type=float, default=37.7749)
    ap.add_argument("--lon", type=float, default=-122.4194)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--altitude-m", type=float, default=120.0)
    ap.add_argument("--map-db", default=None,
                    help="optional SQLite OSM index for elevation/obstacle context")
    ap.add_argument("--ground-elevation-m", type=float, default=None,
                    help="override anchor ground elevation (m MSL)")
    ap.add_argument("--wind-speed-mps", type=float, default=0.0,
                    help="ambient wind speed (m/s)")
    ap.add_argument("--wind-dir-deg", type=float, default=270.0,
                    help="ambient wind direction (deg)")
    ap.add_argument("--heading", type=float, default=90.0)
    ap.add_argument("--speed", type=float, default=15.0)
    ap.add_argument("--vertical-speed", type=float, default=0.0)
    ap.add_argument("--turn-rate", type=float, default=2.0)
    ap.add_argument("--temp-c", type=float, default=20.0)
    ap.add_argument("--humidity", type=float, default=45.0)
    ap.add_argument("--satellites", type=int, default=11)
    ap.add_argument("--hdop", type=float, default=0.8)
    ap.add_argument("--duration-s", type=float, default=60.0)
    ap.add_argument("--step-us", type=int, default=100000)
    ap.add_argument("--accelerate", type=int, default=1,
                    help="simulated seconds advanced per step (time acceleration)")
    ap.add_argument("--load-pct", type=float, default=45.0,
                    help="simulated compute load driving thermal/power model")
    ap.add_argument("--recharge-watts", type=float, default=10.0,
                    help="simulated power source offsetting consumption")
    ap.add_argument("--guidance", action="store_true",
                    help="enable the simulated flight computer (experiment)")
    ap.add_argument("--allow-arming", action="store_true",
                    help="legacy flag, kept for scripts; arming is governed by --interlocks")
    ap.add_argument("--interlocks", choices=["full", "none"], default="full",
                    help="full (only supported value): switch+health+geofence+over-g. "
                         "none was removed in 4.0.0 and exits with a tombstone message")
    ap.add_argument("--dry-mass-kg", type=float, default=18.0)
    ap.add_argument("--prop-mass-kg", type=float, default=6.0)
    ap.add_argument("--thrust-n", type=float, default=900.0)
    ap.add_argument("--burn-time-s", type=float, default=6.0)
    ap.add_argument("--drag-area", type=float, default=0.009)
    ap.add_argument("--target-apogee-m", type=float, default=3000.0)
    ap.add_argument("--geofence-radius-m", type=float, default=2000.0)
    ap.add_argument("--max-g", type=float, default=12.0)
    ap.add_argument("--max-pitch-deg", type=float, default=20.0)
    ap.add_argument("--fault-mask", type=int, default=0, help="HAL_FAULT_* bitmask, hal.h")
    ap.add_argument("--fault-start", type=int, default=-1)
    ap.add_argument("--fault-end", type=int, default=-1)
    args = ap.parse_args(argv)

    scenario = build(args)
    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as fh:
        json.dump(scenario, fh, indent=2)
        fh.write("\n")
    print(json.dumps({"wrote": args.output, "region": scenario["region"],
                      "records": int(scenario["duration_s"] * 1e6) // args.step_us}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
