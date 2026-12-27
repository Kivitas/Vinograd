#!/usr/bin/env python3
"""Minimal OSM PBF reader (standard library only).

Why: "OpenStreetMap available locally" must not depend on an external
`osmium` binary being installed. This module decodes the OSM PBF wire
format directly:

    [u32 BE header_len][BlobHeader][Blob] ... repeated

with zlib-compressed `PrimitiveBlock`s carrying a string table and
primitive groups. It extracts NODES (plain and DenseNodes) and filtered
WAYS (aeroways, terrain peaks/ridges/saddles, towers/masts, named/ele
buildings/highways/waterways) via a bounded two-pass streaming reader.
Relations remain skipped explicitly (documented limitation).

Scale note: the reader streams block by block and honours a bbox filter
(see osm_ingest.py --bbox); osmium remains an optional fast path when
installed.
"""
from __future__ import annotations

import math
import re
import zlib

# PrimitiveBlock defaults (osmformat.proto)
DEFAULT_GRANULARITY = 100
DEFAULT_LAT_OFFSET = 0
DEFAULT_LON_OFFSET = 0


class PbfError(ValueError):
    """Malformed PBF input. Raised loudly; never partially ingested."""


def _varint(buf: bytes, i: int) -> tuple[int, int]:
    shift = 0
    result = 0
    while True:
        if i >= len(buf):
            raise PbfError("truncated varint")
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, i
        shift += 7
        if shift > 70:
            raise PbfError("varint too long")


def _zigzag(v: int) -> int:
    return (v >> 1) ^ -(v & 1)


def _fields(buf: bytes):
    """Yield (field_number, wire_type, value) for a protobuf message."""
    i = 0
    n = len(buf)
    while i < n:
        key, i = _varint(buf, i)
        field = key >> 3
        wire = key & 7
        if wire == 0:
            value, i = _varint(buf, i)
        elif wire == 1:
            if i + 8 > n:
                raise PbfError("truncated fixed64")
            value = buf[i:i + 8]
            i += 8
        elif wire == 2:
            length, i = _varint(buf, i)
            if i + length > n:
                raise PbfError("truncated length-delimited field")
            value = buf[i:i + length]
            i += length
        elif wire == 5:
            if i + 4 > n:
                raise PbfError("truncated fixed32")
            value = buf[i:i + 4]
            i += 4
        else:
            raise PbfError(f"unsupported wire type {wire}")
        yield field, wire, value


def _packed_svarints(buf: bytes) -> list[int]:
    out = []
    i = 0
    while i < len(buf):
        v, i = _varint(buf, i)
        out.append(_zigzag(v))
    return out


def _packed_varints(buf: bytes) -> list[int]:
    out = []
    i = 0
    while i < len(buf):
        v, i = _varint(buf, i)
        out.append(v)
    return out


def _blob_payload(blob: bytes) -> bytes:
    """Decode a Blob message: raw, or zlib-compressed."""
    raw = None
    zlib_data = None
    for field, _wire, value in _fields(blob):
        if field == 1:
            raw = value
        elif field == 3:
            zlib_data = value
    if raw is not None:
        return raw
    if zlib_data is not None:
        try:
            return zlib.decompress(zlib_data)
        except zlib.error as exc:
            raise PbfError(f"zlib: {exc}") from exc
    raise PbfError("blob has neither raw nor zlib data")


def _string_table(block: bytes) -> list[str]:
    """String table exactly as the file indexes it.

    Indexes in the block are direct offsets, and index 0 is the empty
    string by convention. Prepending another "" here shifts every tag by
    one (a real bug caught by decoding Monaco: tags came out as
    {'': 'crossing'}).
    """
    table: list[str] = [""]
    for field, _wire, value in _fields(block):
        if field == 1:  # PrimitiveBlock.stringtable
            strings = []
            for f2, _w2, v2 in _fields(value):
                if f2 == 1:
                    strings.append(v2.decode("utf-8", "replace"))
            if strings:
                table = strings
            break
    return table


def _block_meta(block: bytes) -> tuple[int, int, int]:
    granularity = DEFAULT_GRANULARITY
    lat_offset = DEFAULT_LAT_OFFSET
    lon_offset = DEFAULT_LON_OFFSET
    for field, _wire, value in _fields(block):
        if field == 17:
            granularity = value
        elif field == 19:
            lat_offset = _zigzag(value) if isinstance(value, int) else 0
        elif field == 20:
            lon_offset = _zigzag(value) if isinstance(value, int) else 0
    return granularity, lat_offset, lon_offset


def _groups(block: bytes):
    for field, _wire, value in _fields(block):
        if field == 2:  # PrimitiveBlock.primitivegroup
            yield value


def _node_tags(keys: list[int], vals: list[int], table: list[str]) -> dict[str, str]:
    tags = {}
    for k, v in zip(keys, vals, strict=False):
        if 0 < k < len(table) and 0 < v < len(table):
            tags[table[k]] = table[v]
    return tags


def _decode_group(group: bytes, table: list[str], gran: int,
                  lat_off: int, lon_off: int):
    for field, _wire, value in _fields(group):
        if field == 1:  # Node
            node_id = lat_raw = lon_raw = None
            keys: list[int] = []
            vals: list[int] = []
            for f2, w2, v2 in _fields(value):
                if f2 == 1:
                    node_id = _zigzag(v2)
                elif f2 == 2:
                    keys = _packed_varints(v2) if w2 == 2 else [v2]
                elif f2 == 3:
                    vals = _packed_varints(v2) if w2 == 2 else [v2]
                elif f2 == 8:
                    lat_raw = _zigzag(v2)
                elif f2 == 9:
                    lon_raw = _zigzag(v2)
            if node_id is None or lat_raw is None or lon_raw is None:
                continue
            tags = _node_tags(keys, vals, table)
            if tags:
                yield (
                    1e-9 * (lat_off + gran * lat_raw),
                    1e-9 * (lon_off + gran * lon_raw),
                    node_id,
                    tags,
                )
        elif field == 2:  # DenseNodes
            ids: list[int] = []
            lats: list[int] = []
            lons: list[int] = []
            keys_vals: list[int] = []
            for f2, w2, v2 in _fields(value):
                if f2 == 1:
                    ids = _packed_svarints(v2) if w2 == 2 else [_zigzag(v2)]
                elif f2 == 8:
                    lats = _packed_svarints(v2) if w2 == 2 else [_zigzag(v2)]
                elif f2 == 9:
                    lons = _packed_svarints(v2) if w2 == 2 else [_zigzag(v2)]
                elif f2 == 10:
                    keys_vals = _packed_varints(v2) if w2 == 2 else [v2]
            if not ids or len(lats) != len(ids) or len(lons) != len(ids):
                raise PbfError("dense nodes length mismatch")
            # Delta decoding.
            for arr in (ids, lats, lons):
                for j in range(1, len(arr)):
                    arr[j] += arr[j - 1]
            # keys_vals is a flat list with 0 separating tags per node.
            pos = 0
            for j, node_id in enumerate(ids):
                tags: dict[str, str] = {}
                if keys_vals:
                    while pos < len(keys_vals) and keys_vals[pos] != 0:
                        k = keys_vals[pos]
                        v = keys_vals[pos + 1] if pos + 1 < len(keys_vals) else 0
                        pos += 2
                        if 0 < k < len(table) and 0 < v < len(table):
                            tags[table[k]] = table[v]
                    pos += 1  # skip separator
                if tags:
                    yield (
                        1e-9 * (lat_off + gran * lats[j]),
                        1e-9 * (lon_off + gran * lons[j]),
                        node_id,
                        tags,
                    )
        # fields 3 (ways) and 4 (relations) are intentionally skipped.


def iter_nodes_reference(path: str):
    """Slow, simple reference decoder (kept so the fast path is checked against it)."""
    with open(path, "rb") as fh:
        while True:
            header_len_bytes = fh.read(4)
            if not header_len_bytes:
                return
            if len(header_len_bytes) != 4:
                raise PbfError("truncated blob header length")
            header_len = int.from_bytes(header_len_bytes, "big")
            if header_len <= 0 or header_len > 64 * 1024:
                raise PbfError(f"implausible blob header length {header_len}")
            header = fh.read(header_len)
            if len(header) != header_len:
                raise PbfError("truncated blob header")
            blob_type = None
            data_size = None
            for field, _wire, value in _fields(header):
                if field == 1:
                    blob_type = value.decode("ascii", "replace")
                elif field == 3:
                    data_size = value
            if blob_type is None or data_size is None:
                raise PbfError("blob header missing type/datasize")
            blob = fh.read(data_size)
            if len(blob) != data_size:
                raise PbfError("truncated blob")
            if blob_type != "OSMData":
                continue  # OSMHeader
            block = _blob_payload(blob)
            table = _string_table(block)
            gran, lat_off, lon_off = _block_meta(block)
            for group in _groups(block):
                yield from _decode_group(group, table, gran, lat_off, lon_off)


# ---------------------------------------------------------------- fast path
def _unpack_varints(buf: bytes, signed: bool, limit: int | None = None) -> list[int]:
    """Decode a packed varint array with one tight loop (no per-value calls).
    `limit` stops after that many values (used to skip the tail we don't need)."""
    out: list[int] = []
    append = out.append
    i, n = 0, len(buf)
    while i < n:
        b = buf[i]
        i += 1
        if b < 0x80:
            v = b
        else:
            v = b & 0x7F
            shift = 7
            while True:
                if i >= n:
                    raise PbfError("truncated varint")
                b = buf[i]
                i += 1
                v |= (b & 0x7F) << shift
                if b < 0x80:
                    break
                shift += 7
                if shift > 70:
                    raise PbfError("varint too long")
        append((v >> 1) ^ -(v & 1) if signed else v)
        if limit is not None and len(out) >= limit:
            break
    return out


_CONT = bytes(range(0x80, 256))


def _dense_fast(value: bytes, table: list[str], gran: int, lat_off: int, lon_off: int,
                name_idx: int | None, bbox):
    """DenseNodes -> (lat, lon, tags) for tagged nodes only.

    Cheap tests first: no keys_vals, or (when a key is required) none of the
    nodes carries it => the id/lat/lon arrays are never decoded. Node ids are
    never decoded (callers don't use them)."""
    lats_b = lons_b = kv = b""
    for f2, w2, v2 in _fields(value):
        if f2 == 8 and w2 == 2:
            lats_b = v2
        elif f2 == 9 and w2 == 2:
            lons_b = v2
        elif f2 == 10 and w2 == 2:
            kv = v2
    if not kv:
        return
    n = len(lats_b.translate(None, _CONT))        # varints = bytes without the continuation bit
    if len(lons_b.translate(None, _CONT)) != n:
        raise PbfError("dense nodes length mismatch")
    chunks = kv.split(b"\x00")                      # canonical varints: a 0x00 byte is a node separator
    if len(chunks) - 1 != n:                       # non-canonical encoder: use the safe slow path
        raise _NotCanonical()
    tagged = []
    last = -1
    for j, c in enumerate(chunks[:-1]):
        if not c:
            continue
        pairs = _unpack_varints(c, False)
        if name_idx is not None and name_idx not in pairs[0::2]:
            continue
        tagged.append((j, pairs))
        last = j
    if not tagged:
        return
    lats = _unpack_varints(lats_b, True, last + 1)
    lons = _unpack_varints(lons_b, True, last + 1)
    la = lo = 0
    want = {j for j, _ in tagged}
    pos = {}
    for j in range(last + 1):
        la += lats[j]
        lo += lons[j]
        if j in want:
            pos[j] = (1e-9 * (lat_off + gran * la), 1e-9 * (lon_off + gran * lo))
    for j, pairs in tagged:
        lat, lon = pos[j]
        if bbox is not None and not (bbox[0] <= lat <= bbox[2] and bbox[1] <= lon <= bbox[3]):
            continue
        tags = {}
        for k, v in zip(pairs[0::2], pairs[1::2], strict=False):
            if 0 < k < len(table) and 0 < v < len(table):
                tags[table[k]] = table[v]
        if tags:
            yield lat, lon, tags


class _NotCanonical(Exception):
    pass


def _decode_blob_fast(blob: bytes, require_key: str | None, bbox) -> list:
    block = _blob_payload(blob)
    table = _string_table(block)
    name_idx = None
    if require_key is not None:
        if require_key not in table:
            return []            # no node in this whole block has the key
        name_idx = table.index(require_key)
    gran, lat_off, lon_off = _block_meta(block)
    out = []
    for group in _groups(block):
        for field, _wire, value in _fields(group):
            if field == 2:
                try:
                    out.extend(_dense_fast(value, table, gran, lat_off, lon_off, name_idx, bbox))
                except _NotCanonical:
                    for lat, lon, _id, tags in _decode_group(group, table, gran, lat_off, lon_off):
                        if (require_key is None or require_key in tags) and (
                                bbox is None or (bbox[0] <= lat <= bbox[2] and bbox[1] <= lon <= bbox[3])):
                            out.append((lat, lon, tags))
                    break
            elif field == 1:  # plain (non-dense) nodes are rare: reference path
                for lat, lon, _id, tags in _decode_group(group, table, gran, lat_off, lon_off):
                    if (require_key is None or require_key in tags) and (
                            bbox is None or (bbox[0] <= lat <= bbox[2] and bbox[1] <= lon <= bbox[3])):
                        out.append((lat, lon, tags))
                break
    return out


def _worker(args):
    blob, require_key, bbox = args
    return _decode_blob_fast(blob, require_key, bbox)


def _iter_blobs(path: str):
    """Yield the raw blob bytes of every OSMData block (headers validated)."""
    with open(path, "rb") as fh:
        while True:
            header_len_bytes = fh.read(4)
            if not header_len_bytes:
                return
            if len(header_len_bytes) != 4:
                raise PbfError("truncated blob header length")
            header_len = int.from_bytes(header_len_bytes, "big")
            if header_len <= 0 or header_len > 64 * 1024:
                raise PbfError(f"implausible blob header length {header_len}")
            header = fh.read(header_len)
            if len(header) != header_len:
                raise PbfError("truncated blob header")
            blob_type = data_size = None
            for field, _wire, value in _fields(header):
                if field == 1:
                    blob_type = value.decode("ascii", "replace")
                elif field == 3:
                    data_size = value
            if blob_type is None or data_size is None:
                raise PbfError("blob header missing type/datasize")
            blob = fh.read(data_size)
            if len(blob) != data_size:
                raise PbfError("truncated blob")
            if blob_type == "OSMData":
                yield blob


def iter_nodes(path: str, require_key: str | None = None, bbox=None, workers: int | None = None):
    """Yield (lat, lon, node_id, tags) for tagged nodes in a PBF file.

    Fast path: blocks without `require_key` are skipped without decoding
    coordinates; node ids are not decoded (yielded as 0); `bbox` is
    (min_lat, min_lon, max_lat, max_lon). With workers > 1 blocks are decoded
    in parallel processes (default: up to 4, never more than the CPU count).
    Results match iter_nodes_reference() for the same filters."""
    if workers is None:
        import os
        workers = max(1, min(4, os.cpu_count() or 1))
    jobs = ((blob, require_key, bbox) for blob in _iter_blobs(path))
    if workers <= 1:
        for job in jobs:
            for lat, lon, tags in _worker(job):
                yield lat, lon, 0, tags
        return
    import multiprocessing
    ctx = multiprocessing.get_context("fork" if hasattr(__import__("os"), "fork") else "spawn")
    with ctx.Pool(workers) as pool:
        for res in pool.imap(_worker, jobs, chunksize=2):
            for lat, lon, tags in res:
                yield lat, lon, 0, tags


# ------------------------------------------- Way + Node feature extraction
_AEROWAY_KEEP = frozenset({"aerodrome", "runway", "helipad", "launchpad", "taxiway", "apron"})
_NATURAL_KEEP = frozenset({"peak", "volcano", "saddle", "cliff", "ridge"})
_MANMADE_KEEP = frozenset({"launch_pad", "tower", "mast", "chimney", "radar"})
_FEATURE_KEYS = frozenset({
    "aeroway", "natural", "man_made", "place", "amenity",
    "building", "highway", "waterway", "ele", "height", "name",
})
_PRIORITY_ORDER = ("aeroway", "natural", "man_made", "place", "amenity",
                   "building", "highway", "waterway")
_ELE_COMMA_RE = re.compile(r"(?<=\d),(?=\d{3}(?:\D|$))")
_ELE_NUM_RE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)")
_ELE_FEET_RE = re.compile(r"(?:\bft\b|\bfeet\b|['\u2032]$)", re.I)


def parse_ele_m(val: str | None) -> float | None:
    """Parse an OSM `ele` tag into meters (handling 'm', 'ft', commas).

    Returns None when unparseable or outside [-500, 9000] m.
    """
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None
    for sep in (";", "/"):
        if sep in s:
            s = s.split(sep, 1)[0].strip()
    is_feet = bool(_ELE_FEET_RE.search(s))
    s_clean = _ELE_COMMA_RE.sub("", s)
    m = _ELE_NUM_RE.match(s_clean)
    if not m:
        return None
    try:
        v = float(m.group(1))
    except ValueError:
        return None
    if not math.isfinite(v):
        return None
    if is_feet:
        v *= 0.3048
    if v < -500.0 or v > 9000.0:
        return None
    return round(v, 2)


def classify_tags(tags: dict[str, str]) -> tuple[str, str] | None:
    """Return (kind, subtype) for map-worthy OSM tags, else None."""
    if not tags:
        return None
    av = tags.get("aeroway")
    if av in _AEROWAY_KEEP:
        return ("aeroway", av)
    nv = tags.get("natural")
    if nv in _NATURAL_KEEP:
        return ("natural", nv)
    mv = tags.get("man_made")
    if mv in _MANMADE_KEEP:
        return ("man_made", mv)
    if tags.get("name") or tags.get("ele") or tags.get("height"):
        for k in _PRIORITY_ORDER:
            v = tags.get(k)
            if v:
                return (k, v)
        if tags.get("name"):
            return ("node", "named")
        if tags.get("ele"):
            return ("elevation", "spot")
    return None


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in meters between two WGS84 coordinates."""
    r = 6371000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp * 0.5) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl * 0.5) ** 2
    return 2.0 * r * math.asin(min(1.0, math.sqrt(max(0.0, a))))


def _decode_ways_blob(blob: bytes) -> list[tuple[str, str, str, float | None, tuple[int, ...]]]:
    """Pass 1 worker: decode filtered Way blocks without reading nodes."""
    block = _blob_payload(blob)
    table = _string_table(block)
    if not any(k in table for k in _FEATURE_KEYS):
        return []
    out = []
    for group in _groups(block):
        for field, _wire, value in _fields(group):
            if field != 3:  # Way
                continue
            keys: list[int] = []
            vals: list[int] = []
            raw_refs: list[int] = []
            for f2, w2, v2 in _fields(value):
                if f2 == 2:
                    keys = _packed_varints(v2) if w2 == 2 else [v2]
                elif f2 == 3:
                    vals = _packed_varints(v2) if w2 == 2 else [v2]
                elif f2 == 8:
                    if w2 == 2:
                        raw_refs = _unpack_varints(v2, True)
                    else:
                        raw_refs.append(_zigzag(v2))
            if not raw_refs:
                continue
            tags = _node_tags(keys, vals, table)
            cls = classify_tags(tags)
            if cls is None:
                continue
            acc = 0
            abs_refs = []
            for d in raw_refs:
                acc += d
                abs_refs.append(acc)
            out.append((tags.get("name", ""), cls[0], cls[1],
                        parse_ele_m(tags.get("ele")), tuple(abs_refs)))
    return out


_PASS2_NEEDED: set[int] = set()
_PASS2_BBOX = None


def _pass2_blob(blob: bytes) -> tuple[dict[int, tuple[float, float]], list]:
    """Pass 2 worker: resolve way vertex coordinates and emit POI nodes."""
    needed = _PASS2_NEEDED
    bbox = _PASS2_BBOX
    block = _blob_payload(blob)
    table = _string_table(block)
    key_indices = {i for i, s in enumerate(table) if s in _FEATURE_KEYS}
    if not needed and not key_indices:
        return {}, []
    gran, lat_off, lon_off = _block_meta(block)
    coords: dict[int, tuple[float, float]] = {}
    pois: list = []

    for group in _groups(block):
        for field, _wire, value in _fields(group):
            if field == 2:  # DenseNodes
                ids_b = lats_b = lons_b = kv = b""
                for f2, w2, v2 in _fields(value):
                    if f2 == 1 and w2 == 2:
                        ids_b = v2
                    elif f2 == 8 and w2 == 2:
                        lats_b = v2
                    elif f2 == 9 and w2 == 2:
                        lons_b = v2
                    elif f2 == 10 and w2 == 2:
                        kv = v2
                n = len(lats_b.translate(None, _CONT))
                if len(lons_b.translate(None, _CONT)) != n:
                    raise PbfError("dense nodes length mismatch")
                try:
                    matched_j: list[int] = []
                    ids: list[int] = []
                    if needed:
                        if not ids_b:
                            raise _NotCanonical()
                        ids = _unpack_varints(ids_b, True)
                        if len(ids) != n:
                            raise PbfError("dense nodes id length mismatch")
                        nid_acc = 0
                        for j in range(n):
                            nid_acc += ids[j]
                            ids[j] = nid_acc
                            if nid_acc in needed:
                                matched_j.append(j)
                    tagged: list[tuple[int, list[int]]] = []
                    if kv and key_indices:
                        chunks = kv.split(b"\x00")
                        if len(chunks) - 1 != n:
                            raise _NotCanonical()
                        for j, c in enumerate(chunks[:-1]):
                            if not c:
                                continue
                            pairs = _unpack_varints(c, False)
                            if any(k in key_indices for k in pairs[0::2]):
                                tagged.append((j, pairs))
                    max_j = max(max(matched_j, default=-1),
                                max((j for j, _ in tagged), default=-1))
                    if max_j < 0:
                        continue
                    lats = _unpack_varints(lats_b, True, max_j + 1)
                    lons = _unpack_varints(lons_b, True, max_j + 1)
                    la = lo = 0
                    want = set(matched_j) | {j for j, _ in tagged}
                    pos: dict[int, tuple[float, float]] = {}
                    for j in range(max_j + 1):
                        la += lats[j]
                        lo += lons[j]
                        if j in want:
                            pos[j] = (1e-9 * (lat_off + gran * la),
                                      1e-9 * (lon_off + gran * lo))
                    for j in matched_j:
                        coords[ids[j]] = pos[j]
                    for j, pairs in tagged:
                        lat, lon = pos[j]
                        if bbox is not None and not (bbox[0] <= lat <= bbox[2] and bbox[1] <= lon <= bbox[3]):
                            continue
                        tags = {}
                        for k, v in zip(pairs[0::2], pairs[1::2], strict=False):
                            if 0 < k < len(table) and 0 < v < len(table):
                                tags[table[k]] = table[v]
                        cls = classify_tags(tags)
                        if cls is not None:
                            pois.append((lat, lon, tags.get("name", ""),
                                         cls[0], cls[1], parse_ele_m(tags.get("ele")), 0.0))
                except _NotCanonical:
                    for lat, lon, nid, tags in _decode_group(group, table, gran, lat_off, lon_off):
                        if nid in needed:
                            coords[nid] = (lat, lon)
                        cls = classify_tags(tags)
                        if cls is not None and (
                                bbox is None or (bbox[0] <= lat <= bbox[2] and bbox[1] <= lon <= bbox[3])):
                            pois.append((lat, lon, tags.get("name", ""),
                                         cls[0], cls[1], parse_ele_m(tags.get("ele")), 0.0))
                    break
            elif field == 1:  # Plain Node
                node_id = lat_raw = lon_raw = None
                keys: list[int] = []
                vals: list[int] = []
                for f2, w2, v2 in _fields(value):
                    if f2 == 1:
                        node_id = _zigzag(v2)
                    elif f2 == 2:
                        keys = _packed_varints(v2) if w2 == 2 else [v2]
                    elif f2 == 3:
                        vals = _packed_varints(v2) if w2 == 2 else [v2]
                    elif f2 == 8:
                        lat_raw = _zigzag(v2)
                    elif f2 == 9:
                        lon_raw = _zigzag(v2)
                if node_id is None or lat_raw is None or lon_raw is None:
                    continue
                lat = 1e-9 * (lat_off + gran * lat_raw)
                lon = 1e-9 * (lon_off + gran * lon_raw)
                if node_id in needed:
                    coords[node_id] = (lat, lon)
                tags = _node_tags(keys, vals, table)
                cls = classify_tags(tags)
                if cls is not None and (bbox is None or (bbox[0] <= lat <= bbox[2] and bbox[1] <= lon <= bbox[3])):
                    pois.append((lat, lon, tags.get("name", ""),
                                 cls[0], cls[1], parse_ele_m(tags.get("ele")), 0.0))
    return coords, pois


def iter_features(path: str, bbox=None, include_ways: bool = True,
                  max_way_refs: int = 500000, workers: int | None = None):
    """Yield (lat, lon, name, kind, subtype, ele_m, radius_m) for map-worthy nodes & ways.

    Uses a bounded two-pass streaming scan:
      Pass 1 (if include_ways): scan Way blocks only, keep aeroways/peaks/
             towers/named-or-ele features, collect vertex IDs up to max_way_refs.
      Pass 2: stream Node/DenseNodes once, resolve vertex coordinates and yield POIs.
      Finally: compute way centroids + radius_m, apply bbox filter, and yield ways.
    """
    global _PASS2_NEEDED, _PASS2_BBOX
    import multiprocessing
    import os

    if workers is None:
        workers = max(1, min(4, os.cpu_count() or 1))
    can_fork = hasattr(os, "fork")

    ways: list[tuple[str, str, str, float | None, tuple[int, ...]]] = []
    needed_ids: set[int] = set()

    if include_ways:
        def collect_ways(way_list):
            for w in way_list:
                if len(needed_ids) >= max_way_refs:
                    break
                ways.append(w)
                needed_ids.update(w[4])

        if workers <= 1:
            for blob in _iter_blobs(path):
                collect_ways(_decode_ways_blob(blob))
        else:
            ctx = multiprocessing.get_context("fork" if can_fork else "spawn")
            with ctx.Pool(workers) as pool:
                for res in pool.imap(_decode_ways_blob, _iter_blobs(path), chunksize=2):
                    collect_ways(res)

    coords: dict[int, tuple[float, float]] = {}
    _PASS2_NEEDED = needed_ids
    _PASS2_BBOX = bbox
    try:
        if workers <= 1 or not can_fork:
            for blob in _iter_blobs(path):
                c_part, p_part = _pass2_blob(blob)
                if c_part:
                    coords.update(c_part)
                for poi in p_part:
                    yield poi
        else:
            ctx = multiprocessing.get_context("fork")
            with ctx.Pool(workers) as pool:
                for c_part, p_part in pool.imap(_pass2_blob, _iter_blobs(path), chunksize=2):
                    if c_part:
                        coords.update(c_part)
                    for poi in p_part:
                        yield poi
    finally:
        _PASS2_NEEDED = set()
        _PASS2_BBOX = None

    for name, kind, subtype, ele_m, refs in ways:
        pts = [coords[r] for r in refs if r in coords]
        if not pts:
            continue
        clat = sum(p[0] for p in pts) / len(pts)
        clon = sum(p[1] for p in pts) / len(pts)
        if bbox is not None and not (bbox[0] <= clat <= bbox[2] and bbox[1] <= clon <= bbox[3]):
            continue
        radius_m = max((haversine_m(clat, clon, p[0], p[1]) for p in pts), default=0.0)
        yield (clat, clon, name, kind, subtype, ele_m, round(radius_m, 2))

