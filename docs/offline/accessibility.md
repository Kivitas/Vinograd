# Offline review: accessibility statement

Target: WCAG 2.2 AA for the standalone review page (`tools/vinograd_offline.py view`).

The page is built for keyboard use, screen readers and reduced-motion
preferences. Charts are canvas-based, so axe-core and other automated tools
cannot inspect their contents. The accessibility contract is therefore:

- **Text summary per chart.** Each chart has a short paragraph that states the
  minimum, maximum and mean from the recorded samples (or the visible window),
  with times and units. The canvas is linked to it with `aria-describedby`.
- **Data table per chart.** Every chart has a collapsed `<details>` table with
  a `<caption>`, `<th scope="col">` headers and at most 250 downsampled rows.
  The headers are buttons that sort by elapsed time or value and set
  `aria-sort` on the column header.
- **Focusable plots.** Each canvas has `tabindex="0"`. Left and Right move the
  cursor, `+` zooms to the cursor.
- **Keyboard shortcuts** (documented in the page, under "Keyboard shortcuts"):
  `←`/`→` step one sample, `Shift+←`/`Shift+→` move ten samples, `Home`/`End`
  go to the window edges, `+` zooms to the cursor, `-` returns to the full
  recording, `/` focuses the search field, `Esc` leaves it.
- **Text alternatives for the map.** The map is a schematic coordinate grid
  with no basemap. When a track exists, the current position is also written
  as text under the map (`lat`, `lon`, altitude, attribution). When the track
  is absent or stripped, the map is hidden and a sentence explains how to
  inspect the recording without it.
- **Status messages** use `role="status"` (integrity banner, search errors,
  layout messages, import warnings, quality summary) so assistive technology
  announces them without taking focus.
- **Contrast and targets.** Body text uses `#f1f4ed` on `#111718`; muted text
  `#b0c1bf` on panels. Controls are at least 38 px tall (30 px for row buttons).
  Focus outlines are 3 px `#f3cf86`.
- **Motion.** Playback advances the cursor only in discrete steps; there is no
  automatic animation. `prefers-reduced-motion` disables smooth scrolling.
- **Layouts.** Layouts are stored in the browser only when storage is
  available; import/export uses a plain JSON file (limit 1 MB) and never
  touches the network.

## Known gaps

- The canvas traces themselves are not exposed as vector graphics or sonified.
  Users who cannot use the visual trace rely on the summary, table, events,
  status messages and search.
- No screen-reader walkthrough has been recorded in this repository. The
  automated checks cover structure (names, captions, scope, described-by,
  focusability, no CSP violations) but not the reading experience.
- Automated scanning with axe-core (WCAG 2.0/2.1/2.2 A and AA tags) runs in
  `tests/test_viewer_e2e.py::ViewerE2ETest::test_axe_has_no_wcag_violations`
  over the demo and reduced pages; canvas pixels are outside its scope and a
  clean scan does not replace the manual checklist below.

## Manual audit checklist

Before a release that changes the page:

1. With a keyboard only, reach every control in DOM order and open one chart
   table. The focus outline must stay visible on canvases.
2. With a screen reader, confirm each chart announces its title, value and
   summary, and that the data table headers are read with scope.
3. With `prefers-reduced-motion: reduce`, confirm no unexpected animation.
4. With 200% zoom at 1280 px width, confirm controls do not overlap and the
   page scrolls without horizontal clipping.
5. With JavaScript disabled, confirm the event, status and telemetry tables
   remain readable and the page explains what is unavailable.
