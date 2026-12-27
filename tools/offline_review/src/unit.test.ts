// Unit tests for the pure viewer modules. Bundled by tools/build_viewer.mjs --test
// and run with `node --test build/viewer-unit.mjs`.
import { test } from "node:test";
import assert from "node:assert/strict";
import {
  buildDeepLink, clamp, lowerBound, makeLayout, parseDeepLink, parseLayout, sortTableRows, upperBound,
} from "./format";
import { chooseLevel, nearestIndex, rawEmbedded, seriesFor, tableSample } from "./data";

test("bounds", () => {
  const items = [1, 2, 2, 5];
  assert.equal(lowerBound(items, 2), 1);
  assert.equal(upperBound(items, 2), 3);
  assert.equal(lowerBound(items, 0), 0);
  assert.equal(upperBound(items, 9), 4);
  assert.equal(clamp(5, 0, 3), 3);
});

test("deep links round-trip", () => {
  const link = buildDeepLink(12.5, ["altitude_m", "mach"], 1, 20);
  const parsed = parseDeepLink(link);
  assert.equal(parsed.t, 12.5);
  assert.deepEqual(parsed.channels, ["altitude_m", "mach"]);
  assert.equal(parsed.start, 1);
  assert.equal(parsed.end, 20);
  assert.deepEqual(parseDeepLink(""), { t: null, channels: [], start: null, end: null });
  assert.equal(parseDeepLink("#t=nope").t, null);
});

test("layouts parse and validate", () => {
  const layout = makeLayout(["altitude_m"], 0, 10, "km/h", true, false);
  assert.deepEqual(parseLayout(JSON.stringify(layout)), layout);
  assert.throws(() => parseLayout("{"), /valid JSON/);
  assert.throws(() => parseLayout('{"version":2,"channels":[]}'), /version/);
  assert.throws(() => parseLayout('{"version":1,"channels":"x"}'), /channels/);
});

test("table sort is stable for numbers and strings", () => {
  const rows = [{ t: 2 }, { t: null }, { t: 1 }];
  assert.deepEqual(sortTableRows(rows, row => row.t, false).map(r => r.t), [1, 2, null]);
  assert.deepEqual(sortTableRows(rows, row => row.t, true).map(r => r.t), [2, 1, null]);
});

test("level selection grows with zoom", () => {
  const levels = [
    { columns: 1000, channels: {} },
    { columns: 4000, channels: {} },
    { columns: 16000, channels: {} },
  ];
  assert.equal(chooseLevel(levels, 1)!.columns, 1000);
  assert.equal(chooseLevel(levels, 0.2)!.columns, 4000);
  assert.equal(chooseLevel(levels, 0.01)!.columns, 16000);
  assert.equal(chooseLevel(undefined, 1), null);
});

test("series uses raw samples or reduced levels", () => {
  const raw = { raw_embedded: true, times: [0, 1], channels: [{ key: "a", samples: [1, 2] }] };
  assert.equal(rawEmbedded(raw as any), true);
  assert.deepEqual(seriesFor(raw as any, raw.channels[0], 1), { t: [0, 1], v: [1, 2] });
  const reduced = {
    raw_embedded: false,
    times: [],
    channels: [{ key: "a", samples: [] }],
    levels: [{ columns: 1000, channels: { a: { t: [0, 2], v: [1, null] } } }],
  };
  assert.equal(rawEmbedded(reduced as any), false);
  assert.deepEqual(seriesFor(reduced as any, reduced.channels[0], 1), { t: [0, 2], v: [1, null] });
  assert.deepEqual(seriesFor(reduced as any, { key: "missing" }, 1), { t: [], v: [] });
});

test("nearest index and table sampling", () => {
  assert.equal(nearestIndex([0, 1, 2, 3], 1.4), 1);
  assert.equal(nearestIndex([0, 1, 2, 3], 2.6), 3);
  assert.equal(nearestIndex([], 1), 0);
  const series = { t: Array.from({ length: 1000 }, (_, i) => i), v: Array.from({ length: 1000 }, (_, i) => i) };
  const rows = tableSample(series, 100);
  assert.ok(rows.length <= 101);
  assert.equal(rows[0].t, 0);
  assert.equal(rows[rows.length - 1].t, 999);
});
