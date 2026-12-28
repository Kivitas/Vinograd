// Unit tests for the pure viewer modules. Bundled by tools/build_viewer.mjs --test
// and run with `node --test build/viewer-unit.mjs`. tests/test_offline_features.py
// adds hostile-input cases for the layout and fragment parsers.
import { test } from "node:test";
import assert from "node:assert/strict";
import {
  clamp, formatFragment, lowerBound, parseFragment, parseLayout, parseTimeQuery, sortTableRows, upperBound,
} from "./format";
import {
  chooseLevel, levelName, nearestIndex, normalizeRun, rawEmbedded, runTimes, sortedUnique, tableSample,
} from "./data";

test("bounds", () => {
  const items = [1, 2, 2, 5];
  assert.equal(lowerBound(items, 2), 1);
  assert.equal(upperBound(items, 2), 3);
  assert.equal(lowerBound(items, 0), 0);
  assert.equal(upperBound(items, 9), 4);
  assert.equal(clamp(5, 0, 3), 3);
});

test("deep links round-trip and clamp", () => {
  const view = { start: 1, end: 20, cursor: 12.5, channels: ["altitude_m", "mach"] };
  const link = formatFragment(view);
  assert.equal(link, "#t0=1&t1=20&c=12.5&ch=altitude_m,mach");
  assert.deepEqual(parseFragment(link, ["altitude_m", "mach"], 0, 30), view);
  assert.deepEqual(parseFragment("#c=99", ["mach"], 0, 30), { cursor: 30 });
  assert.equal(parseFragment("", [], 0, 1), null);
  assert.equal(parseFragment("#c=nope", [], 0, 1), null);
  assert.deepEqual(parseFragment("#ch=mach,unknown", ["mach"], 0, 1), { channels: ["mach"] });
});

test("layouts parse and validate", () => {
  const layout = {
    format: "vinograd-layout", version: 1, channels: [{ key: "altitude_m", shown: true }],
    window: { start_s: 0, end_s: 10 }, speed_unit: "km/h", map: { track: true, events: false },
  };
  assert.deepEqual(parseLayout(JSON.stringify(layout)), { layout });
  const minimal = { format: "vinograd-layout", version: 1, channels: [], window: { start_s: 0, end_s: 0 } };
  assert.deepEqual(parseLayout(JSON.stringify(minimal)), { layout: minimal });
  const error = (value: unknown) => (parseLayout(typeof value === "string" ? value : JSON.stringify(value)) as any).error;
  assert.match(error("{"), /valid JSON/);
  assert.match(error({ ...minimal, version: 2 }), /Unsupported layout version 2/);
  assert.match(error({ ...minimal, channels: "x" }), /channel list/);
  assert.match(error({ ...minimal, speed_unit: "mph" }), /speed unit/);
  assert.match(error({ ...minimal, map: { track: true } }), /map settings/);
  assert.match(error({ ...minimal, extra: 1 }), /unknown fields/);
});

test("time search", () => {
  assert.equal(parseTimeQuery("t=12.5"), 12.5);
  assert.equal(parseTimeQuery(" T = -1 "), -1);
  assert.equal(parseTimeQuery("liftoff"), null);
});

test("table sort keeps missing values last", () => {
  const rows = [{ t: 2 }, { t: null }, { t: 1 }];
  assert.deepEqual(sortTableRows(rows, row => row.t, false).map(r => r.t), [1, 2, null]);
  assert.deepEqual(sortTableRows(rows, row => row.t, true).map(r => r.t), [2, 1, null]);
});

test("level selection grows with zoom", () => {
  const levels = [
    { method: "m4", bins: 2000 },
    { method: "m4", bins: 8000 },
    { method: "raw", bins: null },
  ];
  assert.equal(chooseLevel(levels, 0, 100, 0, 100, 1000), 0);
  assert.equal(chooseLevel(levels, 0, 100, 0, 20, 1000), 1);
  assert.equal(chooseLevel(levels, 0, 100, 0, 1, 1000), 2);
  assert.equal(chooseLevel(levels.slice(0, 2), 0, 100, 0, 1, 1000), 1);
  assert.equal(levelName(levels[0]), "M4 2000 columns");
  assert.equal(levelName(levels[2]), "raw samples");
});

test("raw levels share the timeline; reduced levels carry their own times", () => {
  const raw = normalizeRun({
    start_s: 0, timeline: { t: [0, 1, 3], sequences: [1, 2, 4], gaps: [2] },
    levels: [{ method: "raw", bins: null }],
    channels: [{ key: "a", levels: [{ v: [1, null, 2] }] }],
  });
  assert.equal(rawEmbedded(raw), true);
  assert.deepEqual(raw.channels[0].levels[0].t, [0, 1, 3]);
  assert.deepEqual([...raw.channels[0].levels[0].gaps], [2]);
  assert.deepEqual(runTimes(raw), [0, 1, 3]);
  const reduced = normalizeRun({
    start_s: 0, timeline: null, levels: [{ method: "m4", bins: 2000 }],
    channels: [
      { key: "a", levels: [{ t: [0, 2], v: [1, 3], gaps: [] }] },
      { key: "b", levels: [{ t: [1, 2], v: [5, 6], gaps: [1] }] },
    ],
  });
  assert.equal(rawEmbedded(reduced), false);
  assert.deepEqual(runTimes(reduced), [0, 1, 2]);
  assert.deepEqual(sortedUnique([[3, 1], [1, 2]]), [1, 2, 3]);
});

test("nearest index and table sampling", () => {
  assert.equal(nearestIndex([0, 1, 2, 3], 1.4), 1);
  assert.equal(nearestIndex([0, 1, 2, 3], 2.6), 3);
  assert.equal(nearestIndex([], 1), -1);
  const series = { t: Array.from({ length: 1000 }, (_, i) => i), v: Array.from({ length: 1000 }, (_, i) => i) };
  const rows = tableSample(series, 0, 1000, 100);
  assert.ok(rows.length <= 101);
  assert.equal(rows[0].t, 0);
  assert.equal(rows[rows.length - 1].t, 999);
  assert.deepEqual(tableSample(series, 10, 13, 100).map(row => row.t), [10, 11, 12]);
  assert.deepEqual(tableSample(series, 5, 5), []);
});
