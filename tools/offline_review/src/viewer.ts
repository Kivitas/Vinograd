/*! Third-party licenses: this page bundles no third-party runtime code.
 * Build tooling only: esbuild (MIT), https://esbuild.github.io/ (build time only).
 */
import {
  clamp, formatFragment, LAYOUT_FORMAT, LAYOUT_LIMIT, LAYOUT_VERSION, lowerBound, parseFragment, parseLayout,
  parseTimeQuery, sortTableRows, SPEED_UNITS, upperBound,
} from "./format";
import {
  chooseLevel as pickLevel, levelName as describeLevel, nearestIndex, normalizeRun, runTimes, sortedUnique, tableSample,
} from "./data";

"use strict";

const $ = id => document.getElementById(id);
// Page data (ADR 0001): see data.ts. Run B of a comparison has the same shape.
const recording = normalizeRun(JSON.parse($("review-data").textContent));
const compare = recording.compare ? normalizeRun(recording.compare) : null;
const timeline = recording.timeline;
const levelInfo = recording.levels;
const rawLevel = levelInfo.findIndex(level => level.method === "raw");
const finestLevel = levelInfo.length - 1;

const times = runTimes(recording);
// With two runs, Previous and Next visit the recorded times of both.
const stepTimes = compare ? sortedUnique([times, runTimes(compare)]) : times;
const last = stepTimes.length - 1;
const gapSpans = recording.gap_spans;
const events = recording.events;
const statuses = recording.status ?? [];
// Canvas colours follow the CSS custom properties, so light, dark and forced colours apply.
const colors: Record<string, string> = {};
function readColors() {
  const style = getComputedStyle(document.documentElement);
  for (const name of ["text", "grid", "data", "event", "cursor", "track", "gap", "background"]) {
    colors[name] = style.getPropertyValue("--plot-" + name).trim();
  }
}
readColors();
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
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
const element = (tag, text?, css?) => {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (css) node.className = css;
  return node;
};

const eventTime = event => event.time;
const allStart = compare ? Math.min(recording.start_s, compare.start_s) : recording.start_s;
const allEnd = compare ? Math.max(recording.end_s, compare.end_s) : recording.end_s;
const covers = (run, time) => !compare || (time >= run.start_s && time <= run.end_s);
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

function closestIndex(target, list = times) {
  const right = lowerBound(list, target);
  if (right === 0) return 0;
  if (right >= list.length) return list.length - 1;
  return target - list[right - 1] <= list[right] - target ? right - 1 : right;
}

function inTelemetryGap(target) {
  if (target < recording.start_s || target > recording.end_s) return true;
  const span = gapSpans[upperBound(gapSpans, target, span => span[0]) - 1];
  return span != null && target > span[0] && target < span[1];
}

function levelName(index, run = recording) {
  return describeLevel(run.levels[index]);
}

function chooseLevel(run, pixels) {
  return pickLevel(run.levels, run.start_s, run.end_s, state.start, state.end, pixels);
}

function timestampAt(time) {
  try {
    return String(BigInt(recording.origin_us) + BigInt(Math.round(time * 1e6)));
  } catch {
    return null;
  }
}

function displayedValue(channel, value) {
  if (value == null) return null;
  return channel.key === "vertical_speed_mps" && $("speed-unit").value === "km/h" ? value * 3.6 : value;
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

function setWindowError(message) {
  set("window-error", message);
  for (const id of ["start", "end"]) $(id).setAttribute("aria-invalid", String(Boolean(message)));
}

function setSelection(start, end) {
  setWindowError("");
  state.start = start;
  state.end = end;
  state.cursor = clamp(state.cursor, start, end);
  $("start").value = start;
  $("end").value = end;
  $("timeline").min = start;
  $("timeline").max = end;
  set("export-options", "--start " + start + " --end " + end + " --speed-unit " + $("speed-unit").value);
  chartLayoutDirty = true;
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
  // With reduced motion the cursor jumps twice a second instead of sliding every frame.
  if (reducedMotion.matches && previousTick != null && now - previousTick < 500) {
    frame = requestAnimationFrame(tick);
    return;
  }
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
  // A pending announcement may be waiting out the longer playback interval.
  clearTimeout(announceTimer);
  announceTimer = null;
  scheduleAnnouncement();
}

function step(direction) {
  const index = direction > 0 ? upperBound(stepTimes, state.cursor) : lowerBound(stepTimes, state.cursor) - 1;
  const time = stepTimes[index];
  if (index >= 0 && index <= last && time >= state.start && time <= state.end) setCursor(time);
}

function jump(fraction) {
  const target = clamp(state.cursor + fraction * (state.end - state.start), state.start, state.end);
  const time = stepTimes[closestIndex(target, stepTimes)];
  setCursor(time >= state.start && time <= state.end ? time : target);
}

function goToEdge(direction) {
  const time = stepTimes[direction < 0 ? lowerBound(stepTimes, state.start) : upperBound(stepTimes, state.end) - 1];
  setCursor(time >= state.start && time <= state.end ? time : direction < 0 ? state.start : state.end);
}

const microseconds = value => Math.round(value * 1e6) / 1e6;

function moveWindow(start, span) {
  const from = clamp(microseconds(clamp(start, allStart, allEnd - span)), allStart, allEnd);
  const to = clamp(microseconds(from + span), from, allEnd);
  if (from === state.start && to === state.end) return;
  setPlaying(false);
  setSelection(from, to);
}

function zoomWindow(factor) {
  // Zooming keeps the cursor at the same relative position in the window.
  const old = state.end - state.start;
  const span = Math.min(allEnd - allStart, old > 0 ? old * factor : (allEnd - allStart) / 100);
  if (!(span > 1e-5)) return;
  const center = clamp(state.cursor, state.start, state.end);
  moveWindow(center - span * (old > 0 ? (center - state.start) / old : .5), span);
}

function panWindow(direction) {
  const span = state.end - state.start;
  moveWindow(state.start + direction * span / 4, span);
}

function timeKey(event, slider) {
  if (event.ctrlKey || event.metaKey || event.altKey) return;
  const actions = {
    ArrowLeft: () => event.shiftKey ? panWindow(-1) : step(-1),
    ArrowRight: () => event.shiftKey ? panWindow(1) : step(1),
    PageUp: () => jump(.1),
    PageDown: () => jump(-.1),
    Home: () => goToEdge(-1),
    End: () => goToEdge(1),
    "+": () => zoomWindow(.5),
    "=": () => zoomWindow(.5),
    "-": () => zoomWindow(2),
    "0": () => moveWindow(allStart, allEnd - allStart),
  };
  // Up and Down scroll the page on a chart; on the slider they step, as sliders do.
  if (slider) Object.assign(actions, { ArrowUp: () => step(1), ArrowDown: () => step(-1) });
  if (!Object.hasOwn(actions, event.key)) return;
  event.preventDefault();
  actions[event.key]();
}

// A polite live region, limited to one message per interval; the latest state wins.
const ANNOUNCE_MS = 1500;
const ANNOUNCE_PLAYING_MS = 5000;
let announceTimer = null;
let announcedAt = -Infinity;
let announced = "";

function announcementText() {
  const visible = charts.filter(chart => chart.option.checked);
  // The focused chart is read first.
  visible.sort((a, b) => (b.canvas === document.activeElement) - (a.canvas === document.activeElement));
  const values = visible.slice(0, 3).map(chart => chart.label + " " + chart.selected.textContent);
  if (visible.length > 3) values.push((visible.length - 3) + " more channels in the sample table");
  return ["Cursor " + elapsed(state.cursor), $("sample-time").textContent, ...values,
    "Window " + elapsed(state.start) + " to " + elapsed(state.end)].join(". ") + ".";
}

function scheduleAnnouncement() {
  if (announceTimer !== null) return;
  const interval = state.playing ? ANNOUNCE_PLAYING_MS : ANNOUNCE_MS;
  announceTimer = setTimeout(() => {
    announceTimer = null;
    const text = announcementText();
    if (text === announced) return;
    announced = text;
    announcedAt = performance.now();
    set("announcer", text);
  }, Math.max(250, interval - (performance.now() - announcedAt)));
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

const defaultChannels = new Set([
  "altitude_m", "vertical_speed_mps", "ground_speed_mps", "airspeed_mps", "mach",
  "pitch_deg", "roll_deg", "yaw_deg", "heading_deg", "thrust_n", "mass_kg", "fuel_mass_kg",
]);
const useNamedDefaults = recording.channels.some(channel => defaultChannels.has(channel.key));

for (const [position, channel] of recording.channels.entries()) {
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
  const tools = element("span", null, "chart-tools");
  const movers = [[-1, "\u2191", "up"], [1, "\u2193", "down"]].map(([direction, arrow, word]) => {
    const button = element("button", arrow);
    button.type = "button";
    button.setAttribute("aria-label", "Move " + channelLabel + " chart " + word);
    tools.append(button);
    return { button, direction };
  });
  heading.append(title, selected, tools);
  const id = "chart-" + charts.length;
  const canvas = element("canvas", null, "plot");
  canvas.tabIndex = 0;
  canvas.setAttribute("role", "application");
  canvas.setAttribute("aria-roledescription", "time chart");
  canvas.setAttribute("aria-label", channelLabel + " time plot");
  canvas.setAttribute("aria-describedby", id + "-summary " + id + "-meta " + id + "-value chart-help");
  canvas.addEventListener("keydown", event => timeKey(event, false));
  canvas.addEventListener("click", event => {
    const { left, width } = canvas.getBoundingClientRect();
    const ratio = clamp((event.clientX - left - 53) / Math.max(1, width - 66), 0, 1);
    setCursor(state.start + ratio * (state.end - state.start));
  });
  const summary = element("p", null, "chart-summary");
  summary.id = id + "-summary";
  const meta = element("p", null, "plot-meta");
  const row = element("tr");
  const readout = element("td", null, "num");
  meta.id = id + "-meta";
  readout.id = id + "-value";
  const nameCell = element("th", channelLabel);
  nameCell.scope = "row";
  row.append(nameCell, element("td", channel.key, "num"), readout);
  const other = compare?.channels[position];
  const otherReadout = other ? element("td", null, "num") : null;
  if (other) row.append(otherReadout);
  $("sample-rows").append(row);
  const summaryRow = element("tr");
  const summaryName = element("th", channelLabel);
  summaryName.scope = "row";
  const summaryCells = Array.from({ length: 7 }, () => element("td", null, "num"));
  summaryRow.append(summaryName, ...summaryCells);
  $("summary-rows").append(summaryRow);
  // Data table of the drawn level in the current window, at most 250 rows, sortable.
  const details = element("details");
  details.append(element("summary", "Data table for " + channelLabel));
  const tableWrap = element("div", null, "table-scroll");
  tableWrap.tabIndex = 0;
  tableWrap.setAttribute("role", "group");
  tableWrap.setAttribute("aria-label", "Data table for " + channelLabel);
  const table = element("table");
  table.append(element("caption", channelLabel + " values in the current window, at most 250 rows. Sort by column header."));
  const thead = element("thead");
  const headerRow = element("tr");
  const sortHeader = (text, name) => {
    const cell = element("th");
    cell.scope = "col";
    const button = element("button", text);
    button.type = "button";
    button.setAttribute("aria-label", "Sort by " + name);
    cell.append(button);
    headerRow.append(cell);
    return { cell, button };
  };
  const timeHeader = sortHeader("Elapsed", "elapsed time");
  const valueHeader = sortHeader("Value", "value");
  thead.append(headerRow);
  const tbody = element("tbody");
  table.append(thead, tbody);
  tableWrap.append(table);
  details.append(tableWrap);
  card.append(heading, canvas, summary, meta, details);
  $("chart-list").append(card);
  const chart = {
    channel, other, position, label: channelLabel, option, card, canvas, selected, meta, summary, readout,
    otherReadout, summaryCells, movers, base: null, details, tbody, timeHeader, valueHeader,
    sort: { column: "t", descending: false }, levelIndex: 0,
  };
  charts.push(chart);
  for (const { button, direction } of movers) button.addEventListener("click", () => moveChart(chart, direction, button));
  for (const [header, column] of [[timeHeader, "t"], [valueHeader, "v"]] as const) {
    header.button.addEventListener("click", () => {
      chart.sort.descending = chart.sort.column === column ? !chart.sort.descending : false;
      chart.sort.column = column;
      renderChartTable(chart);
    });
  }
  details.addEventListener("toggle", () => renderChartTable(chart));
  option.addEventListener("change", () => {
    chartLayoutDirty = true;
    refresh();
  });
}

// Only an open table holds rows, so a closed one costs nothing while the window changes.
function renderChartTable(chart) {
  const stateFor = column => chart.sort.column === column ? (chart.sort.descending ? "descending" : "ascending") : "none";
  chart.timeHeader.cell.setAttribute("aria-sort", stateFor("t"));
  chart.valueHeader.cell.setAttribute("aria-sort", stateFor("v"));
  if (!chart.details.open) {
    chart.tbody.replaceChildren();
    return;
  }
  const level = chart.channel.levels[chart.levelIndex];
  const rows = tableSample(level, lowerBound(level.t, state.start), upperBound(level.t, state.end), 250)
    .map(item => ({ t: item.t, v: displayedValue(chart.channel, item.v) }));
  const sorted = sortTableRows(rows, item => chart.sort.column === "t" ? item.t : item.v, chart.sort.descending);
  const fragment = document.createDocumentFragment();
  for (const item of sorted) {
    const tr = element("tr");
    tr.append(element("td", elapsed(item.t), "num"), element("td", displayMeasurement(chart.channel, item.v), "num"));
    fragment.append(tr);
  }
  chart.tbody.replaceChildren(fragment);
}
const channelKeys = charts.map(chart => chart.channel.key);
if (compare) {
  const heading = element("th", "Run B value");
  heading.scope = "col";
  $("sample-rows").closest("table").querySelector("thead tr").append(heading);
}

function windowLimits(channel, level, from, to) {
  let lowest = Infinity;
  let highest = -Infinity;
  let minimumAt;
  let maximumAt;
  let valid = 0;
  let total = 0;
  for (let index = from; index < to; index++) {
    const value = displayedValue(channel, level.v[index]);
    if (value === null) continue;
    total += value;
    if (value < lowest) {
      lowest = value;
      minimumAt = level.t[index];
    }
    if (value > highest) {
      highest = value;
      maximumAt = level.t[index];
    }
    valid++;
  }
  return { lowest, highest, minimumAt, maximumAt, valid, missing: to - from - valid, mean: valid ? total / valid : null };
}

function runLimits(run, channel, levelIndex) {
  const full = state.start <= run.start_s && state.end >= run.end_s;
  const raw = run.levels.findIndex(level => level.method === "raw");
  if (full) {
    // The generator's summary of every recorded sample: exact even when the level is reduced.
    const summary = channel.summary;
    return {
      lowest: displayedValue(channel, summary.min), highest: displayedValue(channel, summary.max),
      minimumAt: summary.min_time_s, maximumAt: summary.max_time_s, valid: summary.valid, missing: summary.missing,
      mean: displayedValue(channel, summary.mean), exact: true, recorded: true,
    };
  }
  const level = channel.levels[raw >= 0 ? raw : levelIndex];
  const limits = windowLimits(channel, level, lowerBound(level.t, state.start), upperBound(level.t, state.end));
  return { ...limits, exact: raw >= 0, recorded: false };
}

function describeLimits(chart, run, channel, levelIndex, limits) {
  const range = limits.valid > 0
    ? " · Low " + displayMeasurement(channel, limits.lowest) + " at " + elapsed(limits.minimumAt)
      + " · High " + displayMeasurement(channel, limits.highest) + " at " + elapsed(limits.maximumAt)
    : " · Unavailable in this window";
  const counts = limits.exact ? " · " + limits.valid + " valid · " + limits.missing + " missing"
    : " · " + limits.valid + " kept";
  const source = limits.exact ? "" : " (kept samples of the reduced level; approximate)";
  return counts + range + source + " · Drawn from " + levelName(levelIndex, run);
}

// A sentence for the chart's text alternative: the recorded summary for the full recording,
// otherwise the figures of the current window.
function summarySentence(chart, limits) {
  const { channel, label } = chart;
  if (limits.valid === 0 || limits.lowest == null) return label + ": no valid recorded values in this window.";
  const figures = "minimum " + displayMeasurement(channel, limits.lowest) + " at " + elapsed(limits.minimumAt)
    + ", maximum " + displayMeasurement(channel, limits.highest) + " at " + elapsed(limits.maximumAt)
    + ", mean " + displayMeasurement(channel, limits.mean);
  if (limits.recorded) {
    return label + " summary from recorded samples: " + figures + "; " + limits.valid + " valid and "
      + limits.missing + " missing samples.";
  }
  return label + " in this window" + (limits.exact ? "" : " (kept samples of the reduced level; approximate)")
    + ": " + figures + "; " + limits.valid + (limits.exact ? " valid and " + limits.missing + " missing samples." : " kept points.");
}

function updateSummary(chart, levelIndex, otherIndex) {
  const { channel, other } = chart;
  const limits = runLimits(recording, channel, levelIndex);
  chart.summary.textContent = summarySentence(chart, limits);
  let text = channel.key + describeLimits(chart, recording, channel, levelIndex, limits);
  const drawn = [limits];
  if (other) {
    const second = runLimits(compare, other, otherIndex);
    text = "Run A " + text + " · Run B (dashed)" + describeLimits(chart, compare, other, otherIndex, second);
    drawn.push(second);
  }
  chart.meta.textContent = text;
  const valid = drawn.filter(item => item.valid > 0 && item.lowest != null);
  if (!valid.length) return [0, 1];
  let lowest = Math.min(...valid.map(item => item.lowest));
  let highest = Math.max(...valid.map(item => item.highest));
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

function tracePath(context, channel, level, x, y, color = colors.data, dash = []) {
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
  const to = upperBound(level.t, state.end);
  for (let index = lowerBound(level.t, state.start); index < to; index++) {
    const value = displayedValue(channel, level.v[index]);
    if (level.gaps.has(index) || value === null || (wrapped && previous != null && Math.abs(previous - value) > 180)) {
      commitBucket();
      connected = false;
      projected = null;
    }
    previous = value;
    if (value === null) continue;
    const point = { index, x: x(level.t[index]), y: y(value) };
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
  context.strokeStyle = color;
  context.lineWidth = 1.6;
  context.lineCap = "round";
  context.setLineDash(dash);
  context.stroke();
  context.setLineDash([]);
  context.lineWidth = 1;
}

// Gaps are diagonal hatching with solid edges, so they do not depend on colour.
function hatch(context, bands, top, height) {
  if (!bands.length) return;
  context.save();
  context.beginPath();
  for (const [x, width] of bands) context.rect(x, top, Math.max(2, width), height);
  context.clip();
  context.strokeStyle = colors.gap;
  context.lineWidth = 1;
  context.beginPath();
  const from = bands[0][0] - height;
  const to = bands.at(-1)[0] + Math.max(2, bands.at(-1)[1]);
  for (let x = from; x < to; x += 7) {
    context.moveTo(x, top + height);
    context.lineTo(x + height, top);
  }
  for (const [x, width] of bands) {
    context.moveTo(x + .5, top);
    context.lineTo(x + .5, top + height);
    context.moveTo(x + Math.max(2, width) - .5, top);
    context.lineTo(x + Math.max(2, width) - .5, top + height);
  }
  context.stroke();
  context.restore();
}

function buildChart(chart) {
  const { width, height } = chart.canvas.getBoundingClientRect();
  const pixels = Math.max(1, width) * Math.min(window.devicePixelRatio || 1, 2);
  const levelIndex = chooseLevel(recording, pixels);
  const otherIndex = compare ? chooseLevel(compare, pixels) : -1;
  chart.levelIndex = levelIndex;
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
  const [lowest, highest] = updateSummary(chart, levelIndex, otherIndex);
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
  const bands = [];
  for (const [gapStart, gapEnd] of gapSpans) {
    if (gapEnd < state.start || gapStart > state.end) continue;
    const begin = Math.max(left, x(gapStart));
    const end = Math.min(right, x(gapEnd));
    if (end > begin) bands.push([begin, end - begin]);
  }
  hatch(context, bands, top, bottom - top);
  tracePath(context, chart.channel, chart.channel.levels[levelIndex], x, y);
  if (chart.other) tracePath(context, chart.other, chart.other.levels[otherIndex], x, y, colors.event, [6, 4]);
  chart.y = y;
  renderChartTable(chart);
}

// The finest embedded sample of one run nearest the cursor; nothing outside the run's time span.
function sampleAt(run, channel) {
  const detail = channel.levels.at(-1);
  const position = covers(run, state.cursor) ? nearestIndex(detail.t, state.cursor) : -1;
  return {
    position,
    value: position < 0 ? null : detail.v[position],
    keptAt: position < 0 ? null : detail.t[position],
  };
}

function sampleText(run, channel, { value, keptAt }) {
  const raw = run.levels.some(level => level.method === "raw");
  return value == null ? "Unavailable" : String(value) + (channel.unit ? " " + channel.unit : "")
    + (raw ? "" : " at " + elapsed(keptAt));
}

function drawCharts() {
  let count = 0;
  for (const chart of charts) {
    const { canvas, channel, other, card, option, selected, readout, otherReadout } = chart;
    const visible = option.checked;
    card.hidden = !visible;
    // The table and readouts show the finest embedded level: raw samples when present.
    const sample = sampleAt(recording, channel);
    const { value, keptAt } = sample;
    if (chart.sampleIndex !== sample.position) {
      readout.textContent = sampleText(recording, channel, sample);
      chart.sampleIndex = sample.position;
    }
    let second = null;
    if (other) {
      second = sampleAt(compare, other);
      if (chart.otherIndex !== second.position) {
        otherReadout.textContent = sampleText(compare, other, second);
        chart.otherIndex = second.position;
      }
    }
    if (!visible) continue;
    count++;
    if (chartLayoutDirty || !chart.base) buildChart(chart);
    let measurement = displayMeasurement(channel, displayedValue(channel, value));
    if (second) measurement = "A " + measurement + " · B " + displayMeasurement(channel, displayedValue(channel, second.value));
    if (selected.textContent !== measurement) selected.textContent = measurement;
    const { context, width, height } = canvasContext(canvas);
    context.drawImage(chart.base, 0, 0, width, height);
    if (state.cursor < state.start || state.cursor > state.end) continue;
    const cursor = chart.x(state.cursor);
    context.beginPath();
    context.strokeStyle = colors.cursor;
    context.lineWidth = 1.5;
    context.setLineDash([4, 3]);
    context.moveTo(cursor, 7);
    context.lineTo(cursor, height - 19);
    context.stroke();
    context.setLineDash([]);
    if (keptAt === state.cursor && value !== null) {
      context.beginPath();
      context.fillStyle = colors.data;
      context.arc(cursor, chart.y(displayedValue(channel, value)), 3, 0, 2 * Math.PI);
      context.fill();
    }
  }
  $("no-charts").hidden = count > 0;
  chartLayoutDirty = false;
}

function updateSummaryTable() {
  for (const chart of charts) {
    const { channel, summaryCells } = chart;
    const { summary } = channel;
    const values = [
      String(summary.valid), String(summary.missing),
      displayMeasurement(channel, displayedValue(channel, summary.min)),
      summary.min_time_s == null ? "—" : elapsed(summary.min_time_s),
      displayMeasurement(channel, displayedValue(channel, summary.max)),
      summary.max_time_s == null ? "—" : elapsed(summary.max_time_s),
      displayMeasurement(channel, displayedValue(channel, summary.mean)),
    ];
    values.forEach((text, position) => { summaryCells[position].textContent = text; });
  }
  updateCompareTable();
}

function updateCompareTable() {
  if (!compare) return;
  $("compare-rows").replaceChildren(...recording.comparison.map((item, position) => {
    const channel = recording.channels[position];
    const row = element("tr");
    const name = element("th", charts.find(chart => chart.position === position).label);
    name.scope = "row";
    const value = number => displayMeasurement(channel, displayedValue(channel, number));
    const difference = number => (number > 0 ? "+" : "") + value(number);
    row.append(name, ...[
      item.a.valid + " / " + item.b.valid, item.a.missing + " / " + item.b.missing,
      difference(item.delta.min), difference(item.delta.max), value(item.a.mean), value(item.b.mean),
      difference(item.delta.mean),
    ].map(text => element("td", text, "num")));
    return row;
  }));
}

function drawPhaseStrip() {
  const { context, width, height } = canvasContext($("phase-strip"));
  const length = state.end - state.start;
  const x = time => length ? clamp((time - state.start) / length, 0, 1) * width : width / 2;
  const gaps = gapSpans.filter(([gapStart, gapEnd]) => gapEnd >= state.start && gapStart <= state.end);
  hatch(context, gaps.map(([gapStart, gapEnd]) => [x(gapStart), x(gapEnd) - x(gapStart)]), 7, height - 7);
  context.fillStyle = colors.event;
  let shown = 0;
  for (let index = lowerBound(events, state.start, eventTime); index < events.length && events[index].time <= state.end; index++) {
    const position = Math.min(width - 2, x(events[index].time));
    context.fillRect(position, 1, 2, height - 2);
    context.beginPath();
    context.moveTo(position, 1);
    context.lineTo(position + 7, 4);
    context.lineTo(position, 7);
    context.fill();
    shown++;
  }
  const listed = gaps.slice(0, 5).map(([gapStart, gapEnd]) => elapsed(gapStart) + " to " + elapsed(gapEnd));
  if (gaps.length > listed.length) listed.push((gaps.length - listed.length) + " more");
  $("phase-strip").setAttribute("aria-label", "Timeline overview, " + elapsed(state.start) + " to " + elapsed(state.end)
    + ": " + shown + (shown === 1 ? " recorded event, " : " recorded events, ")
    + gaps.length + (gaps.length === 1 ? " telemetry gap" : " telemetry gaps")
    + (listed.length ? " (" + listed.join("; ") + ")" : "") + ".");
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
      context.moveTo(px, py - 6);
      context.lineTo(px + 6, py);
      context.lineTo(px, py + 6);
      context.lineTo(px - 6, py);
      context.closePath();
      context.fill();
      context.strokeStyle = colors.background;
      context.lineWidth = 1;
      context.stroke();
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
    dot(context, px, py, 9, colors.background);
    dot(context, px, py, 3, colors.cursor);
    context.beginPath();
    context.arc(px, py, 7, 0, 2 * Math.PI);
    context.strokeStyle = colors.cursor;
    context.lineWidth = 2;
    context.stroke();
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
  const origin = timeline ? timestampAt(time) : null;
  const sequence = timeline?.sequences[index];
  const gap = covers(recording, state.cursor) && inTelemetryGap(state.cursor);
  const noun = timeline ? "sample" : "kept sample";
  const timeLabel = delta ? "Nearest " + noun + " " + elapsed(time) + " (offset " + elapsed(delta) + ")"
    : timeline ? "Recorded sample" : "Kept sample";
  const outside = state.cursor < state.start || state.cursor > state.end;
  const sampleLabel = timeLabel + (sequence == null ? "" : " · Sequence " + sequence)
    + (outside ? " · Cursor outside report window" : "") + (gap ? " · Telemetry gap" : "")
    + (covers(recording, state.cursor) ? "" : " · Run A has no data here")
    + (compare && !covers(compare, state.cursor) ? " · Run B has no data here" : "");
  $("timeline").value = state.cursor;
  $("timeline").setAttribute("aria-valuetext", elapsed(clamp(state.cursor, state.start, state.end)));
  set("selected-time", elapsed(state.cursor));
  set("sample-time", sampleLabel);
  set("table-time", sampleLabel + (origin == null ? "" : " · Timestamp " + origin + " µs")
    + (timeline ? "" : " · Values are the nearest kept sample of each channel at " + levelName(finestLevel)
      + ", not necessarily the nearest recorded sample"));
  const previous = lowerBound(stepTimes, state.cursor) - 1;
  const next = upperBound(stepTimes, state.cursor);
  const full = state.start <= allStart && state.end >= allEnd;
  for (const [id, unavailable] of [
    ["prev", previous < 0 || stepTimes[previous] < state.start],
    ["next", next > last || stepTimes[next] > state.end],
    ["zoom-in", state.end - state.start <= 1e-5],
    ["zoom-out", full],
    ["earlier", state.start <= allStart],
    ["later", state.end >= allEnd],
  ]) $(id).setAttribute("aria-disabled", String(unavailable));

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
  drawCharts();
  drawMap();
  updateMovers();
  scheduleAnnouncement();
  schedulePersist();
}

// ---- Chart order and shown channels

function updateMovers() {
  const shown = charts.filter(chart => chart.option.checked);
  for (const chart of shown) {
    const at = shown.indexOf(chart);
    for (const { button, direction } of chart.movers) {
      button.setAttribute("aria-disabled", String(!shown[at + direction]));
    }
  }
}

function applyOrder() {
  for (const chart of charts) {
    $("chart-list").append(chart.card);
    $("channel-picker").append(chart.option.parentElement);
  }
}

function moveChart(chart, direction, button) {
  // Swap with the neighbouring chart that is shown, so each press has a visible effect.
  const shown = charts.filter(item => item.option.checked);
  const neighbour = shown[shown.indexOf(chart) + direction];
  if (!neighbour) return;
  const from = charts.indexOf(chart);
  const to = charts.indexOf(neighbour);
  [charts[from], charts[to]] = [charts[to], charts[from]];
  applyOrder();
  button.focus();
  chartLayoutDirty = true;
  refresh();
  set("layout-status", chart.label + " chart moved to position " + (shown.indexOf(neighbour) + 1) + " of " + shown.length + ".");
}

// Show exactly these channels; reorder them among the places they occupy.
function showChannels(keys) {
  const byKey = new Map(charts.map(chart => [chart.channel.key, chart]));
  const wanted = keys.map(key => byKey.get(key));
  let next = 0;
  charts.splice(0, charts.length, ...charts.map(chart => keys.includes(chart.channel.key) ? wanted[next++] : chart));
  for (const chart of charts) chart.option.checked = keys.includes(chart.channel.key);
  applyOrder();
  chartLayoutDirty = true;
}

// ---- Saved layouts and deep links

const STORAGE_KEY = "vinograd.layout";
const recordingId = recording.origin_us + ":" + allEnd + (compare ? ":" + compare.origin_us : "");
let persistTimer = null;
let ready = false;
let writtenFragment = "";
let writtenLayout = "";

function currentView() {
  return {
    start: state.start, end: state.end, cursor: state.cursor,
    channels: charts.filter(chart => chart.option.checked).map(chart => chart.channel.key),
  };
}

function currentLayout() {
  return {
    format: LAYOUT_FORMAT, version: LAYOUT_VERSION,
    channels: charts.map(chart => ({ key: chart.channel.key, shown: chart.option.checked })),
    window: { start_s: state.start, end_s: state.end },
    speed_unit: $("speed-unit").value,
    map: { track: $("show-track").checked, events: $("show-events").checked },
  };
}

// The listed channels take the listed order; channels the layout does not name keep their state
// and follow. A window that misses this recording entirely becomes the full recording.
function applyLayout(layout, withWindow) {
  const byKey = new Map(charts.map(chart => [chart.channel.key, chart]));
  const listed = layout.channels.filter(item => byKey.has(item.key));
  const first = listed.map(item => byKey.get(item.key));
  charts.splice(0, charts.length, ...first, ...charts.filter(chart => !first.includes(chart)));
  for (const item of listed) byKey.get(item.key).option.checked = item.shown;
  applyOrder();
  chartLayoutDirty = true;
  if (layout.speed_unit && SPEED_UNITS.includes(layout.speed_unit)) {
    $("speed-unit").value = layout.speed_unit;
    updateSummaryTable();
  }
  if (layout.map) {
    $("show-track").checked = layout.map.track;
    $("show-events").checked = layout.map.events;
    mapLayoutDirty = true;
  }
  const notes = [];
  const unknown = layout.channels.length - listed.length;
  if (unknown) notes.push(unknown + (unknown === 1 ? " channel is" : " channels are") + " not in this recording.");
  let { start, end } = state;
  if (withWindow) {
    const { start_s, end_s } = layout.window;
    if (start_s > allEnd || end_s < allStart) {
      [start, end] = [allStart, allEnd];
      notes.push("The saved time window is outside this recording; showing all of it.");
    } else {
      [start, end] = [Math.max(allStart, start_s), Math.min(allEnd, end_s)];
    }
  }
  setPlaying(false);
  setSelection(start, end);
  return notes;
}

function applyView(view) {
  setPlaying(false);
  if (view.channels) showChannels(view.channels);
  let start = view.start ?? state.start;
  let end = view.end ?? state.end;
  if (view.cursor != null) {
    state.cursor = view.cursor;
    if (view.start == null && (view.cursor < start || view.cursor > end)) [start, end] = [allStart, allEnd];
  }
  setSelection(start, end);
}

function schedulePersist() {
  if (ready && persistTimer === null) persistTimer = setTimeout(persist, 500);
}

function persist() {
  clearTimeout(persistTimer);
  persistTimer = null;
  const fragment = formatFragment(currentView());
  if (fragment !== writtenFragment) {
    writtenFragment = fragment;
    try {
      history.replaceState(null, "", fragment);
    } catch {
      // Some browsers refuse this for local files; the page works without it.
    }
  }
  const layout = JSON.stringify(currentLayout());
  if (layout !== writtenLayout) {
    writtenLayout = layout;
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify({ recording: recordingId, layout: JSON.parse(layout) }));
    } catch {
      // Storage may be blocked or full for local files; the layout can still be exported.
    }
  }
}

function restoreLayout() {
  try {
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY));
    if (!saved) return;
    const { layout } = parseLayout(JSON.stringify(saved.layout));
    // A time window only means something for the recording it was chosen on.
    if (layout) applyLayout(layout, saved.recording === recordingId);
  } catch {
    // Storage may be blocked for local files.
  }
}

$("layout-export").addEventListener("click", () => {
  const url = URL.createObjectURL(new Blob([JSON.stringify(currentLayout(), null, 2) + "\n"], { type: "application/json" }));
  const link = element("a");
  link.href = url;
  link.download = "vinograd-layout.json";
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  set("layout-status", "Layout exported as vinograd-layout.json.");
});
async function importLayout(file) {
  if (!file) return;
  let result;
  try {
    result = file.size > LAYOUT_LIMIT ? { error: "The layout file is too large." } : parseLayout(await file.text());
  } catch {
    result = { error: "The layout file could not be read." };
  }
  if (result.error) {
    set("layout-status", "Layout not imported. " + result.error);
    return;
  }
  set("layout-status", ["Layout imported from " + file.name + ".", ...applyLayout(result.layout, true)].join(" "));
  // Remember it at once, as if it had been chosen here.
  if (ready) persist();
}

$("layout-file").addEventListener("change", async event => {
  const input = event.target;
  const [file] = input.files;
  // Clearing the value lets the same file be chosen again.
  input.value = "";
  await importLayout(file);
});
// A layout file can also be dropped anywhere on the page.
document.addEventListener("dragover", event => event.preventDefault());
document.addEventListener("drop", event => {
  event.preventDefault();
  importLayout(event.dataTransfer?.files?.[0]);
});

// ---- Data quality

function deepLink(cell, text, context, key, at, from, to) {
  const pad = Math.max(to - from, (allEnd - allStart) / 100);
  const view = {
    start: Math.max(allStart, from - pad), end: Math.min(allEnd, to + pad), cursor: at, channels: [key],
  };
  const link = element("a", text);
  link.href = formatFragment(view);
  link.append(element("span", " " + context, "visually-hidden"));
  link.addEventListener("click", event => {
    if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    // Within this page, keep the other charts and add the one with the problem.
    const shown = currentView().channels;
    applyView({ ...view, channels: shown.includes(key) ? shown : [...shown, key] });
    persist();
    $("timeline-section").focus();
  });
  cell.append(link);
}

function addQualityRows(run, name) {
  for (const item of run.quality) {
    const row = element("tr");
    const label = (item.key === "mach" ? "Mach" : item.label) + (name ? ", " + name : "");
    const head = element("th", label);
    head.scope = "row";
    const cells = Array.from({ length: 7 }, () => element("td", null, "num"));
    const [samples, missing, gaps, longest, stamps, rate, jitter] = cells;
    samples.textContent = item.samples;
    if (item.missing) {
      const at = item.first_missing_s;
      deepLink(missing, item.missing + ", show first", "missing value of " + label, item.key, at, at, at);
    } else {
      missing.textContent = "0";
    }
    gaps.textContent = item.sequence_gaps ?? "No sequence numbers";
    const gap = item.longest_gap;
    if (gap) {
      deepLink(longest, format(gap.duration_s, 6) + " s, " + gap.skipped + " skipped", "longest sequence gap of " + label,
        item.key, gap.start_s, gap.start_s, gap.end_s);
    } else {
      longest.textContent = "—";
    }
    const count = item.timestamp_regressions + " / " + item.timestamp_duplicates;
    if (item.first_timestamp_problem_s != null) {
      const at = item.first_timestamp_problem_s;
      deepLink(stamps, count + ", show first", "timestamp problem of " + label, item.key, at, at, at);
    } else {
      stamps.textContent = count;
    }
    rate.textContent = item.rate_hz == null ? "Unavailable" : format(item.rate_hz, 3) + " Hz";
    jitter.textContent = item.jitter_ms == null ? "Unavailable" : format(item.jitter_ms, 3) + " ms";
    row.append(head, ...cells);
    $("quality-rows").append(row);
  }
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
mapCanvas.addEventListener("keydown", event => {
  if (event.ctrlKey || event.metaKey || event.altKey) return;
  const actions = {
    ArrowLeft: () => pan(-44, 0),
    ArrowRight: () => pan(44, 0),
    ArrowUp: () => pan(0, 44),
    ArrowDown: () => pan(0, -44),
    "+": () => scaleMap(1.4),
    "=": () => scaleMap(1.4),
    "-": () => scaleMap(1 / 1.4),
    "0": () => {
      resetMap();
      drawMap();
    },
  };
  if (!Object.hasOwn(actions, event.key)) return;
  event.preventDefault();
  actions[event.key]();
});
for (const id of ["show-track", "show-events"]) {
  $(id).addEventListener("change", () => {
    mapLayoutDirty = true;
    drawMap();
    schedulePersist();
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

const gapCount = gapSpans.length;
set("review-title", recording.title);
document.title = recording.title + " / Vinograd";
set("bundle-version", recording.bundle_version ?? "Legacy CSV");
set("schema-version", recording.telemetry_schema ?? "Unspecified");
set("recording-info", recording.records + " samples · " + elapsed(allEnd - allStart) + " · " + gapCount
  + (gapCount === 1 ? " marked gap" : " marked gaps"));
const allWarnings = [...recording.warnings, ...(compare?.warnings ?? []).map(warning => "Run B: " + warning)];
$("notice").hidden = allWarnings.length === 0;
set("warning-summary", "Import warnings (" + allWarnings.length + ")");
for (const warning of allWarnings) $("warnings").append(element("li", warning));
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
].filter(([key]) => !recording.channels.some(channel => channel.key === key && channel.summary.valid > 0));
if (unavailable.length) {
  set("unavailable-fields", "Unavailable in this recording: " + unavailable.map(([, label]) => label).join(", ") + ".");
  $("unavailable-fields").hidden = false;
}

const compareRaw = compare?.levels.some(level => level.method === "raw");
set("level-note", (rawLevel === 0
  ? "Charts draw every recorded sample"
  : rawLevel > 0
  ? "Charts draw a reduced level (" + levelName(0) + ") and every recorded sample when zoomed in"
  : "Charts draw reduced levels (" + levelInfo.map((_, index) => levelName(index)).join(", ") + "); raw samples are not embedded")
  + ". Chart ranges for the full recording and the summary table use all " + recording.records + " recorded samples."
  + (compare ? " Run B " + (compareRaw ? "includes its raw samples." : "is drawn from reduced levels; its raw samples are not embedded.") : "")
  + recording.notes.map(note => " " + note).join(""));
if (compare) {
  $("compare-section").hidden = false;
  $("compare-note").hidden = false;
  set("compare-note", "Comparing run A (solid line): " + recording.title + ", with run B (dashed line): " + compare.title
    + " (" + compare.records + " samples, " + elapsed(compare.end_s - compare.start_s)
    + "). Both are aligned on elapsed time from their first sample. Events, status, track, gap hatching and the recording summary show run A.");
  set("chart-help", "Solid line: run A. Dashed line along the trace: run B. Dashed vertical line: cursor. Hatched band: run A telemetry gap. Focus a chart and use the arrow keys to step, plus and minus to zoom.");
}
set("quality-caption", "Computed by the generator from every recorded sample. Sequence numbers and timestamps belong to whole records, so those columns match across channels. The importer refuses timestamps that go backwards or repeat.");
addQualityRows(recording, compare ? "run A" : "");
if (compare) addQualityRows(compare, "run B");
set("summary-caption", "Computed by the generator from all " + recording.records + " recorded samples");
updateSummaryTable();
addObservationRows($("event-rows"), events);
$("event-list").hidden = events.length === 0;
$("no-events").hidden = events.length > 0;
set("event-caption", events.length + (events.length === 1 ? " recorded event" : " recorded events"));
const statusRows = addObservationRows($("status-rows"), statuses, true);
$("status-list").hidden = statuses.length === 0;
set("status-caption", statuses.length + (statuses.length === 1 ? " valid synthetic observation" : " valid synthetic observations"));
if (hasTrack) {
  const points = trackSegments.reduce((sum, segment) => sum + segment.length, 0);
  const place = point => format(point.lat, 6) + "° lat, " + format(point.lon, 6) + "° lon at " + elapsed(point.time);
  set("map-summary", "Track of " + points + " points in " + trackSegments.length
    + (trackSegments.length === 1 ? " segment" : " segments") + ". Latitude " + format(south, 6) + "° to "
    + format(north, 6) + "°; longitude " + format(longitudeNear(west, 0), 6) + "° eastward to "
    + format(longitudeNear(east, 0), 6) + "°. Starts " + place(trackSegments[0][0]) + "; ends "
    + place(trackSegments.at(-1).at(-1)) + ".");
}
$("no-track").hidden = hasTrack;
$("map-view").hidden = !hasTrack;
$("timeline").addEventListener("input", event => setCursor(Number(event.target.value)));
$("timeline").addEventListener("keydown", event => timeKey(event, true));
$("zoom-in").addEventListener("click", () => zoomWindow(.5));
$("zoom-out").addEventListener("click", () => zoomWindow(2));
$("earlier").addEventListener("click", () => panWindow(-1));
$("later").addEventListener("click", () => panWindow(1));
// The sticky table header must not cover the focused control (WCAG 2.4.11).
for (const box of document.querySelectorAll(".table-scroll")) {
  box.addEventListener("focusin", event => {
    if (event.target === box) return;
    const covered = box.querySelector("thead").getBoundingClientRect().bottom - event.target.getBoundingClientRect().top;
    if (covered > -5) box.scrollTop -= covered + 5;
  });
}
$("prev").addEventListener("click", () => step(-1));
$("next").addEventListener("click", () => step(1));
$("play").addEventListener("click", () => setPlaying(!state.playing));
$("play").disabled = allStart === allEnd;
$("speed-unit").addEventListener("change", () => {
  updateSummaryTable();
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
    setWindowError("Choose an ordered window within " + elapsed(allStart) + " and " + elapsed(allEnd) + ".");
    return;
  }
  setPlaying(false);
  setSelection(start, end);
});
$("reset").addEventListener("click", () => {
  setPlaying(false);
  $("rate").value = "1";
  $("speed-unit").value = "m/s";
  updateSummaryTable();
  $("show-track").checked = true;
  $("show-events").checked = true;
  charts.sort((a, b) => a.position - b.position);
  applyOrder();
  for (const chart of charts) chart.option.checked = chart.option.defaultChecked;
  resetMap();
  setCursor(times[0]);
  setSelection(allStart, allEnd);
});
// ---- Integrity banner and data-quality list
const integrity = recording.integrity ?? { status: "unverified", message: "Bundle integrity was not checked.", files: [] };
{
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
}

function qualityItem(label, detail, time = null) {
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

{
  const list = $("quality-list");
  list.append(qualityItem("Marked telemetry gaps", String(gapCount), gapSpans.length ? gapSpans[0][0] : null));
  const shared = recording.quality[0];
  if (shared) {
    list.append(qualityItem("Sequence gaps", shared.sequence_gaps == null ? "no sequence numbers recorded"
      : String(shared.sequence_gaps), shared.longest_gap ? shared.longest_gap.start_s : null));
  }
  list.append(qualityItem("Duplicate timestamp warnings",
    String(recording.warnings.filter(warning => /duplicat/i.test(warning)).length)));
  list.append(qualityItem("Other import warnings",
    String(recording.warnings.filter(warning => /invalid|non-finite|missing|unsorted|rejected|removed|stripped/i.test(warning)).length)));
  for (const [artifact, artifactStatus] of Object.entries(recording.artifacts ?? {})) {
    list.append(qualityItem(artifact + " artifact", String(artifactStatus)));
  }
  for (const file of integrity.files ?? []) {
    const detail = file.status === "mismatch" && file.expected && file.actual
      ? "mismatch (expected " + String(file.expected).slice(0, 12) + "…, actual " + String(file.actual).slice(0, 12) + "…)"
      : String(file.status);
    list.append(qualityItem("Checksum " + file.path, detail));
  }
  set("quality-summary", "Integrity status: " + integrity.status + ". "
    + (rawLevel >= 0 ? "Raw samples are embedded in this page."
      : "This page embeds reduced traces; raw samples are not included. Summary figures come from the recorded samples.")
    + " " + recording.warnings.length + " import warning(s), " + gapCount + " marked gap(s), "
    + events.length + " recorded event(s).");
}

// ---- Search and links
$("search-form").addEventListener("submit", event => {
  event.preventDefault();
  const query = $("search-input").value.trim();
  if (!query) {
    set("search-error", "Type event text or a time such as t=12.5.");
    return;
  }
  const time = parseTimeQuery(query);
  if (time !== null) {
    set("search-error", "");
    setCursor(clamp(time, allStart, allEnd));
    return;
  }
  const needle = query.toLowerCase();
  const found = events.find(item => String(item.label).toLowerCase().includes(needle))
    ?? statuses.find(item => (item.source + " " + item.status + " " + (item.note ?? "")).toLowerCase().includes(needle));
  if (found) {
    set("search-error", "");
    setCursor(found.time);
    return;
  }
  set("search-error", "No recorded event or status matches \"" + query + "\". Try t=12.5 for a time.");
});
$("search-input").addEventListener("keydown", event => {
  if (event.key === "Escape") event.target.blur();
});

$("copy-link").addEventListener("click", async () => {
  // Write the current view into the address bar first, so the copied link returns to it.
  clearTimeout(persistTimer);
  persistTimer = null;
  const fragment = formatFragment(currentView());
  writtenFragment = fragment;
  try {
    history.replaceState(null, "", fragment);
  } catch {
    // Some browsers refuse this for local files; the link below still carries the view.
  }
  const url = location.href.split("#")[0] + fragment;
  const output = $("link-output");
  output.hidden = false;
  output.value = url;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(url);
      set("link-status", "Link copied. It holds the cursor, the time window and the visible charts.");
      return;
    }
  } catch {
    // Fall through to the visible link.
  }
  output.focus();
  output.select();
  set("link-status", "The clipboard is unavailable here; the link is shown in the text box.");
});

// With nothing focused, the arrow, Home and End keys move the cursor. Character keys are only
// shortcuts on a focused timeline, chart or map (WCAG 2.1.4).
document.addEventListener("keydown", event => {
  const target = event.target;
  if (target !== document && target !== document.body && target !== document.documentElement) return;
  if (event.ctrlKey || event.metaKey || event.altKey) return;
  if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
    event.preventDefault();
    const direction = event.key === "ArrowRight" ? 1 : -1;
    if (event.shiftKey) {
      const index = clamp(closestIndex(state.cursor, stepTimes) + direction * 10, 0, last);
      setCursor(clamp(stepTimes[index], state.start, state.end));
    } else {
      step(direction);
    }
  } else if (event.key === "Home" || event.key === "End") {
    event.preventDefault();
    goToEdge(event.key === "Home" ? -1 : 1);
  }
});

const observer = new ResizeObserver(() => {
  chartLayoutDirty = true;
  mapLayoutDirty = true;
  refresh();
});
for (const query of ["(prefers-color-scheme: light)", "(forced-colors: active)"]) {
  matchMedia(query).addEventListener("change", () => {
    readColors();
    chartLayoutDirty = true;
    mapLayoutDirty = true;
    refresh();
  });
}
observer.observe($("phase-strip"));
if (hasTrack) observer.observe(mapCanvas);
setSelection(allStart, allEnd);
// The last layout first, then whatever the link asks for.
restoreLayout();
const linked = parseFragment(location.hash, channelKeys, allStart, allEnd);
if (linked) applyView(linked);
writtenFragment = formatFragment(currentView());
writtenLayout = JSON.stringify(currentLayout());
ready = true;
addEventListener("hashchange", () => {
  const view = parseFragment(location.hash, channelKeys, allStart, allEnd);
  if (!view) return;
  writtenFragment = location.hash;
  applyView(view);
});
addEventListener("pagehide", () => {
  if (persistTimer !== null) persist();
});
// Loading the page is not a change to announce.
announced = announcementText();
// Test and benchmark hooks: charts have been drawn to their canvases, then the first frame is presented.
performance.mark("offline-first-plot");
requestAnimationFrame(() => requestAnimationFrame(() => performance.mark("offline-first-frame")));
