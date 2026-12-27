#!/usr/bin/env python3
"""Browsable catalogue of downloadable OSM extracts (Geofabrik index).

The device is meant to sit on RJ45 Ethernet behind a small display with
physical buttons, so the operator browses a tree (continent -> country ->
region) and downloads exactly ONE extract. The whole planet is never
offered: nothing here points at planet.openstreetmap.org.

Source of truth is Geofabrik's published index
(https://download.geofabrik.de/index-v1-nogeom.json, ~550 extracts). It is
cached in maps/catalog.json for a week; if the network is down the cached
copy, or finally a small built-in list (osm_fetch.REGIONS), is used, so the
menu always works offline.
"""
from __future__ import annotations

import json
import logging
import os
import time
import urllib.request

import osm_fetch

INDEX_URL = "https://download.geofabrik.de/index-v1-nogeom.json"
log = logging.getLogger(__name__)

CACHE_MAX_AGE_S = 7 * 24 * 3600
TOP = ""  # parent id of the continents


def _cache_path() -> str:
    return os.path.join(osm_fetch.maps_dir(), "catalog.json")


def _from_geofabrik_index(doc: dict) -> dict[str, dict]:
    nodes: dict[str, dict] = {}
    for feat in doc.get("features", []):
        p = feat.get("properties", {})
        pbf = (p.get("urls") or {}).get("pbf")
        if not p.get("id") or not pbf:
            continue
        nodes[p["id"]] = {"id": p["id"], "name": p.get("name", p["id"]),
                          "parent": p.get("parent") or TOP, "url": pbf}
    return nodes


def _builtin() -> dict[str, dict]:
    """Offline fallback: the small curated list, flat under one parent."""
    nodes = {}
    for key, (path, name, _size) in osm_fetch.REGIONS.items():
        nodes[key] = {"id": key, "name": name, "parent": TOP,
                      "url": f"{osm_fetch.BASE}/{path}"}
    return nodes


def load(refresh: bool = False, timeout: float = 20.0) -> tuple[dict[str, dict], str]:
    """Return (nodes, source) where source is network|cache|builtin."""
    cache = _cache_path()
    fresh = (os.path.exists(cache)
             and time.time() - os.path.getmtime(cache) < CACHE_MAX_AGE_S)
    if fresh and not refresh:
        try:
            with open(cache, encoding="utf-8") as fh:
                return json.load(fh), "cache"
        except (OSError, ValueError):
            pass
    try:
        with urllib.request.urlopen(INDEX_URL, timeout=timeout) as resp:
            nodes = _from_geofabrik_index(json.loads(resp.read().decode("utf-8")))
        if nodes:
            os.makedirs(os.path.dirname(cache), exist_ok=True)
            with open(cache + ".tmp", "w", encoding="utf-8") as fh:
                json.dump(nodes, fh)
            os.replace(cache + ".tmp", cache)  # a power cut never leaves half a file
            return nodes, "network"
    except Exception:
        # Debug level: the panel owns the terminal, so print nothing by default.
        log.debug("catalogue refresh failed; using cache or built-in list", exc_info=True)
    if os.path.exists(cache):  # stale cache beats the tiny built-in list
        try:
            with open(cache, encoding="utf-8") as fh:
                return json.load(fh), "cache"
        except (OSError, ValueError):
            pass
    return _builtin(), "builtin"


def children(nodes: dict[str, dict], parent: str) -> list[dict]:
    """Direct children of `parent`, sorted by name. Each gets has_children."""
    parents = {n["parent"] for n in nodes.values()}
    out = [dict(n, has_children=n["id"] in parents)
           for n in nodes.values() if n["parent"] == parent]
    out.sort(key=lambda n: n["name"].lower())
    return out


def path_of(nodes: dict[str, dict], node_id: str) -> list[str]:
    """Names from the continent down to `node_id` (for breadcrumbs)."""
    trail, seen = [], set()
    while node_id and node_id in nodes and node_id not in seen:
        seen.add(node_id)
        trail.append(nodes[node_id]["name"])
        node_id = nodes[node_id]["parent"]
    return list(reversed(trail))


def remote_size(url: str, timeout: float = 15.0) -> int | None:
    """Content-Length of the extract via HEAD, or None if unknown."""
    try:
        req = urllib.request.Request(url, method="HEAD")  # noqa: S310 (catalogue URL)
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (catalogue URL)
            length = resp.headers.get("Content-Length")
            return int(length) if length else None
    except Exception:
        return None


def human(n: int | None) -> str:
    if n is None:
        return "size ?"
    v = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if v < 1024 or unit == "GB":
            return f"{v:.0f} {unit}" if unit in ("B", "KB") else f"{v:.1f} {unit}"
        v /= 1024
    return f"{v:.1f} GB"


if __name__ == "__main__":
    import sys
    nodes, src = load(refresh="--refresh" in sys.argv)
    print(json.dumps({"source": src, "extracts": len(nodes),
                      "top": [n["name"] for n in children(nodes, TOP)]}))
