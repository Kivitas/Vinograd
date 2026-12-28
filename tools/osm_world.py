#!/usr/bin/env python3
"""Full-world OpenStreetMap context for the simulation.

No OSM dataset is vendored into this repository; pick one regional extract
in the panel menu (tools/panel_menu.py) or `tools/osm_fetch.py`. The world
is handled as an index problem:

  * XYZ tile maths covers the whole Web-Mercator world at any zoom,
    so any real lat/lon maps to exactly one tile (and back);
  * a region catalogue gives named bounding boxes and city anchor
    points for scenario generation on every continent;
  * tools/osm_ingest.py streams real OSM extracts (GeoJSON/OSM-XML,
    or PBF via osmium / the stdlib reader with --bbox) into a SQLite
    grid index, cell by cell, so a planet file is processed
    incrementally rather than loaded whole.

Bundled `scenarios/osm/world_overview.geojson` is a *simplified*
continental outline for offline demos; detail comes from extracts.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys

MAX_LAT = 85.05112878  # Web-Mercator latitude limit for XYZ tiles

# name -> (min_lat, min_lon, max_lat, max_lon,
#          city_name, city_lat, city_lon)
REGIONS = [
    ("North America", 15.0, -168.0, 72.0, -52.0, "San Francisco", 37.7749, -122.4194),
    ("South America", -56.0, -82.0, 13.0, -34.0, "Buenos Aires", -34.6037, -58.3816),
    ("Europe", 36.0, -11.0, 71.0, 45.0, "London", 51.5074, -0.1278),
    ("Africa", -35.0, -18.0, 37.0, 52.0, "Nairobi", -1.2921, 36.8219),
    ("Asia", 5.0, 45.0, 78.0, 180.0, "Tokyo", 35.6762, 139.6503),
    ("Oceania", -48.0, 112.0, -10.0, 154.0, "Sydney", -33.8688, 151.2093),
    ("Arctic", 72.0, -180.0, 85.05112878, 180.0, "Tromsoe", 69.6492, 18.9553),
]

# Tuple layout: 0 name, 1 min_lat, 2 min_lon, 3 max_lat, 4 max_lon,
# 5 city_name, 6 city_lat, 7 city_lon.
CITIES = {r[5]: (r[6], r[7]) for r in REGIONS}
CITIES.update(
    {
        "New York": (40.7128, -74.0060),
        "Los Angeles": (34.0522, -118.2437),
        "Sao Paulo": (-23.5505, -46.6333),
        "Paris": (48.8566, 2.3522),
        "Berlin": (52.5200, 13.4050),
        "Cairo": (30.0444, 31.2357),
        "Lagos": (6.5244, 3.3792),
        "Mumbai": (19.0760, 72.8777),
        "Singapore": (1.3521, 103.8198),
        "Perth": (-31.9505, 115.8605),
        "Auckland": (-36.8485, 174.7633),
    }
)


def latlon_to_tile(lat: float, lon: float, zoom: int) -> tuple[int, int]:
    """XYZ tile indices for a lat/lon; antimeridian-safe by clamping."""
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        raise ValueError("lat/lon out of range")
    if zoom < 0 or zoom > 22:
        raise ValueError("zoom must be 0..22")
    lat = max(-MAX_LAT, min(MAX_LAT, lat))
    n = 2.0**zoom
    x = int((lon + 180.0) / 360.0 * n)
    y = int((1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n)
    return (max(0, min(int(n) - 1, x)), max(0, min(int(n) - 1, y)))


def tile_bounds(x: int, y: int, zoom: int) -> tuple[float, float, float, float]:
    """(min_lat, min_lon, max_lat, max_lon) covered by one XYZ tile."""
    n = 2.0**zoom
    lon_min = x / n * 360.0 - 180.0
    lon_max = (x + 1) / n * 360.0 - 180.0
    lat_max = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / n))))
    lat_min = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * (y + 1) / n))))
    return (lat_min, lon_min, lat_max, lon_max)


def region_for_point(lat: float, lon: float) -> str | None:
    for name, min_lat, min_lon, max_lat, max_lon, *_rest in REGIONS:
        if min_lat <= lat <= max_lat and min_lon <= lon <= max_lon:
            return name
    return None


def overview_path() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.normpath(os.path.join(here, "..", "scenarios", "osm", "world_overview.geojson"))


def load_overview() -> dict:
    with open(overview_path(), encoding="utf-8") as fh:
        return json.load(fh)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--point", help='lat,lon e.g. "37.7749,-122.4194"')
    ap.add_argument("--zoom", type=int, default=10)
    ap.add_argument("--overview", action="store_true", help="summarise bundled world overview")
    args = ap.parse_args(argv[1:])

    if args.overview:
        data = load_overview()
        names = [f["properties"].get("name", "?") for f in data["features"]]
        print(
            json.dumps(
                {"features": len(names), "names": names, "note": "simplified overview; ingest real extracts for detail"}
            )
        )
        return 0
    if args.point:
        lat_s, lon_s = args.point.split(",")
        lat, lon = float(lat_s), float(lon_s)
        x, y = latlon_to_tile(lat, lon, args.zoom)
        print(
            json.dumps(
                {
                    "lat": lat,
                    "lon": lon,
                    "region": region_for_point(lat, lon),
                    "tile": {
                        "x": x,
                        "y": y,
                        "zoom": args.zoom,
                        "bounds": [round(v, 6) for v in tile_bounds(x, y, args.zoom)],
                    },
                    "world_tiles_at_zoom": int(2.0**args.zoom) ** 2,
                }
            )
        )
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
