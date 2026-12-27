/*! Third-party licenses: this page bundles no third-party runtime code.
 * Build tooling only: esbuild (MIT), https://esbuild.github.io/ (build time only).
 */
import {
  buildDeepLink, clamp, lowerBound, makeLayout, parseDeepLink, parseLayout, sortTableRows, upperBound,
} from "./format";
import { nearestIndex, rawEmbedded, reducedTimeline, seriesFor, tableSample } from "./data";

"use strict";

const $ = id => document.getElementById(id);
const recording = JSON.parse($("review-data").textContent);
const raw = rawEmbedded(recording);
const times = raw ? recording.times : (reducedTimeline(recording).length ? reducedTimeline(recording) : [0]);
const last = times.length - 1;
const gaps = raw && Array.isArray(recording.gaps) ? recording.gaps : times.map(() => false);
const events = recording.events;
const statuses = recording.status ?? [];
const colors = {
  text: "#b0c1bf", grid: "#354447", data: "#a7e8be", event: "#f3cf86",
  cursor: "#f4f7eb", track: "#8dcdf0", gap: "#5b4334", background: "#141d1f",
};
const numberFormats = new Map();
function format(value, digits = 3) {
  if (value == null) return "Unavailable";
  if (!numberFormats.has(digits)) {
    numberFormats.set(digits, new Intl.NumberFormat("en-US", { maximumFractionDigits: digits }));
  }
  return numberFormats.get(digits).format(value);
}
const elapsed = value => format(value, 6) + " s";
const set = (id, value) => { $(id).textContent = value; };
const element = (tag, text, css) => {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (css) node.className = css;
  return node;
};

const eventTime = event => event.time;
const allStart = times[0];
const allEnd = times[last];
const charts = [];
const state = { cursor: times[0], start: allStart, end: allEnd, playing: false };
let previousTick;
let chartLayoutDirty = true;
let selectedRow;
let statusRow;
let mapDrag;

function canvasContext(canvas) {
  const { width, height } = canvas.getBoundingClientRect();
  const scale = Math.min(window.devicePixelRatio || 1, 2);
  const pixelWidth = Math.max(1, Math.round(width * scale));
  const pixelHeight = Math.max(1, Math.round(height * scale));
  if (canvas.width !== pixelWidth || canvas.height !== pixelHeight) {
    canvas.width = pixelWidth;
    canvas.height = pixelHeight;
  }
  const context = canvas.getContext("2d");
  context.setTransform(scale, 0, 0, scale, 0, 0);
  context.clearRect(0, 0, width, height);
  context.font = "11px ui-monospace, monospace";
  return { context, width, height };
}

function closestIndex(target) {
  return nearestIndex(times, target);
}

function inTelemetryGap(target) {
  if (target < times[0] || target > times[last]) return true;
  const following = lowerBound(times, target);
  return times[following] !== target && Boolean(gaps[following]);
}

function displayedValue(channel, value) {
  if (value == null) return null;
  return channel.key === "vertical_speed_mps" && $("speed-unit").value === "km/h" ? value * 3.6 : value;
}

function displayName(channel) {
  return channel.key === "mach" ? "Mach" : channel.label;
}

function displayedUnit(channel) {
  if (channel.key === "vertical_speed_mps") return $("speed-unit").value;
  if (channel.key === "mach") return channel.unit || "ratio";
  return channel.unit || "";
}

function displayMeasurement(channel, value) {
  const unit = displayedUnit(channel);
  return value == null ? "Unavailable" : format(value, 6) + (unit ? " " + unit : "");
}

function setSelection(start, end) {
  state.start = start;
  state.end = end;
  state.cursor = clamp(state.cursor, start, end);
  $("start").value = start;
  $("end").value = end;
  $("timeline").min = start;
  $("timeline").max = end;
  set("export-options", "--start " + start + " --end " + end + " --speed-unit " + $("speed-unit").value);
  chartLayoutDirty = true;
  scheduleSave();
  refresh();
}

function setCursor(value, row) {
  setPlaying(false);
  if (value >= allStart && value <= allEnd && (value < state.start || value > state.end)) {
    state.cursor = value;
    setSelection(allStart, allEnd);
  }
  state.cursor = value;
  selectedRow?.removeAttribute("data-current");
  selectedRow?.querySelector("button").removeAttribute("aria-current");
  selectedRow = row;
  selectedRow?.setAttribute("data-current", "");
  selectedRow?.querySelector("button").setAttribute("aria-current", "time");
  refresh();
}

let frame = null;

function tick(now) {
  frame = null;
  if (!state.playing) return;
  const interval = previousTick == null ? 0 : (now - previousTick) / 1000;
  previousTick = now;
  state.cursor = Math.min(state.end, state.cursor + interval * Number($("rate").value));
  if (state.cursor === state.end) setPlaying(false);
  refresh();
  if (state.playing) frame = requestAnimationFrame(tick);
}

function setPlaying(value) {
  state.playing = value && state.end > state.start;
  $("play").textContent = state.playing ? "Pause" : "Play";
  previousTick = null;
  if (frame !== null) {
    cancelAnimationFrame(frame);
    frame = null;
  }
  if (state.playing) {
    if (state.cursor < state.start || state.cursor >= state.end) state.cursor = state.start;
    selectedRow?.removeAttribute("data-current");
    selectedRow?.querySelector("button").removeAttribute("aria-current");
    selectedRow = undefined;
    frame = requestAnimationFrame(tick);
  }
}

function step(direction) {
  const index = direction > 0 ? upperBound(times, state.cursor) : lowerBound(times, state.cursor) - 1;
  if (index >= 0 && index <= last && times[index] >= state.start && times[index] <= state.end) setCursor(times[index]);
}

function addObservationRows(container, observations, status = false) {
  const fragment = document.createDocumentFragment();
  const entries = [];
  for (const observation of observations) {
    const row = element("tr");
    const timeCell = element("td", null, "num");
    const marker = element("button", elapsed(observation.time));
    marker.type = "button";
    const name = status ? observation.source + " " + observation.status : observation.label;
    marker.setAttribute("aria-label", elapsed(observation.time) + ", " + name);
    if (observation.timestamp_us != null) marker.title = "Timestamp " + observation.timestamp_us + " µs";
    marker.addEventListener("click", () => setCursor(observation.time, row));
    timeCell.append(marker);
    row.append(timeCell);
    const cells = status ? [observation.source, observation.status, observation.note || "—"] : [observation.label];
    for (const value of cells) row.append(element("td", value));
    fragment.append(row);
    entries.push(row);
  }
  container.append(fragment);
  return entries;
}

function zoomToCursor() {
  const span = allEnd - allStart;
  if (span <= 0) return;
  const half = (state.end - state.start) / 4 || span / 20;
  const center = clamp(state.cursor, allStart, allEnd);
  setPlaying(false);
  setSelection(Math.max(allStart, center - half), Math.min(allEnd, center + half));
}

function currentChannels() {
  return charts.filter(chart => chart.option.checked).map(chart => chart.channel.key);
}

function renderChartTable(chart, first, lastIndex) {
  const series = chart.series ?? { t: [], v: [] };
  const begin = Math.max(0, first ?? 0);
  const finish = Math.min(series.t.length, lastIndex ?? series.t.length);
  const visible = { t: series.t.slice(begin, finish), v: series.v.slice(begin, finish) };
  const rows = tableSample(visible, 250).map(row => ({ t: row.t, v: displayedValue(chart.channel, row.v) }));
  const sorted = sortTableRows(rows, row => chart.sort.column === "t" ? row.t : row.v, chart.sort.descending);
  const fragment = document.createDocumentFragment();
  for (const row of sorted) {
    const tr = element("tr");
    tr.append(element("td", elapsed(row.t), "num"), element("td", displayMeasurement(chart.channel, row.v), "num"));
    fragment.append(tr);
  }
  chart.tbody.replaceChildren(fragment);
  const stateFor = column => chart.sort.column === column ? (chart.sort.descending ? "descending" : "ascending") : "none";
  chart.timeHeader.setAttribute("aria-sort", stateFor("t"));
  chart.valueHeader.setAttribute("aria-sort", stateFor("v"));
}

const defaultChannels = new Set([
  "altitude_m", "vertical_speed_mps", "ground_speed_mps", "airspeed_mps", "mach",
  "pitch_deg", "roll_deg", "yaw_deg", "heading_deg", "thrust_n", "mass_kg", "fuel_mass_kg",
]);
const useNamedDefaults = recording.channels.some(channel => defaultChannels.has(channel.key));

for (const channel of recording.channels) {
  const label = element("label");
  const option = element("input");
  option.type = "checkbox";
  option.defaultChecked = !useNamedDefaults || defaultChannels.has(channel.key);
  const channelLabel = channel.key === "mach" ? "Mach" : channel.label;
  label.append(option, document.createTextNode(channelLabel));
  $("channel-picker").append(label);
  const card = element("article", null, "chart");
  const heading = element("div", null, "chart-header");
  const title = element("h3", channelLabel);
  const selected = element("output", null, "mono");
  selected.setAttribute("aria-label", channelLabel + " at nearest sample");
  selected.setAttribute("aria-live", "off");
  heading.append(title, selected);
  const summaryId = "chart-summary-" + channel.key;
  const canvas = element("canvas", null, "plot");
  canvas.setAttribute("role", "img");
  canvas.setAttribute("aria-label", channelLabel + " time plot. Recorded values are listed in the summary and data table.");
  canvas.setAttribute("aria-describedby", summaryId);
  canvas.tabIndex = 0;
  canvas.addEventListener("keydown", event => {
    if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
      event.preventDefault();
      step(event.key === "ArrowRight" ? 1 : -1);
    } else if (event.key === "+" || event.key === "=") {
      event.preventDefault();
      zoomToCursor();
    }
  });
  canvas.addEventListener("click", event => {
    const { left, width } = canvas.getBoundingClientRect();
    const ratio = clamp((event.clientX - left - 53) / Math.max(1, width - 66), 0, 1);
    setCursor(state.start + ratio * (state.end - state.start));
  });
  const meta = element("p", null, "plot-meta");
  const row = element("tr");
  const readout = element("td", null, "num");
  const nameCell = element("th", channelLabel);
  nameCell.scope = "row";
  row.append(nameCell, element("td", channel.key, "num"), readout);
  $("sample-rows").append(row);
  const summary = element("p", null, "chart-summary");
  summary.id = summaryId;
  const details = element("details");
  details.append(element("summary", "Data table for " + channelLabel));
  const tableWrap = element("div", null, "table-scroll");
  tableWrap.tabIndex = 0;
  tableWrap.setAttribute("role", "region");
  tableWrap.setAttribute("aria-label", "Data table for " + channelLabel);
  const table = element("table");
  const tableCaption = element("caption", channelLabel + " values in the current window, at most 250 rows. Sort by column header.");
  table.append(tableCaption);
  const thead = element("thead");
  const headerRow = element("tr");
  const timeHeader = element("th"); timeHeader.scope = "col";
  const timeSort = element("button", "Elapsed"); timeSort.type = "button"; timeSort.setAttribute("aria-label", "Sort by elapsed time");
  timeHeader.append(timeSort);
  const valueHeader = element("th"); valueHeader.scope = "col";
  const valueSort = element("button", "Value"); valueSort.type = "button"; valueSort.setAttribute("aria-label", "Sort by value");
  valueHeader.append(valueSort);
  headerRow.append(timeHeader, valueHeader);
  thead.append(headerRow);
  table.append(thead);
  const tbody = element("tbody");
  table.append(tbody);
  tableWrap.append(table);
  details.append(tableWrap);
  card.append(heading, canvas, summary, meta, details);
  $("chart-list").append(card);
  const chart = {
    channel, option, card, canvas, selected, meta, summary, readout, base: null, series: null, range: null,
    tbody, timeHeader, valueHeader, timeSort, valueSort,
    sort: { column: "t", descending: false },
  };
  charts.push(chart);
  for (const [button, column] of [[timeSort, "t"], [valueSort, "v"]]) {
    button.addEventListener("click", () => {
      chart.sort.descending = chart.sort.column === column ? !chart.sort.descending : false;
      chart.sort.column = column;
      if (chart.series) renderChartTable(chart, chart.range?.[0], chart.range?.[1]);
    });
  }
  option.addEventListener("change", () => {
    chartLayoutDirty = true;
    scheduleSave();
    refresh();
  });
}

function updateSummary(chart, from, to) {
  const { channel } = chart;
  const series = chart.series;
  let lowest = Infinity;
  let highest = -Infinity;
  let minimumAt;
  let maximumAt;
  let valid = 0;
  let total = 0;
  for (let index = from; index < to; index++) {
    const value = displayedValue(channel, series.v[index]);
    if (value === null || !Number.isFinite(value)) continue;
    if (value < lowest) {
      lowest = value;
      minimumAt = series.t[index];
    }
    if (value > highest) {
      highest = value;
      maximumAt = series.t[index];
    }
    valid++;
    total += value;
  }
  const missing = Math.max(0, to - from - valid);
  const limits = valid > 0
    ? " · Low " + displayMeasurement(channel, lowest) + " at " + elapsed(minimumAt)
      + " · High " + displayMeasurement(channel, highest) + " at " + elapsed(maximumAt)
    : " · Unavailable in this window";
  chart.meta.textContent = channel.key + " · " + valid + " valid · " + missing + " missing" + limits;
  const fullRange = state.start === allStart && state.end === allEnd;
  const recorded = recording.summary?.[channel.key];
  if (fullRange && recorded && recorded.valid > 0) {
    chart.summary.textContent = displayName(channel) + " summary from recorded samples: minimum "
      + displayMeasurement(channel, recorded.min) + " at " + elapsed(recorded.min_time_s) + ", maximum "
      + displayMeasurement(channel, recorded.max) + " at " + elapsed(recorded.max_time_s) + ", mean "
      + displayMeasurement(channel, recorded.mean) + "; " + recorded.valid + " valid and "
      + recorded.missing + " missing samples.";
  } else if (valid > 0) {
    chart.summary.textContent = displayName(channel) + " in this window: minimum " + displayMeasurement(channel, lowest)
      + " at " + elapsed(minimumAt) + ", maximum " + displayMeasurement(channel, highest) + " at " + elapsed(maximumAt)
      + ", mean " + displayMeasurement(channel, total / valid) + "; " + valid + " valid and " + missing + " missing points.";
  } else {
    chart.summary.textContent = displayName(channel) + ": no valid recorded values in this window.";
  }
  if (valid === 0) return [0, 1];
  if (channel.key === "vertical_speed_mps") {
    lowest = Math.min(lowest, 0);
    highest = Math.max(highest, 0);
  }
  if (lowest === highest) {
    const margin = Math.max(1e-4, Math.abs(lowest) * .1);
    return [lowest - margin, highest + margin];
  }
  return [lowest, highest];
}

const wrappedChannels = new Set(["heading_deg", "yaw_deg", "roll_deg"]);

function tracePath(context, channel, x, y, from, to, series) {
  // Keep the first, minimum, maximum, and last plotted samples in each pixel column.
  const wrapped = wrappedChannels.has(channel.key);
  let connected = false;
  let projected = null;
  let bucket;
  let previous;

  function commitBucket() {
    if (!bucket) return;
    const points = [...new Set([bucket.first, bucket.min, bucket.max, bucket.last])].sort((a, b) => a.index - b.index);
    for (const point of points) {
      if (connected) context.lineTo(point.x, point.y);
      else context.moveTo(point.x, point.y);
      connected = true;
    }
    // A single isolated sample otherwise generates no visible path.
    if (points.length === 1) {
      const point = points[0];
      context.lineTo(point.x + .5, point.y);
    }
    bucket = null;
  }

  context.beginPath();
  for (let index = from; index < to; index++) {
    const value = displayedValue(channel, series.v[index]);
    if ((raw && gaps[index]) || value === null || (wrapped && previous != null && Math.abs(previous - value) > 180)) {
      commitBucket();
      connected = false;
      projected = null;
    }
    previous = value;
    if (value === null) continue;
    const point = { index, x: x(series.t[index]), y: y(value) };
    const column = Math.round(point.x);
    if (column !== projected) {
      commitBucket();
      projected = column;
    }
    if (bucket) {
      if (point.y < bucket.min.y) bucket.min = point;
      if (point.y > bucket.max.y) bucket.max = point;
      bucket.last = point;
    } else {
      bucket = { first: point, min: point, max: point, last: point };
    }
  }
  commitBucket();
  context.strokeStyle = colors.data;
  context.lineWidth = 1.6;
  context.lineCap = "round";
  context.stroke();
  context.lineWidth = 1;
}

function chartSeries(chart) {
  const span = allEnd - allStart;
  const fraction = span > 0 ? (state.end - state.start) / span : 1;
  return seriesFor(recording, chart.channel, fraction);
}

function buildChart(chart, from, to) {
  const { width, height } = chart.canvas.getBoundingClientRect();
  const base = chart.base ?? document.createElement("canvas");
  base.width = Math.max(1, Math.round(width));
  base.height = Math.max(1, Math.round(height));
  chart.base = base;
  const context = base.getContext("2d");
  context.font = "11px ui-monospace, monospace";
  const left = 53;
  const top = 10;
  const bottom = height - 19;
  const right = width - 13;
  const length = state.end - state.start;
  const x = time => length ? left + (time - state.start) / length * (right - left) : (left + right) / 2;
  chart.x = x;
  const series = chartSeries(chart);
  chart.series = series;
  let first = 0;
  let lastIndex = series.t.length;
  if (!raw) {
    first = lowerBound(series.t, state.start);
    lastIndex = upperBound(series.t, state.end);
    if (first > 0) first -= 1;
    if (lastIndex < series.t.length) lastIndex += 1;
  }
  chart.range = [first, lastIndex];
  const [lowest, highest] = updateSummary(chart, first, lastIndex);
  const y = value => bottom - (value - lowest) / (highest - lowest) * (bottom - top);
  const yTicks = [lowest, highest];
  if (chart.channel.key === "vertical_speed_mps" && lowest < 0 && highest > 0) yTicks.push(0);
  context.lineWidth = 1;
  for (const tick of yTicks) {
    const position = y(tick);
    context.strokeStyle = colors.grid;
    context.beginPath();
    context.moveTo(left, position);
    context.lineTo(right, position);
    context.stroke();
    context.fillStyle = colors.text;
    context.textAlign = "right";
    context.fillText(format(tick, 2), left - 5, position + 4, left - 7);
  }
  context.fillStyle = colors.text;
  context.textAlign = "left";
  context.fillText(elapsed(state.start), left, height - 3, (right - left) / 2);
  context.textAlign = "right";
  if (length) context.fillText(elapsed(state.end), right, height - 3, (right - left) / 2);
  if (raw) {
    for (let index = Math.max(from, 1); index <= Math.min(to, last); index++) {
      if (gaps[index]) {
        const begin = Math.max(left, x(times[index - 1]));
        const end = Math.min(right, x(times[index]));
        context.fillStyle = colors.gap;
        if (end > begin) context.fillRect(begin, top, end - begin, bottom - top);
      }
    }
  }
  tracePath(context, chart.channel, x, y, first, lastIndex, series);
  chart.y = y;
  renderChartTable(chart, first, lastIndex);
}

function drawCharts(index) {
  const from = raw ? lowerBound(times, state.start) : 0;
  const to = raw ? upperBound(times, state.end) : 0;
  let count = 0;
  for (const chart of charts) {
    const { canvas, channel, card, option, selected, readout } = chart;
    const visible = option.checked;
    card.hidden = !visible;
    if (chartLayoutDirty || !chart.base) buildChart(chart, from, to);
    const series = chart.series ?? { t: [], v: [] };
    const sampleIndex = raw ? index : nearestIndex(series.t, state.cursor);
    const value = series.v[sampleIndex];
    if (chart.sampleIndex !== sampleIndex || chart.sampleCursor !== state.cursor) {
      readout.textContent = value == null ? "Unavailable" : String(value) + (channel.unit ? " " + channel.unit : "");
      chart.sampleIndex = sampleIndex;
      chart.sampleCursor = state.cursor;
    }
    if (!visible) continue;
    count++;
    const measurement = displayMeasurement(channel, displayedValue(channel, value));
    if (selected.textContent !== measurement) selected.textContent = measurement;
    const { context, width, height } = canvasContext(canvas);
    context.drawImage(chart.base, 0, 0, width, height);
    if (state.cursor < state.start || state.cursor > state.end) continue;
    const cursor = chart.x(state.cursor);
    context.beginPath();
    context.strokeStyle = colors.cursor;
    context.moveTo(cursor, 7);
    context.lineTo(cursor, height - 19);
    context.stroke();
    const sampleTime = series.t[sampleIndex];
    if (sampleTime != null && Math.abs(sampleTime - state.cursor) < 1e-6 && value !== null) {
      context.beginPath();
      context.fillStyle = colors.data;
      context.arc(cursor, chart.y(displayedValue(channel, value)), 3, 0, 2 * Math.PI);
      context.fill();
    }
  }
  $("no-charts").hidden = count > 0;
  chartLayoutDirty = false;
}

function drawPhaseStrip() {
  const { context, width, height } = canvasContext($("phase-strip"));
  const length = state.end - state.start;
  const x = time => length ? clamp((time - state.start) / length, 0, 1) * width : width / 2;
  const from = lowerBound(times, state.start);
  const to = upperBound(times, state.end);
  context.fillStyle = colors.gap;
  for (let index = Math.max(from, 1); index <= Math.min(to, last); index++) {
    if (gaps[index]) context.fillRect(x(times[index - 1]), 7, x(times[index]) - x(times[index - 1]), height - 7);
  }
  context.fillStyle = colors.event;
  for (let index = lowerBound(events, state.start, eventTime); index < events.length && events[index].time <= state.end; index++) {
    context.fillRect(Math.min(width - 2, x(events[index].time)), 3, 2, height - 6);
  }
}

function longitudeNear(value, reference) {
  return value + 360 * Math.round((reference - value) / 360);
}

const trackSegments = [];
let relativeLongitude;
let south = Infinity;
let north = -Infinity;
let west = Infinity;
let east = -Infinity;
for (const layer of recording.track ?? []) {
  for (const points of layer.segments) {
    if (!points.length) continue;
    const segment = [];
    for (const point of points) {
      const longitude = longitudeNear(point.lon, relativeLongitude ?? point.lon);
      relativeLongitude = longitude;
      west = Math.min(longitude, west);
      east = Math.max(longitude, east);
      south = Math.min(point.lat, south);
      north = Math.max(point.lat, north);
      segment.push({ ...point, longitude });
    }
    trackSegments.push(segment);
  }
}
const hasTrack = trackSegments.length > 0;
const trackLatitude = hasTrack ? (south + north) / 2 : 0;
const trackLongitude = hasTrack ? (west + east) / 2 : 0;
const longitudeScale = Math.max(.01, Math.cos(trackLatitude * Math.PI / 180));
const mapState = { lat: trackLatitude, lon: trackLongitude, zoom: 1 };
const mapCanvas = $("map");
const mapBase = document.createElement("canvas");
let mapLayoutDirty = true;
let mapTransform;

function findTrackPoint(time) {
  let closest;
  for (const points of trackSegments) {
    if (time < points[0].time || time > points.at(-1).time) continue;
    const index = lowerBound(points, time, eventTime);
    let candidate = points[index];
    if (index > 0 && time - points[index - 1].time <= candidate.time - time) candidate = points[index - 1];
    if (!closest || Math.abs(candidate.time - time) < Math.abs(closest.time - time)) closest = candidate;
  }
  return closest;
}

const mapEvents = events.map(event => {
  const point = findTrackPoint(event.time);
  return point?.time === event.time ? point : null;
});

function dot(context, x, y, size, fill) {
  context.beginPath();
  context.arc(x, y, size, 0, 2 * Math.PI);
  context.fillStyle = fill;
  context.fill();
}

function resetMap() {
  mapState.lat = trackLatitude;
  mapState.lon = trackLongitude;
  mapState.zoom = 1;
  mapLayoutDirty = true;
}

function plotMap(width, height) {
  mapBase.width = Math.max(1, Math.round(width));
  mapBase.height = Math.max(1, Math.round(height));
  const context = mapBase.getContext("2d");
  context.font = "11px ui-monospace, monospace";
  context.fillStyle = colors.background;
  context.fillRect(0, 0, width, height);
  const horizontal = Math.max(.0002, (east - west) * longitudeScale);
  const vertical = Math.max(.0002, north - south);
  const scale = Math.min(
    Math.max(1, width - 65) / horizontal,
    Math.max(1, height - 60) / vertical,
  ) * mapState.zoom;
  const x = longitude => width / 2 + (longitude - mapState.lon) * scale * longitudeScale;
  const y = latitude => height / 2 - (latitude - mapState.lat) * scale;
  mapTransform = { x, y, scale };
  context.fillStyle = colors.text;
  context.strokeStyle = colors.grid;
  context.lineWidth = 1;
  context.beginPath();
  for (let column = 1; column < 6; column++) {
    const px = width * column / 6;
    context.moveTo(px, 0);
    context.lineTo(px, height);
    const label = longitudeNear(mapState.lon + (px - width / 2) / (scale * longitudeScale), 0);
    context.fillText(format(label, 5) + "°", px + 3, 13, Math.max(12, width / 6 - 5));
  }
  for (let row = 1; row < 5; row++) {
    const px = height * row / 5;
    context.moveTo(0, px);
    context.lineTo(width, px);
    context.fillText(format(mapState.lat - (px - height / 2) / scale, 5) + "°", 4, px - 4);
  }
  context.stroke();

  if ($("show-track").checked) {
    context.strokeStyle = colors.track;
    context.lineWidth = 2;
    for (const segment of trackSegments) {
      let previousX;
      let previousY;
      context.beginPath();
      for (const [index, point] of segment.entries()) {
        const px = x(point.longitude);
        const py = y(point.lat);
        if (index === 0) context.moveTo(px, py);
        else if (index === segment.length - 1 || Math.abs(px - previousX) + Math.abs(py - previousY) >= .8) context.lineTo(px, py);
        else continue;
        previousX = px;
        previousY = py;
      }
      context.stroke();
      if (segment.length === 1) dot(context, previousX, previousY, 2, colors.track);
    }
    const first = trackSegments[0][0];
    const final = trackSegments.at(-1).at(-1);
    for (const [point, label, offset] of [[first, "Start", -7], [final, "End", 14]]) {
      const px = x(point.longitude);
      const py = y(point.lat);
      dot(context, px, py, 3, colors.track);
      context.fillStyle = colors.track;
      context.fillText(label, px + 6, py + offset);
    }
  }
  if ($("show-events").checked) {
    for (const point of mapEvents) {
      if (!point) continue;
      const px = x(point.longitude);
      const py = y(point.lat);
      context.fillStyle = colors.event;
      context.beginPath();
      context.moveTo(px, py - 5);
      context.lineTo(px + 5, py);
      context.lineTo(px, py + 5);
      context.lineTo(px - 5, py);
      context.fill();
    }
  }

  const wantedKilometers = 70 / scale * 111.2;
  const magnitude = 10 ** Math.floor(Math.log10(wantedKilometers));
  const steps = wantedKilometers / magnitude;
  const kilometers = (steps >= 5 ? 5 : steps >= 2 ? 2 : 1) * magnitude;
  const length = kilometers / 111.2 * scale;
  context.strokeStyle = colors.text;
  context.fillStyle = colors.text;
  context.lineWidth = 2;
  context.beginPath();
  context.moveTo(10, height - 10);
  context.lineTo(10 + length, height - 10);
  context.stroke();
  const lengthLabel = kilometers < 1 ? format(kilometers * 1000, 3) + " m" : format(kilometers, 3) + " km";
  context.fillText("~" + lengthLabel, 10, height - 16);
  mapLayoutDirty = false;
}

function drawMap() {
  if (!hasTrack) return;
  const { context, width, height } = canvasContext(mapCanvas);
  if (mapLayoutDirty || !mapTransform) plotMap(width, height);
  context.drawImage(mapBase, 0, 0, width, height);
  const point = findTrackPoint(state.cursor);
  if (point) {
    const px = mapTransform.x(point.longitude);
    const py = mapTransform.y(point.lat);
    dot(context, px, py, 7, colors.background);
    dot(context, px, py, 4, colors.data);
  }
  const position = point
    ? elapsed(point.time) + " · " + format(point.lat, 6) + "° lat, " + format(point.lon, 6) + "° lon"
      + " · Altitude " + (point.alt == null ? "unavailable" : format(point.alt, 2) + " m (reference unspecified)")
    : "No track point is available in this interval.";
  const attribution = recording.track_attribution ? " · " + recording.track_attribution : "";
  set("map-sample", position + attribution);
}

function refresh() {
  const index = closestIndex(state.cursor);
  const time = times[index];
  const delta = time - state.cursor;
  const origin = recording.timestamps_us?.[index];
  const sequence = recording.sequences?.[index];
  const gap = inTelemetryGap(state.cursor);
  const timeLabel = delta ? "Nearest sample " + elapsed(time) + " (offset " + elapsed(delta) + ")" : "Recorded sample";
  const outside = state.cursor < state.start || state.cursor > state.end;
  const sampleLabel = timeLabel + (sequence == null ? "" : " · Sequence " + sequence)
    + (outside ? " · Cursor outside report window" : "") + (gap ? " · Telemetry gap" : "");
  $("timeline").value = state.cursor;
  $("timeline").setAttribute("aria-valuetext", elapsed(clamp(state.cursor, state.start, state.end)));
  set("selected-time", elapsed(state.cursor));
  set("sample-time", sampleLabel);
  set("table-time", sampleLabel + (origin == null ? "" : " · Timestamp " + origin + " µs"));
  const previous = lowerBound(times, state.cursor) - 1;
  const next = upperBound(times, state.cursor);
  $("prev").disabled = previous < 0 || times[previous] < state.start;
  $("next").disabled = next > last || times[next] > state.end;

  statusRow?.removeAttribute("data-current");
  const statusIndex = upperBound(statuses, state.cursor, eventTime) - 1;
  const observation = statuses[statusIndex];
  statusRow = statusRows[statusIndex];
  statusRow?.setAttribute("data-current", "");
  if (!observation) {
    set("latest-status", recording.status == null ? "No synthetic status fixture is available." :
      "No status observation has been recorded at this point.");
  } else {
    set("latest-status", observation.source + " · " + observation.status + " at " + elapsed(observation.time)
      + " · " + elapsed(state.cursor - observation.time) + " earlier");
  }
  if (chartLayoutDirty) drawPhaseStrip();
  drawCharts(index);
  drawMap();
  if (!state.playing) updateLink();
}

function pan(dx, dy) {
  if (!mapTransform) return;
  mapState.lon += dx / (mapTransform.scale * longitudeScale);
  mapState.lat = clamp(mapState.lat + dy / mapTransform.scale, -90, 90);
  mapLayoutDirty = true;
  drawMap();
}

function scaleMap(factor) {
  mapState.zoom = clamp(mapState.zoom * factor, .2, 64);
  mapLayoutDirty = true;
  drawMap();
}

for (const [id, dx, dy] of [["pan-left", -44, 0], ["pan-right", 44, 0], ["pan-up", 0, 44], ["pan-down", 0, -44]]) {
  $(id).addEventListener("click", () => pan(dx, dy));
}
$("map-in").addEventListener("click", () => scaleMap(1.4));
$("map-out").addEventListener("click", () => scaleMap(1 / 1.4));
$("map-reset").addEventListener("click", () => {
  resetMap();
  drawMap();
});
for (const id of ["show-track", "show-events"]) {
  $(id).addEventListener("change", () => {
    mapLayoutDirty = true;
    scheduleSave();
    drawMap();
  });
}
mapCanvas.addEventListener("pointerdown", event => {
  if (event.button !== 0) return;
  mapCanvas.setPointerCapture(event.pointerId);
  mapDrag = { x: event.clientX, y: event.clientY };
});
mapCanvas.addEventListener("pointermove", event => {
  if (!mapDrag) return;
  pan(mapDrag.x - event.clientX, event.clientY - mapDrag.y);
  mapDrag = { x: event.clientX, y: event.clientY };
});
for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
  mapCanvas.addEventListener(type, () => { mapDrag = null; });
}

const gapCount = gaps.filter(Boolean).length;
set("review-title", recording.title);
document.title = recording.title + " / Vinograd";
set("bundle-version", recording.bundle_version ?? "Legacy CSV");
set("schema-version", recording.telemetry_schema ?? "Unspecified");
set("recording-info", times.length + " samples · " + elapsed(times[last] - times[0]) + " · " + gapCount
  + (gapCount === 1 ? " marked gap" : " marked gaps"));
$("notice").hidden = recording.warnings.length === 0;
set("warning-summary", "Import warnings (" + recording.warnings.length + ")");
for (const warning of recording.warnings) $("warnings").append(element("li", warning));
if (recording.provenance) {
  const provenance = element("p", recording.provenance, "muted subsection");
  document.querySelector("header").append(provenance);
}
if (recording.artifacts) {
  const metadata = document.querySelector("header dl");
  for (const [artifact, status] of Object.entries(recording.artifacts)) {
    const field = element("div");
    field.append(element("dt", artifact + " artifact"), element("dd", status));
    metadata.append(field);
  }
}
const unavailable = [
  ["ground_speed_mps", "ground speed"], ["airspeed_mps", "airspeed"], ["fuel_mass_kg", "fuel quantity"],
].filter(([key]) => !recording.channels.some(channel => channel.key === key && (
  channel.samples.length ? channel.samples.some(value => value != null) : Boolean(recording.levels?.[0]?.channels?.[key]))));
if (unavailable.length) {
  set("unavailable-fields", "Unavailable in this recording: " + unavailable.map(([, label]) => label).join(", ") + ".");
  $("unavailable-fields").hidden = false;
}

addObservationRows($("event-rows"), events);
$("event-list").hidden = events.length === 0;
$("no-events").hidden = events.length > 0;
set("event-caption", events.length + (events.length === 1 ? " recorded event" : " recorded events"));
const statusRows = addObservationRows($("status-rows"), statuses, true);
$("status-list").hidden = statuses.length === 0;
set("status-caption", statuses.length + (statuses.length === 1 ? " valid synthetic observation" : " valid synthetic observations"));
$("no-track").hidden = hasTrack;
$("map-view").hidden = !hasTrack;
$("timeline").addEventListener("input", event => setCursor(Number(event.target.value)));
$("prev").addEventListener("click", () => step(-1));
$("next").addEventListener("click", () => step(1));
$("play").addEventListener("click", () => setPlaying(!state.playing));
$("play").disabled = allStart === allEnd;
$("speed-unit").addEventListener("change", () => {
  scheduleSave();
  setSelection(state.start, state.end);
});
$("zoom-event").addEventListener("click", () => {
  const span = (allEnd - allStart) / 10;
  const center = clamp(state.cursor, allStart, allEnd);
  setSelection(Math.max(allStart, center - span), Math.min(allEnd, center + span));
});
$("window").addEventListener("submit", event => {
  event.preventDefault();
  const start = $("start").valueAsNumber;
  const end = $("end").valueAsNumber;
  if (!Number.isFinite(start) || !Number.isFinite(end) || start > end || start < allStart || end > allEnd) {
    set("window-error", "Choose an ordered window within " + elapsed(allStart) + " and " + elapsed(allEnd) + ".");
    return;
  }
  set("window-error", "");
  setPlaying(false);
  setSelection(start, end);
});
$("reset").addEventListener("click", () => {
  setPlaying(false);
  $("rate").value = "1";
  $("speed-unit").value = "m/s";
  $("show-track").checked = true;
  $("show-events").checked = true;
  for (const chart of charts) chart.option.checked = chart.option.defaultChecked;
  set("window-error", "");
  resetMap();
  setCursor(times[0]);
  setSelection(allStart, allEnd);
  scheduleSave();
});

// ---- Integrity banner and data-quality panel ----
const integrity = recording.integrity ?? { status: "unverified", message: "Bundle integrity was not checked.", files: [] };
const banner = $("integrity-banner");
if (integrity.status === "verified") {
  banner.className = "banner ok";
  banner.textContent = "Integrity verified: " + (integrity.message || "All listed files match their checksums.");
} else if (integrity.status === "mismatch") {
  banner.className = "banner warn";
  banner.textContent = "Integrity mismatch: " + (integrity.message || "A listed file does not match its checksum.")
    + " Treat these values as untrusted and get the original bundle again.";
} else {
  banner.className = "banner warn";
  banner.textContent = "Unverified bundle: " + (integrity.message || "No checksums were supplied.")
    + " Values are shown as recorded, with no checksum confirmation.";
}

function qualityItem(label, detail, time) {
  const item = element("li");
  item.append(element("span", label + (detail ? ": " + detail : "")));
  if (time != null) {
    const button = element("button", "Jump to " + elapsed(time));
    button.type = "button";
    button.addEventListener("click", () => setCursor(time));
    item.append(button);
  }
  return item;
}

const qualityList = $("quality-list");
const firstGapIndex = gaps.findIndex(Boolean);
qualityList.append(qualityItem("Marked telemetry gaps", String(gapCount),
  firstGapIndex < 0 ? null : times[Math.max(0, firstGapIndex - 1)]));
if (raw && Array.isArray(recording.sequences)) {
  let discontinuities = 0;
  for (let index = 1; index < recording.sequences.length; index++) {
    const before = recording.sequences[index - 1];
    const value = recording.sequences[index];
    if (before != null && value != null && value !== before + 1) discontinuities++;
  }
  qualityList.append(qualityItem("Sequence discontinuities", String(discontinuities)));
} else {
  qualityList.append(qualityItem("Sequence discontinuities", "not embedded on this page"));
}
qualityList.append(qualityItem("Duplicate timestamp warnings",
  String(recording.warnings.filter(warning => /duplicat/i.test(warning)).length)));
qualityList.append(qualityItem("Other import warnings",
  String(recording.warnings.filter(warning => /invalid|non-finite|missing|unsorted|rejected|removed|stripped/i.test(warning)).length)));
for (const [artifact, artifactStatus] of Object.entries(recording.artifacts ?? {})) {
  qualityList.append(qualityItem(artifact + " artifact", String(artifactStatus)));
}
for (const file of integrity.files ?? []) {
  const detail = file.status === "mismatch" && file.expected && file.actual
    ? "mismatch (expected " + String(file.expected).slice(0, 12) + "…, actual " + String(file.actual).slice(0, 12) + "…)"
    : String(file.status);
  qualityList.append(qualityItem("Checksum " + file.path, detail));
}
set("quality-summary", "Integrity status: " + integrity.status + ". "
  + (raw ? "Raw samples are embedded in this page."
    : "This page embeds reduced traces; raw samples are not included. Summary figures come from the recorded samples.")
  + " " + recording.warnings.length + " import warning(s), " + gapCount + " marked gap(s), "
  + events.length + " recorded event(s).");

// ---- Layouts, saved state and deep links ----
const storageKey = "vinograd.layout.v1:" + (recording.title ?? "review");
let storageOk = true;
let saveTimer;

function snapshotLayout() {
  const full = state.start === allStart && state.end === allEnd;
  return makeLayout(currentChannels(), full ? null : state.start, full ? null : state.end,
    $("speed-unit").value, $("show-track").checked, $("show-events").checked);
}

function saveLayout() {
  if (!storageOk) return;
  try {
    localStorage.setItem(storageKey, JSON.stringify(snapshotLayout()));
  } catch {
    storageOk = false;
    set("layout-status", "Layout will not be remembered in this browser; export it instead.");
  }
}

function scheduleSave() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(saveLayout, 250);
}

function applyLayout(layout, source) {
  const known = new Set(charts.map(chart => chart.channel.key));
  const missing = layout.channels.filter(key => !known.has(key));
  for (const chart of charts) chart.option.checked = layout.channels.includes(chart.channel.key);
  if (["m/s", "km/h"].includes(layout.speedUnit)) $("speed-unit").value = layout.speedUnit;
  $("show-track").checked = layout.map.track;
  $("show-events").checked = layout.map.events;
  let start = allStart;
  let end = allEnd;
  let windowNote = "";
  if (layout.start != null && layout.end != null && layout.start >= allStart && layout.end <= allEnd && layout.start <= layout.end) {
    start = layout.start;
    end = layout.end;
  } else if (layout.start != null || layout.end != null) {
    windowNote = " Window is outside this recording; showing the full range.";
  }
  setPlaying(false);
  mapLayoutDirty = true;
  chartLayoutDirty = true;
  setSelection(start, end);
  if (missing.length) set("layout-status", "Layout: channels not in this recording: " + missing.join(", ") + ". " + windowNote);
  else set("layout-status", "Layout applied from " + (source || "export") + "." + windowNote);
  return missing;
}

function exportLayout() {
  const blob = new Blob([JSON.stringify(snapshotLayout(), null, 2) + "\n"], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = "vinograd-layout.json";
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  set("layout-status", "Layout exported as vinograd-layout.json.");
}

async function importLayoutFile(file) {
  if (!file) return;
  if (file.size > 1_000_000) {
    set("layout-status", "Layout file is too large (limit 1 MB).");
    return;
  }
  try {
    const layout = parseLayout(await file.text());
    applyLayout(layout, "file " + file.name);
    saveLayout();
  } catch (error) {
    set("layout-status", "Could not import layout: " + (error instanceof Error ? error.message : String(error)));
  }
}

$("layout-export").addEventListener("click", exportLayout);
$("layout-import").addEventListener("click", () => $("layout-file").click());
$("layout-file").addEventListener("change", event => {
  importLayoutFile(event.target.files[0]);
  event.target.value = "";
});
document.addEventListener("dragover", event => event.preventDefault());
document.addEventListener("drop", event => {
  event.preventDefault();
  importLayoutFile(event.dataTransfer?.files?.[0]);
});

let lastLink = "";
function updateLink() {
  try {
    const full = state.start === allStart && state.end === allEnd;
    const link = buildDeepLink(state.cursor, currentChannels(), full ? null : state.start, full ? null : state.end);
    if (link !== lastLink) {
      lastLink = link;
      history.replaceState(null, "", link);
    }
  } catch { /* some file:// contexts refuse history updates */ }
}

$("copy-link").addEventListener("click", async () => {
  const output = $("link-output");
  updateLink();
  const url = location.href;
  output.hidden = false;
  output.value = url;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(url);
      set("layout-status", "Link copied. It encodes the cursor, window and visible channels.");
      return;
    }
  } catch { /* fall through to the visible link */ }
  output.focus();
  output.select();
  set("layout-status", "Clipboard is unavailable here; the link is shown in the text box.");
});

$("search-form").addEventListener("submit", event => {
  event.preventDefault();
  const query = $("search-input").value.trim();
  if (!query) {
    set("search-error", "Type event text or a time such as t=12.5.");
    return;
  }
  const timeMatch = /^t\s*=\s*(-?\d+(?:\.\d+)?)$/i.exec(query);
  if (timeMatch) {
    set("search-error", "");
    setCursor(clamp(Number(timeMatch[1]), allStart, allEnd));
    return;
  }
  const needle = query.toLowerCase();
  const foundEvent = events.find(item => String(item.label).toLowerCase().includes(needle));
  if (foundEvent) {
    set("search-error", "");
    setCursor(foundEvent.time);
    return;
  }
  const foundStatus = statuses.find(item => (item.source + " " + item.status + " " + (item.note ?? "")).toLowerCase().includes(needle));
  if (foundStatus) {
    set("search-error", "");
    setCursor(foundStatus.time);
    return;
  }
  set("search-error", "No recorded event or status matches \"" + query + "\". Try t=12.5 for a time.");
});

document.addEventListener("keydown", event => {
  const target = event.target;
  const tag = target && target.tagName;
  if (event.ctrlKey || event.metaKey || event.altKey) return;
  if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA" || (target && target.isContentEditable)) {
    if (event.key === "Escape" && target && target.id === "search-input") target.blur();
    return;
  }
  if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
    event.preventDefault();
    if (event.shiftKey) {
      const direction = event.key === "ArrowRight" ? 1 : -1;
      setCursor(times[clamp(closestIndex(state.cursor) + direction * 10, 0, last)]);
    } else {
      step(event.key === "ArrowRight" ? 1 : -1);
    }
  } else if (event.key === "Home") {
    event.preventDefault();
    setCursor(state.start);
  } else if (event.key === "End") {
    event.preventDefault();
    setCursor(state.end);
  } else if (event.key === "+" || event.key === "=") {
    event.preventDefault();
    zoomToCursor();
  } else if (event.key === "-") {
    event.preventDefault();
    setPlaying(false);
    setSelection(allStart, allEnd);
  } else if (event.key === "/") {
    event.preventDefault();
    $("search-input").focus();
  }
});

// ---- Compare overlay (export-time aligned comparison of two runs) ----
function renderCompare() {
  const compare = recording.compare;
  if (!compare || !Array.isArray(compare.runs) || compare.runs.length < 2) return;
  $("compare-panel").hidden = false;
  const [base, other] = compare.runs;
  const keys = Object.keys(base.channels ?? {}).filter(key => other.channels && other.channels[key]);
  if (!keys.length) {
    $("compare-list").append(element("p", "No common channels were recorded in both runs.", "muted subsection"));
    return;
  }
  const meanOf = summary => summary && summary.mean != null ? format(summary.mean, 4) : "unavailable";
  const minOf = summary => summary && summary.min != null ? format(summary.min, 4) : "unavailable";
  const maxOf = summary => summary && summary.max != null ? format(summary.max, 4) : "unavailable";
  for (const key of keys) {
    const left = base.channels[key];
    const right = other.channels[key];
    const label = displayName({ key, label: key === "mach" ? "Mach" : key });
    const card = element("article", null, "compare-card");
    card.append(element("h3", label + " — " + base.title + " vs " + other.title));
    const canvas = element("canvas", null, "plot");
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", label + " comparison plot. Solid line: " + base.title + ". Dashed line: " + other.title + ".");
    card.append(canvas);
    card.append(element("p", base.title + " (solid mint): mean " + meanOf(base.summary?.[key])
      + ", minimum " + minOf(base.summary?.[key]) + ", maximum " + maxOf(base.summary?.[key]) + ". "
      + other.title + " (dashed blue): mean " + meanOf(other.summary?.[key])
      + ", minimum " + minOf(other.summary?.[key]) + ", maximum " + maxOf(other.summary?.[key]) + ".", "chart-summary"));
    $("compare-list").append(card);
    requestAnimationFrame(() => {
      const { context, width, height } = canvasContext(canvas);
      const leftPadding = 50;
      const rightPadding = 12;
      const top = 10;
      const bottom = height - 18;
      let low = Infinity;
      let high = -Infinity;
      let maxTime = 0;
      let minTime = Infinity;
      for (const series of [left, right]) {
        for (const value of series.v) {
          if (value != null && Number.isFinite(value)) {
            low = Math.min(low, value);
            high = Math.max(high, value);
          }
        }
        if (series.t.length) {
          minTime = Math.min(minTime, series.t[0]);
          maxTime = Math.max(maxTime, series.t.at(-1));
        }
      }
      if (low === Infinity) { low = 0; high = 1; }
      if (low === high) { low -= 1; high += 1; }
      if (minTime === Infinity) minTime = 0;
      const span = maxTime - minTime || 1;
      const x = t => leftPadding + (t - minTime) / span * (width - leftPadding - rightPadding);
      const y = value => bottom - (value - low) / (high - low) * (bottom - top);
      context.strokeStyle = colors.grid;
      context.lineWidth = 1;
      context.beginPath();
      context.moveTo(leftPadding, top);
      context.lineTo(leftPadding, bottom);
      context.lineTo(width - rightPadding, bottom);
      context.stroke();
      context.fillStyle = colors.text;
      context.textAlign = "left";
      context.fillText(elapsed(minTime), leftPadding, height - 3);
      context.textAlign = "right";
      context.fillText(elapsed(maxTime), width - rightPadding, height - 3);
      context.fillText(format(high, 2), leftPadding - 5, top + 8);
      context.fillText(format(low, 2), leftPadding - 5, bottom);
      for (const [series, color, dash] of [[left, colors.data, []], [right, colors.track, [6, 4]]]) {
        context.beginPath();
        context.strokeStyle = color;
        context.lineWidth = 1.6;
        context.setLineDash(dash);
        let started = false;
        for (let i = 0; i < series.t.length; i++) {
          const value = series.v[i];
          if (value == null) {
            started = false;
            continue;
          }
          const px = x(series.t[i]);
          const py = y(value);
          if (started) context.lineTo(px, py);
          else {
            context.moveTo(px, py);
            started = true;
          }
        }
        context.stroke();
      }
      context.setLineDash([]);
    });
  }
}

// ---- Initial state: deep link, saved layout, then defaults ----
let initialStateApplied = false;
const initialLink = parseDeepLink(location.hash);
if (!location.hash) {
  try {
    const stored = localStorage.getItem(storageKey);
    if (stored) {
      applyLayout(parseLayout(stored), "saved layout");
      initialStateApplied = true;
    }
  } catch { /* storage can be blocked or hold an outdated layout */ }
}
if (!initialStateApplied) {
  if (initialLink.channels.length) {
    const known = new Set(charts.map(chart => chart.channel.key));
    const selected = initialLink.channels.filter(key => known.has(key));
    if (selected.length) for (const chart of charts) chart.option.checked = selected.includes(chart.channel.key);
  }
  let start = allStart;
  let end = allEnd;
  if (initialLink.start != null && initialLink.end != null
    && initialLink.start >= allStart && initialLink.end <= allEnd && initialLink.start <= initialLink.end) {
    start = initialLink.start;
    end = initialLink.end;
  }
  setSelection(start, end);
  if (initialLink.t != null) setCursor(clamp(initialLink.t, allStart, allEnd));
}
renderCompare();

const observer = new ResizeObserver(() => {
  chartLayoutDirty = true;
  mapLayoutDirty = true;
  refresh();
});
observer.observe($("phase-strip"));
if (hasTrack) observer.observe(mapCanvas);
// Test and benchmark hooks: charts have been drawn to their canvases, then the first frame is presented.
performance.mark("offline-first-plot");
requestAnimationFrame(() => requestAnimationFrame(() => performance.mark("offline-first-frame")));