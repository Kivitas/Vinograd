# Offline review: accessibility statement

Status: in progress. The review page, its generated charts, and their
accessible data tables and text summaries are documented here. This file is
updated by the viewer accessibility work.

- Target: WCAG 2.2 AA.
- Charts are canvas-based. axe-core cannot inspect inside a canvas, so
  automated checks are not sufficient. Each chart has a linked data table
  and a text summary; these are the accessibility contract.
- Known gaps and the manual audit record will be listed here once the
  accessibility pass is complete.
