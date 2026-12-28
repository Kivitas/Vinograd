"""Fast PBF decoder must match the reference decoder on a synthetic extract."""

import os
import random
import struct
import sys
import tempfile
import unittest
import zlib

ROOT = os.path.normpath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import osm_pbf  # noqa: E402


def varint(v):
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def zz(v):
    return (v << 1) ^ (v >> 63)


def fld(num, wire, payload):
    key = varint((num << 3) | wire)
    if wire == 2:
        return key + varint(len(payload)) + payload
    return key + payload


def packed(vals, signed):
    return b"".join(varint(zz(v) if signed else v) for v in vals)


def dense_block(nodes, strings):
    """nodes: list of (lat_deg, lon_deg, {tags}). Strings table built from `strings`."""
    table = [b""] + [s.encode() for s in strings]
    idx = {s: i for i, s in enumerate(strings, 1)}
    ids, lats, lons, kv = [], [], [], []
    pid = pla = plo = 0
    for n, (lat, lon, tags) in enumerate(nodes, 1):
        la, lo = round(lat * 1e7), round(lon * 1e7)  # granularity 100 => units of 1e-7 deg
        ids.append(n - pid)
        pid = n
        lats.append(la - pla)
        pla = la
        lons.append(lo - plo)
        plo = lo
        for k, v in tags.items():
            kv += [idx[k], idx[v]]
        kv.append(0)
    dense = (
        fld(1, 2, packed(ids, True))
        + fld(8, 2, packed(lats, True))
        + fld(9, 2, packed(lons, True))
        + fld(10, 2, packed(kv, False))
    )
    group = fld(2, 2, dense)
    st = b"".join(fld(1, 2, s) for s in table)
    return fld(1, 2, st) + fld(2, 2, group) + fld(17, 0, varint(100)) + fld(19, 0, varint(0)) + fld(20, 0, varint(0))


def blob(kind, block):
    z = fld(2, 0, varint(len(block))) + fld(3, 2, zlib.compress(block))
    header = fld(1, 2, kind.encode()) + fld(3, 0, varint(len(z)))
    return struct.pack(">I", len(header)) + header + z


def write_pbf(path, blocks):
    with open(path, "wb") as fh:
        fh.write(blob("OSMHeader", b""))
        for b in blocks:
            fh.write(blob("OSMData", b))


class TestFastPbf(unittest.TestCase):
    def setUp(self):
        rnd = random.Random(7)  # noqa: S311 (seeded fixture data)
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "t.osm.pbf")
        strings = ["name", "amenity", "place", "cafe", "town", "Alpha", "Beta", "highway", "x"]
        blocks = []
        for _blk in range(6):
            nodes = []
            for _ in range(500):
                lat = 43.0 + rnd.random() * 2
                lon = 7.0 + rnd.random() * 2
                r = rnd.random()
                tags = {}
                if r < 0.05:
                    tags = {"name": rnd.choice(["Alpha", "Beta"]), "amenity": "cafe"}
                elif r < 0.08:
                    tags = {"highway": "x"}  # tagged but unnamed
                nodes.append((lat, lon, tags))
            blocks.append(dense_block(nodes, strings))
        # a block in which no node has any name tag at all (string table lacks "name")
        blocks.append(dense_block([(44.0, 8.0, {"highway": "x"})], ["highway", "x"]))
        write_pbf(self.path, blocks)

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def norm(it):
        return sorted((round(a, 6), round(b, 6), tuple(sorted(t.items()))) for a, b, _id, t in it)

    def test_matches_reference_named_nodes(self):
        ref = self.norm(n for n in osm_pbf.iter_nodes_reference(self.path) if "name" in n[3])
        self.assertGreater(len(ref), 50)
        for workers in (1, 2):
            fast = self.norm(osm_pbf.iter_nodes(self.path, require_key="name", workers=workers))
            self.assertEqual(ref, fast, f"workers={workers}")

    def test_without_filter_returns_all_tagged_nodes(self):
        ref = self.norm(osm_pbf.iter_nodes_reference(self.path))
        fast = self.norm(osm_pbf.iter_nodes(self.path, workers=1))
        self.assertEqual(ref, fast)

    def test_bbox_filter(self):
        bbox = (43.5, 7.5, 44.0, 8.2)
        ref = self.norm(
            n
            for n in osm_pbf.iter_nodes_reference(self.path)
            if "name" in n[3] and bbox[0] <= n[0] <= bbox[2] and bbox[1] <= n[1] <= bbox[3]
        )
        fast = self.norm(osm_pbf.iter_nodes(self.path, require_key="name", bbox=bbox, workers=1))
        self.assertEqual(ref, fast)
        self.assertTrue(0 < len(fast) < len(self.norm(osm_pbf.iter_nodes(self.path, require_key="name", workers=1))))

    def test_truncated_file_raises(self):
        with open(self.path, "rb") as fh:
            data = fh.read()
        with open(self.path, "wb") as fh:
            fh.write(data[:-50])
        with self.assertRaises(osm_pbf.PbfError):
            list(osm_pbf.iter_nodes(self.path, require_key="name", workers=1))


def way_block(ways, strings):
    """ways: list of (way_id, [(lat, lon)], {tags})"""
    table = [b""] + [s.encode() for s in strings]
    idx = {s: i for i, s in enumerate(strings, 1)}
    group_bytes = bytearray()
    for wid, nodes, tags in ways:
        # Way fields: id=1, keys=2 (packed), vals=3 (packed), refs=8 (packed delta-encoded svarint)
        w_bytes = fld(1, 0, varint(wid))
        keys, vals = [], []
        for k, v in tags.items():
            keys.append(idx[k])
            vals.append(idx[v])
        if keys:
            w_bytes += fld(2, 2, packed(keys, False)) + fld(3, 2, packed(vals, False))

        # Refs: delta-encoded node IDs
        # First node ID absolute, subsequent are diffs
        refs = []
        last_id = 0
        for n_id, _, _ in nodes:
            refs.append(n_id - last_id)
            last_id = n_id
        w_bytes += fld(8, 2, packed(refs, True))
        group_bytes += fld(3, 2, w_bytes)

    # Also include the nodes in DenseNodes so pass 2 can resolve them!
    all_nodes = []
    for _, nodes, _ in ways:
        for _n_id, lat, lon in nodes:
            all_nodes.append((lat, lon, {}))

    # We can combine dense block nodes and way group
    # Let's construct a PrimitiveBlock with string table, dense nodes (or regular nodes), and way group.
    st = b"".join(fld(1, 2, s) for s in table)

    # Build dense nodes for all referenced nodes
    ids, lats, lons = [], [], []
    pid = pla = plo = 0
    for n_id, lat, lon in [n for _, nodes, _ in ways for n in nodes]:
        la, lo = round(lat * 1e7), round(lon * 1e7)
        ids.append(n_id - pid)
        pid = n_id
        lats.append(la - pla)
        pla = la
        lons.append(lo - plo)
        plo = lo
    dense = fld(1, 2, packed(ids, True)) + fld(8, 2, packed(lats, True)) + fld(9, 2, packed(lons, True))

    group = fld(2, 2, dense) + group_bytes
    return fld(1, 2, st) + fld(2, 2, group) + fld(17, 0, varint(100)) + fld(19, 0, varint(0)) + fld(20, 0, varint(0))


class TestFastPbfAdvanced(unittest.TestCase):
    def test_parse_ele_m(self):
        self.assertEqual(osm_pbf.parse_ele_m("1850 m"), 1850.0)
        self.assertEqual(osm_pbf.parse_ele_m("4,000 ft"), round(4000 * 0.3048, 2))
        self.assertEqual(osm_pbf.parse_ele_m("-12"), -12.0)
        self.assertEqual(osm_pbf.parse_ele_m("120;125"), 120.0)
        self.assertIsNone(osm_pbf.parse_ele_m("invalid"))
        self.assertIsNone(osm_pbf.parse_ele_m("9500 m"))

    def test_classify_tags(self):
        self.assertEqual(osm_pbf.classify_tags({"aeroway": "runway"}), ("aeroway", "runway"))
        self.assertEqual(osm_pbf.classify_tags({"natural": "peak"}), ("natural", "peak"))
        self.assertEqual(osm_pbf.classify_tags({"man_made": "tower"}), ("man_made", "tower"))
        self.assertEqual(osm_pbf.classify_tags({"highway": "primary", "name": "Main St"}), ("highway", "primary"))
        self.assertIsNone(osm_pbf.classify_tags({"highway": "residential"}))

    def test_iter_features(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            path = os.path.join(tmp.name, "ways.osm.pbf")
            strings = [
                "aeroway",
                "runway",
                "natural",
                "peak",
                "man_made",
                "tower",
                "highway",
                "primary",
                "residential",
                "name",
                "ele",
                "Main St",
                "Mt Blanc",
                "1850 m",
            ]
            ways = [
                (1, [(101, 45.0, 7.0), (102, 45.1, 7.1)], {"aeroway": "runway", "name": "Main St"}),
                (2, [(103, 46.0, 8.0)], {"natural": "peak", "ele": "1850 m", "name": "Mt Blanc"}),
                (3, [(104, 47.0, 9.0)], {"man_made": "tower"}),
                (4, [(105, 48.0, 10.0), (106, 48.1, 10.1)], {"highway": "residential"}),  # unnamed: filtered out
            ]
            block = way_block(ways, strings)
            with open(path, "wb") as fh:
                fh.write(blob("OSMHeader", b""))
                fh.write(blob("OSMData", block))

            features = list(osm_pbf.iter_features(path, workers=1))
            # Expect runway, peak, tower. Residential should be filtered out.
            self.assertEqual(len(features), 3)
            kinds = {f[3] for f in features}
            self.assertIn("aeroway", kinds)
            self.assertIn("natural", kinds)
            self.assertIn("man_made", kinds)

            peak_feat = next(f for f in features if f[3] == "natural")
            self.assertEqual(peak_feat[5], 1850.0)

            runway_feat = next(f for f in features if f[3] == "aeroway")
            self.assertGreater(runway_feat[6], 0.0)  # radius_m > 0
            self.assertIsNotNone(runway_feat[0])  # centroid lat
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
