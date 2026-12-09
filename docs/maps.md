# Local OpenStreetMap

vinograd uses OSM as a **scenario anchor + keep-out reference**, never as a
navigation solution. Maps are local files; no tile server is contacted at
run time.

## Sources

| Source | Path | Network |
|---|---|---|
| Bundled world overview | `scenarios/osm/world_overview.geojson` | none |
| Region download | `maps/<id>.osm.pbf` via Geofabrik | one download of the extract you chose |
| Local PBF/GeoJSON | any path you give | none |

The picker is `tools/osm_catalog.py`: it reads Geofabrik's published index
(~550 extracts, cached a week in `maps/catalog.json`, with a small built-in
list as the offline fallback) and presents it as a tree, so you pick a
continent, then a country, then a region and download only that. The whole
planet is deliberately not offered. Extracts are cached; a `.part` file is
staged and only renamed after magic-byte (and MD5 sidecar, when published)
verification, so an interrupted download cannot masquerade as a good map.
Interrupted downloads resume with HTTP Range.

## Indexing & Schema

`tools/osm_ingest.py` builds `storage/vinograd_map.sqlite` with schema
`osm_features(name, kind, centroid_lat, centroid_lon, cell_lat, cell_lon, subtype, ele_m, radius_m)`
and includes automatic migration from legacy schemas, plus a cell index for fast local queries.

- If `osmium` exists: `osmium export` to GeoJSON, ingest, delete temp file.
- Otherwise: `tools/osm_pbf.py`, a standard-library PBF decoder supporting Nodes, DenseNodes, and Ways with elevation (`ele_m`) extraction. Blocks without a `name` key or relevant tags are skipped efficiently; blocks decode in parallel on up to 4 CPUs.
- `--map-db`: couples terrain elevation and obstacles into simulation scenarios.
- 3D GeoJSON tracks incorporate altitude profiles and OSM landmarks.

Scale: pick the smallest extract that covers your site. Any local PBF can
also be clipped while indexing with `--bbox` (stdlib streaming reader, or
osmium when installed):

```bash
python3 tools/osm_ingest.py maps/some-country.osm.pbf --db storage/vinograd_map.sqlite \
    --bbox 37.7,-122.5,37.8,-122.3 --max-features 5000
```

## CLI flow

```bash
python3 tools/vinograd.py            # interactive menu
python3 tools/vinograd.py map-list
python3 tools/vinograd.py map-load region:monaco
python3 tools/vinograd.py map-load pbf:maps/monaco.osm.pbf
python3 tools/vinograd.py run --anchor 43.7384,7.4246 --duration 40 --guidance --arm --map-db storage/vinograd_map.sqlite
```

Loading a new source rebuilds the index: silently mixing two maps would
make anchors ambiguous.

## Verified in this repository

- Downloaded the real `monaco-latest.osm.pbf` (709,533 bytes) from
  Geofabrik.
- Indexed it with the stdlib decoder: named features with categories, elevation (`ele_m`), and subtypes.
- The PBF decode path tested and verified against reference decoders.

## What it is not

- Not a routing engine.
- Not a terrain elevation model; altitude is simulated separately.
- Not authoritative: OSM data is © OpenStreetMap contributors, ODbL.
  Respect the Geofabrik terms and OSM attribution requirements in any
  redistribution.

