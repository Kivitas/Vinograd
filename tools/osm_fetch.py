#!/usr/bin/env python3
"""Download real OpenStreetMap region extracts for local, offline use.

Source: Geofabrik's public extracts (https://download.geofabrik.de),
which publish `.osm.pbf` files with no API key. The browsable list of
~550 extracts lives in tools/osm_catalog.py; this module downloads exactly
ONE chosen extract into `maps/`, staged as `.part` and only renamed after
magic-byte (and MD5 sidecar, when the server publishes one) verification,
so an interrupted download cannot masquerade as a good map. An interrupted
`.part` resumes with HTTP Range.

The whole planet file is deliberately not offered: the device downloads
only the map the operator picked. Nothing here buffers a whole file in
memory.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request

BASE = "https://download.geofabrik.de"

# key -> (path on Geofabrik, human name, approx size)
REGIONS = {
    "monaco": ("europe/monaco-latest.osm.pbf", "Monaco", "~1 MB"),
    "andorra": ("europe/andorra-latest.osm.pbf", "Andorra", "~2 MB"),
    "liechtenstein": ("europe/liechtenstein-latest.osm.pbf", "Liechtenstein", "~2 MB"),
    "malta": ("europe/malta-latest.osm.pbf", "Malta", "~5 MB"),
    "iceland": ("europe/iceland-latest.osm.pbf", "Iceland", "~30 MB"),
    "cyprus": ("europe/cyprus-latest.osm.pbf", "Cyprus", "~15 MB"),
    "luxembourg": ("europe/luxembourg-latest.osm.pbf", "Luxembourg", "~35 MB"),
    "switzerland": ("europe/switzerland-latest.osm.pbf", "Switzerland", "~450 MB"),
    "netherlands": ("europe/netherlands-latest.osm.pbf", "Netherlands", "~1 GB"),
    "us-hawaii": ("north-america/us/hawaii-latest.osm.pbf", "Hawaii, USA", "~20 MB"),
    "us-alaska": ("north-america/us/alaska-latest.osm.pbf", "Alaska, USA", "~120 MB"),
    "us-california": ("north-america/us/california-latest.osm.pbf", "California, USA", "~1 GB"),
    "canada": ("north-america/canada-latest.osm.pbf", "Canada", "~2 GB"),
    "australia": ("australia-oceania/australia-latest.osm.pbf", "Australia", "~900 MB"),
    "new-zealand": ("australia-oceania/new-zealand-latest.osm.pbf", "New Zealand", "~180 MB"),
    "japan": ("asia/japan-latest.osm.pbf", "Japan", "~2 GB"),
    "south-africa": ("africa/south-africa-latest.osm.pbf", "South Africa", "~350 MB"),
    "brazil": ("south-america/brazil-latest.osm.pbf", "Brazil", "~1.5 GB"),
    "europe": ("europe-latest.osm.pbf", "Europe (continent)", "~28 GB"),
    "africa": ("africa-latest.osm.pbf", "Africa (continent)", "~7 GB"),
    "asia": ("asia-latest.osm.pbf", "Asia (continent)", "~12 GB"),
    "north-america": ("north-america-latest.osm.pbf", "North America (continent)", "~14 GB"),
    "south-america": ("south-america-latest.osm.pbf", "South America (continent)", "~4 GB"),
    "central-america": ("central-america-latest.osm.pbf", "Central America", "~1 GB"),
    "australia-oceania": ("australia-oceania-latest.osm.pbf", "Australia & Oceania (continent)", "~1 GB"),
}

PBF_MAGIC_HINTS = (b"OSMHeader", b"OSMData")


def maps_dir() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.normpath(os.path.join(here, ".."))
    return os.environ.get("VINOGRAD_MAPS", os.path.join(root, "maps"))


_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_./-]*$")  # catalogue ids may contain "/"


def _resolve(key: str) -> str:
    """URL for a built-in key or any extract id from the Geofabrik catalogue.
    Only single extracts are ever resolved; the whole-planet file is not."""
    if key == "planet" or not _KEY_RE.match(key) or ".." in key:
        raise SystemExit(f"unknown region {key!r}: pick one extract (continent/country/region), not the planet")
    if key in REGIONS:
        return f"{BASE}/{REGIONS[key][0]}"
    import osm_catalog  # local import: catalog imports this module

    nodes, _src = osm_catalog.load()
    if key not in nodes:
        raise SystemExit(f"unknown region {key!r}; run --list or use the menu")
    return nodes[key]["url"]


def target_path(key: str) -> str:
    _resolve(key)
    return os.path.join(maps_dir(), f"{key.replace('/', '__')}.osm.pbf")


def region_url(key: str) -> str:
    return _resolve(key)


def list_regions() -> int:
    print(
        json.dumps(
            {
                "regions": [
                    {"key": k, "name": v[1], "url": region_url(k), "size": v[2]} for k, v in sorted(REGIONS.items())
                ],
                "cache_dir": maps_dir(),
            },
            indent=2,
        )
    )
    return 0


def _fetch_expected_md5(url: str) -> str | None:
    """Best-effort MD5 from the server's .md5 sidecar (line-based, like
    md5sum output). Returns None when unavailable: verification is
    skipped and reported, never silently claimed."""
    try:
        with urllib.request.urlopen(url + ".md5", timeout=30) as resp:  # noqa: S310 (URL from region_url)
            text = resp.read().decode("utf-8", "replace").strip()
    except Exception:
        return None
    token = text.split()[0].strip() if text else ""
    return token.lower() if len(token) == 32 else None


def download(key: str, force: bool = False, quiet: bool = False, progress=None) -> int:
    """Download (or reuse/resume) a region extract. quiet suppresses
    progress JSON on stdout so an interactive console can keep its own
    layout; errors still go to stderr.

    Resumable: an existing `.part` file is continued with HTTP Range
    when the server honours it (Geofabrik does),
    restarted otherwise. The finished file is MD5-verified when a
    sidecar exists, then magic-checked, then atomically renamed.

    `progress(done_bytes, total_bytes_or_None)` is called per chunk so a
    small display can draw a bar."""
    path = target_path(key)
    if os.path.exists(path) and not force:
        if not quiet:
            print(json.dumps({"region": key, "path": path, "cached": True, "bytes": os.path.getsize(path)}))
        return 0
    os.makedirs(os.path.dirname(path), exist_ok=True)
    url = region_url(key)
    tmp = path + ".part"
    if not quiet:
        print(json.dumps({"downloading": url, "to": path}), file=sys.stderr)
    expected_md5 = _fetch_expected_md5(url)
    # Two attempts: if a RESUMED file fails its MD5 (the upstream extract was
    # republished since the partial was started) the second attempt restarts
    # from zero instead of leaving the operator stuck.
    for attempt in (0, 1):
        have = 0 if force or attempt == 1 or not os.path.exists(tmp) else os.path.getsize(tmp)
        resumed_run = have > 0
        try:
            complete = False
            try:
                req = urllib.request.Request(url)  # noqa: S310 (URL from region_url)
                if have > 0:
                    req.add_header("Range", f"bytes={have}-")
                resp_cm = urllib.request.urlopen(req, timeout=120)  # noqa: S310 (URL from region_url)
            except urllib.error.HTTPError as exc:
                if exc.code == 416 and have > 0:
                    complete = True  # the .part already holds the whole file
                    resp_cm = None
                else:
                    raise
            hasher = hashlib.md5(usedforsecurity=False)
            if complete:
                with open(tmp, "rb") as fh:
                    for block in iter(lambda: fh.read(1 << 20), b""):
                        hasher.update(block)
            else:
                with resp_cm as resp:
                    status = getattr(resp, "status", 200)
                    resumed = status == 206 and have > 0
                    if not resumed:
                        have = 0  # server ignored Range or no partial file
                    mode = "ab" if resumed else "wb"
                    if resumed:
                        # Seed the hash with the partial prefix so the final
                        # digest covers the whole file.
                        with open(tmp, "rb") as fh:
                            for block in iter(lambda: fh.read(1 << 20), b""):
                                hasher.update(block)
                    total = resp.headers.get("Content-Length")
                    total = (int(total) + have) if total and total.isdigit() else None
                    done = have
                    with open(tmp, mode) as out:
                        # Stream in chunks; extracts can be GBs, so never
                        # buffer the whole file in memory.
                        while True:
                            chunk = resp.read(1 << 20)
                            if not chunk:
                                break
                            out.write(chunk)
                            hasher.update(chunk)
                            done += len(chunk)
                            if progress:
                                progress(done, total)
                        out.flush()
                        os.fsync(out.fileno())  # survive power loss before the rename
                    if total is not None and done != total:
                        raise OSError(f"truncated: got {done} of {total} bytes")
            if expected_md5 and hasher.hexdigest() != expected_md5:
                os.remove(tmp)
                if resumed_run and attempt == 0:
                    continue  # stale partial: restart from zero once
                print(
                    json.dumps(
                        {"error": "md5_mismatch", "region": key, "expected": expected_md5, "got": hasher.hexdigest()}
                    ),
                    file=sys.stderr,
                )
                return 2
        except Exception as exc:  # network errors are reported, not swallowed
            # Keep `.part` so the next run resumes instead of restarting.
            print(
                json.dumps(
                    {
                        "error": "download_failed",
                        "region": key,
                        "url": url,
                        "reason": str(exc),
                        "partial_bytes": os.path.getsize(tmp) if os.path.exists(tmp) else 0,
                        "hint": "re-run to resume",
                    }
                ),
                file=sys.stderr,
            )
            return 2
        break
    size = os.path.getsize(tmp)
    with open(tmp, "rb") as fh:
        head = fh.read(4096)
    if size < 1024 or not any(h in head for h in PBF_MAGIC_HINTS):
        os.remove(tmp)
        print(json.dumps({"error": "not_a_pbf", "region": key, "bytes": size}), file=sys.stderr)
        return 2
    os.replace(tmp, path)
    if not quiet:
        print(
            json.dumps(
                {"region": key, "path": path, "cached": False, "bytes": size, "md5_verified": expected_md5 is not None}
            )
        )
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--list", action="store_true", help="list available regions")
    ap.add_argument("--download", metavar="KEY", help="download (or reuse) a region extract")
    ap.add_argument("--force", action="store_true", help="re-download even if cached")
    ap.add_argument("--path", metavar="KEY", help="print the local path for a region")
    args = ap.parse_args(argv)
    if args.list:
        return list_regions()
    if args.path:
        try:
            print(target_path(args.path))
        except SystemExit as exc:
            print(json.dumps({"error": str(exc)}), file=sys.stderr)
            return 2
        return 0
    if args.download:
        return download(args.download, args.force)
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
