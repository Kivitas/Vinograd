# Privacy and location in offline review

A review page or report can contain a recorded track: longitude, latitude
and altitude over time. That is location data. Sharing an unstripped page
publishes the location of the recording site.

## Controls

- **Demo bundles use synthetic coordinates.** `examples/offline/track.geojson`
  and the fixture corpus under `tests/fixtures/bundles/` are synthetic; they
  do not describe a real place.
- **Strip the track before sharing:**

  ```bash
  python3 tools/vinograd_offline.py view recording/ --strip-location --output share.html
  python3 tools/vinograd_offline.py export recording/ --strip-location --output report
  ```

  `--strip-location` removes the track (and the track attribution) from the
  page or report and adds a note that it was removed. Events, channels,
  tables and summaries stay. It also clears the track when the page is
  built, so the data block contains no coordinates.
- **Check what you share.** The page is a plain HTML file; `grep -c coordinates`
  is a quick sanity check. The export's `report.json` lists the track under
  `artifacts`.

- **Checksums are not signatures.** The optional manifest `files` map detects
  corruption and edits after export, but it travels inside the same bundle. It
  does not prove who exported the bundle.

## What is not protected

The bundle itself is unchanged by a view or export. If the source bundle is
shared, strip it there: remove or replace `track.geojson` (and the `track`
key in `manifest.json`) before sharing the directory.
