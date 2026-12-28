# Offline review: accessibility statement

Target: WCAG 2.2 AA for the standalone review page (`tools/vinograd_offline.py view`).

The page is built for keyboard use, screen readers and reduced-motion
preferences. Charts are canvas-based, so axe-core and other automated tools
cannot inspect their contents. The accessibility contract is therefore:

- **Text summary per chart.** Each chart has a short paragraph that states the
  minimum, maximum and mean from the recorded samples (or the visible window),
  with times and units, and a line naming the level it is drawn from. The
  canvas is linked to both, to the current value and to the chart help with
  `aria-describedby`.
- **Data table per chart.** Every chart has a collapsed `<details>` table with
  a `<caption>`, `<th scope="col">` headers and at most 250 downsampled rows.
  The headers are buttons that sort by elapsed time or value and set
  `aria-sort` on the column header.
- **Focusable plots, timeline and map.** The timeline slider, each chart canvas
  and the map take focus. On the timeline and charts, Left and Right step one
  sample, Page Up and Page Down move a tenth of the window, Home and End go to
  the window edges, Shift with Left or Right moves the window, `+` and `-` zoom
  and `0` shows the full recording. On the map the arrow keys pan, `+` and `-`
  zoom and `0` fits the track. Zoom in, Zoom out, Earlier and Later buttons do
  the same with a pointer; at a limit they stay focusable with
  `aria-disabled="true"`.
- **Keys with nothing focused** (documented under "Keyboard help"): `←`/`→`
  step one sample, `Shift+←`/`Shift+→` move ten samples, `Home`/`End` go to the
  window edges. Character keys are shortcuts only on a focused timeline, chart
  or map, so they cannot fire by accident (WCAG 2.1.4). `Esc` leaves the
  search field.
- **Skip link and live region.** The first Tab stop skips to the timeline. A
  polite live region reads the cursor, the focused chart's value and the
  window at most once per 1.5 s (5 s during playback); the time readout itself
  is not live.
- **Text alternatives for the map.** The map is a schematic coordinate grid
  with no basemap. When a track exists, the current position is also written
  as text under the map (`lat`, `lon`, altitude, attribution). When the track
  is absent or stripped, the map is hidden and a sentence explains how to
  inspect the recording without it.
- **Status messages** use `role="status"` (integrity banner, search errors,
  layout messages, import warnings, quality summary) so assistive technology
  announces them without taking focus.
- **Colour schemes and non-colour cues.** Light and dark schemes follow
  `prefers-color-scheme`, and forced colours use system colours on the
  canvases too. Gaps are hatched bands with solid edges, events are flagged
  marks, the cursor is a dashed line (a ring on the map), run B is dashed and
  the integrity banner carries a symbol, so no state relies on colour alone.
- **Contrast, targets and reflow.** Text meets 4.5:1 and plot colours, control
  borders and focus outlines 3:1 in both schemes. Every target is at least
  24 px; controls are 38 px tall. The page reflows to 320 CSS px without
  horizontal scrolling; wide tables scroll inside their own focusable box.
- **Motion.** Playback is user-started. With `prefers-reduced-motion: reduce`
  the cursor jumps twice a second instead of sliding, and smooth scrolling is
  off.
- **Layouts.** Layouts are stored in the browser only when storage is
  available; import/export uses a plain JSON file (limit 64 KB, by the file
  control, by dropping it on the page or from the keyboard) and never touches
  the network.

## Known gaps

- The canvas traces themselves are not exposed as vector graphics or sonified.
  Users who cannot use the visual trace rely on the summary, table, events,
  status messages and search.
- No screen-reader walkthrough has been recorded in this repository. The
  automated checks cover structure (names, captions, scope, described-by,
  focusability, no CSP violations) but not the reading experience.
- Automated scanning with axe-core (vendored, `tools/offline_review/vendor`)
  runs in `tests/test_offline_accessibility.py` over the demo page, a
  100,000-row page and a comparison page, in light and dark schemes at 1280 px,
  640 px at 2x and 320 px, before and after opening every `<details>`. Any
  violation of a WCAG 2.0/2.1/2.2 A or AA rule fails, whatever its impact, and
  so does a serious or critical best-practice violation. The same test walks
  every control with Tab and Shift+Tab and drives the timeline, charts, map,
  buttons, layouts and data-quality links from the keyboard. Canvas pixels are
  outside axe's scope and a clean scan does not replace the manual checklist
  below.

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
