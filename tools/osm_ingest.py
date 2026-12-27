#!/usr/bin/env python3
"""Ingest OpenStreetMap data into a local SQLite grid index.

Supported inputs (local files only; nothing is downloaded):
  * .geojson  - FeatureCollection (as produced by osmium export or
                downloaded region extracts). Loaded per-file; intended
                for regional extracts, not the planet file.
  * .osm      - OSM XML, streamed with iterparse so large files are
                processed node-by-node without loading them whole.
  * .osm.pbf  - osmium when installed; otherwise the stdlib reader in
                tools/osm_pbf.py (announces itself on stderr). Both
                honour --bbox and --max-features.

Features are indexed by 1-degree grid cells (cell_lat, cell_lon) for
fast regional lookup, plus a centroid coordinate per feature.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import xml.etree.ElementTree as ET

import osm_pbf  # local module, stdlib only

SCHEMA = """
CREATE TABLE IF NOT EXISTS osm_features (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT '',
    subtype TEXT NOT NULL DEFAULT '',
    ele_m REAL,
    radius_m REAL NOT NULL DEFAULT 0.0,
    centroid_lat REAL NOT NULL,
    centroid_lon REAL NOT NULL,
    cell_lat INTEGER NOT NULL,
    cell_lon INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_osm_cell ON osm_features(cell_lat, cell_lon);
"""


def connect(db_path: str) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    # Migrate older 6-column databases without dropping existing rows.
    cols = {r[1] for r in conn.execute("PRAGMA table_info(osm_features)")}
    if "subtype" not in cols:
        conn.execute("ALTER TABLE osm_features ADD COLUMN subtype TEXT NOT NULL DEFAULT ''")
    if "ele_m" not in cols:
        conn.execute("ALTER TABLE osm_features ADD COLUMN ele_m REAL")
    if "radius_m" not in cols:
        conn.execute("ALTER TABLE osm_features ADD COLUMN radius_m REAL NOT NULL DEFAULT 0.0")
    conn.commit()
    return conn


def insert(conn, source, name, kind, lat, lon, counter,
           subtype: str = "", ele_m: float | None = None, radius_m: float = 0.0):
    conn.execute(
        "INSERT INTO osm_features(source,name,kind,subtype,ele_m,radius_m,"
        "centroid_lat,centroid_lon,cell_lat,cell_lon)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        (source, name, kind, subtype, ele_m, radius_m, lat, lon,
         int(lat // 1), int(lon // 1)),
    )
    return counter + 1


def coords_centroid_and_radius(geom) -> tuple[float, float, float] | None:
    """Average centroid and bounding radius (m) of a GeoJSON geometry."""
    pts: list[tuple[float, float]] = []

    def walk(c):
        if isinstance(c, (list, tuple)) and c and isinstance(c[0], (int, float)):
            pts.append((float(c[1]), float(c[0])))  # GeoJSON is [lon,lat]
        elif isinstance(c, (list, tuple)):
            for x in c:
                walk(x)

    if geom:
        walk(geom.get("coordinates"))
    if not pts:
        return None
    clat = sum(p[0] for p in pts) / len(pts)
    clon = sum(p[1] for p in pts) / len(pts)
    rad = max((osm_pbf.haversine_m(clat, clon, p[0], p[1]) for p in pts), default=0.0)
    return (clat, clon, round(rad, 2))


def coords_centroid(geom) -> tuple[float, float] | None:
    """Average-flatten centroid of a GeoJSON geometry."""
    res = coords_centroid_and_radius(geom)
    return (res[0], res[1]) if res else None


def ingest_geojson(conn, path, counter, bbox=None, max_features=None) -> int:
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    inserted = 0
    for feat in data.get("features", []):
        cr = coords_centroid_and_radius(feat.get("geometry"))
        if not cr:
            continue
        clat, clon, rad = cr
        if bbox is not None:
            min_lat, min_lon, max_lat, max_lon = bbox
            if not (min_lat <= clat <= max_lat and min_lon <= clon <= max_lon):
                continue
        props = feat.get("properties", {}) or {}
        str_props = {str(k): str(v) for k, v in props.items() if v is not None}
        cls = osm_pbf.classify_tags(str_props)
        if props.get("kind"):
            kind = str(props["kind"])
            subtype = str(props.get("subtype", cls[1] if cls else ""))
        elif cls is not None:
            kind, subtype = cls
        else:
            kind = str(feat.get("geometry", {}).get("type", ""))
            subtype = ""
        ele_m = osm_pbf.parse_ele_m(str_props.get("ele"))
        counter = insert(conn, path, str(props.get("name", "")),
                         kind, clat, clon, counter,
                         subtype=subtype, ele_m=ele_m, radius_m=rad)
        inserted += 1
        if max_features is not None and inserted >= max_features:
            break
    conn.commit()
    return counter


def ingest_osm_xml(conn, path, counter, bbox=None, max_features=None) -> int:
    # iterparse keeps memory flat: each <node> is cleared after use.
    context = ET.iterparse(path, events=("end",))  # noqa: S314 (operator file; no defusedxml)
    inserted = 0
    for _event, elem in context:
        if elem.tag != "node":
            elem.clear()
            continue
        tags = {t.get("k"): t.get("v") for t in elem.findall("tag")
                if t.get("k") is not None and t.get("v") is not None}
        cls = osm_pbf.classify_tags(tags)
        if cls is not None:
            lat, lon = float(elem.get("lat")), float(elem.get("lon"))
            if bbox is not None:
                min_lat, min_lon, max_lat, max_lon = bbox
                if not (min_lat <= lat <= max_lat and min_lon <= lon <= max_lon):
                    elem.clear()
                    continue
            ele_m = osm_pbf.parse_ele_m(tags.get("ele"))
            counter = insert(conn, path, tags.get("name", ""), cls[0], lat, lon,
                             counter, subtype=cls[1], ele_m=ele_m, radius_m=0.0)
            inserted += 1
            if max_features is not None and inserted >= max_features:
                elem.clear()
                break
        elem.clear()
        if counter % 5000 == 0 and counter:
            conn.commit()
    conn.commit()
    return counter


def ingest_pbf(conn, path, counter, bbox=None, max_features=None) -> int:
    """Index a PBF extract, optionally clipped to a bounding box.

    Preferred: osmium (fast, handles large extracts, bbox via --bbox).
    Fallback: the two-pass stdlib reader in tools/osm_pbf.py, decoding
    nodes, aeroways, peaks/ridges, towers, and named/ele ways.
    bbox is (min_lat, min_lon, max_lat, max_lon)."""
    osmium = shutil.which("osmium")
    if osmium:
        tmp = path + ".geojson"
        cmd = [osmium, "export", path, "-o", tmp]
        if bbox is not None:
            cmd += ["--bbox", f"{bbox[1]},{bbox[0]},{bbox[3]},{bbox[2]}"]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True)  # noqa: S603 (argv list, no shell)
            if proc.returncode != 0:
                raise RuntimeError(f"osmium export failed ({proc.returncode}): "
                                   f"{proc.stderr.strip()[:200]}")
            return ingest_geojson(conn, tmp, counter, bbox, max_features)
        except Exception as exc:
            # A broken/old osmium must not wedge indexing: fall back to
            # the stdlib reader, loudly, with the same bbox/cap semantics.
            print(json.dumps({"warning": "osmium_failed_falling_back",
                              "reason": str(exc)[:300]}), file=sys.stderr)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    print(json.dumps({"info": "using_stdlib_pbf_reader",
                      "note": "install osmium for planet-scale extracts"}),
          file=sys.stderr)
    for inserted, (lat, lon, name, kind, subtype, ele_m, radius_m) in enumerate(
            osm_pbf.iter_features(path, bbox=bbox, include_ways=True), 1):
        counter = insert(conn, path, name, kind, lat, lon, counter,
                         subtype=subtype, ele_m=ele_m, radius_m=radius_m)
        if inserted % 5000 == 0:
            conn.commit()
        if max_features is not None and inserted >= max_features:
            break
    conn.commit()
    return counter


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("input", help=".geojson, .osm, or .osm.pbf extract")
    ap.add_argument("--db", default=os.path.join("storage", "osm_world_index.sqlite"))
    ap.add_argument("--query-cell", help='cell "lat,lon" integer degrees, e.g. "37,-123"')
    ap.add_argument("--bbox", help='clip to "minlat,minlon,maxlat,maxlon" (planet indexing)')
    ap.add_argument("--max-features", type=int, default=None,
                    help="stop after this many named features")
    args = ap.parse_args(argv)

    if args.query_cell:
        lat_s, lon_s = args.query_cell.split(",")
        conn = connect(args.db)
        rows = conn.execute(
            "SELECT name,kind,centroid_lat,centroid_lon,subtype,ele_m,radius_m FROM osm_features"
            " WHERE cell_lat=? AND cell_lon=? ORDER BY name LIMIT 50",
            (int(lat_s), int(lon_s))).fetchall()
        print(json.dumps({"cell": [int(lat_s), int(lon_s)], "features": rows}, default=str))
        return 0

    bbox = None
    if args.bbox:
        bbox = tuple(float(v) for v in args.bbox.split(","))
        if len(bbox) != 4:
            print(json.dumps({"error": "bbox_needs_4_numbers"}), file=sys.stderr)
            return 2
    conn = connect(args.db)
    counter = conn.execute("SELECT COUNT(*) FROM osm_features").fetchone()[0]
    before = counter
    if args.input.endswith(".geojson"):
        counter = ingest_geojson(conn, args.input, counter, bbox, args.max_features)
    elif args.input.endswith(".osm"):
        counter = ingest_osm_xml(conn, args.input, counter, bbox, args.max_features)
    elif args.input.endswith(".pbf"):
        counter = ingest_pbf(conn, args.input, counter, bbox, args.max_features)
    else:
        print(json.dumps({"error": "unsupported_extension", "input": args.input}), file=sys.stderr)
        return 2
    print(json.dumps({"input": args.input, "inserted": counter - before, "total": counter,
                      "bbox": list(bbox) if bbox else None}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
