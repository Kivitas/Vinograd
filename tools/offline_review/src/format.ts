// Pure helpers for the offline review page. No DOM access: unit-testable in Node
// (src/unit.test.ts, and tests/test_offline_features.py bundles this module on its own).

export function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value));
}

export function lowerBound<T>(items: ArrayLike<T>, target: number, timeOf: (item: T) => number = (value: any) => value): number {
  let start = 0;
  let end = items.length;
  while (start < end) {
    const middle = Math.floor((start + end) / 2);
    if (timeOf(items[middle]) < target) start = middle + 1;
    else end = middle;
  }
  return start;
}

export function upperBound<T>(items: ArrayLike<T>, target: number, timeOf: (item: T) => number = (value: any) => value): number {
  let start = 0;
  let end = items.length;
  while (start < end) {
    const middle = Math.floor((start + end) / 2);
    if (timeOf(items[middle]) <= target) start = middle + 1;
    else end = middle;
  }
  return start;
}

// ---- Saved layouts (docs/offline/user-guide.md, "Saved layouts") ----

export const LAYOUT_FORMAT = "vinograd-layout";
export const LAYOUT_VERSION = 1;
export const LAYOUT_LIMIT = 65536;
export const SPEED_UNITS = ["m/s", "km/h"];

export interface LayoutChannel { key: string; shown: boolean }
export interface Layout {
  format: typeof LAYOUT_FORMAT;
  version: typeof LAYOUT_VERSION;
  channels: LayoutChannel[];
  window: { start_s: number; end_s: number };
  // Optional: the vertical speed unit and the map layers.
  speed_unit?: string;
  map?: { track: boolean; events: boolean };
}
export type LayoutResult = { layout: Layout } | { error: string };

const REQUIRED_KEYS = ["format", "version", "channels", "window"];
const OPTIONAL_KEYS = ["speed_unit", "map"];

function isObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function hasExactly(value: unknown, keys: string[]): value is Record<string, unknown> {
  return isObject(value) && Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key));
}

// Accept exactly the documented shape; anything else is refused with a reason.
export function parseLayout(text: unknown): LayoutResult {
  const refuse = (error: string): LayoutResult => ({ error });
  if (typeof text !== "string" || text.length > LAYOUT_LIMIT) return refuse("The layout file is too large.");
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    return refuse("The layout file is not valid JSON.");
  }
  if (!isObject(data) || data.format !== LAYOUT_FORMAT) return refuse("This is not a Vinograd layout file.");
  if (data.version !== LAYOUT_VERSION) {
    const found = String(JSON.stringify(data.version)).slice(0, 40);
    return refuse("Unsupported layout version " + found + ". This viewer reads version " + LAYOUT_VERSION + ".");
  }
  const keys = Object.keys(data);
  if (!REQUIRED_KEYS.every(key => Object.hasOwn(data, key))
      || !keys.every(key => REQUIRED_KEYS.includes(key) || OPTIONAL_KEYS.includes(key))) {
    return refuse("The layout has missing or unknown fields.");
  }
  const { channels, window: span } = data;
  if (!Array.isArray(channels) || channels.length > 200) return refuse("The layout channel list is invalid.");
  const seen = new Set<string>();
  for (const item of channels) {
    if (!hasExactly(item, ["key", "shown"]) || typeof item.key !== "string" || !/^[A-Za-z0-9_]{1,64}$/.test(item.key)
        || typeof item.shown !== "boolean" || seen.has(item.key)) {
      return refuse("The layout channel list is invalid.");
    }
    seen.add(item.key);
  }
  if (!hasExactly(span, ["start_s", "end_s"]) || typeof span.start_s !== "number" || typeof span.end_s !== "number"
      || !Number.isFinite(span.start_s) || !Number.isFinite(span.end_s) || span.start_s > span.end_s) {
    return refuse("The layout time window is invalid.");
  }
  if (Object.hasOwn(data, "speed_unit") && !SPEED_UNITS.includes(data.speed_unit as string)) {
    return refuse("The layout speed unit is invalid.");
  }
  if (Object.hasOwn(data, "map")) {
    const map = data.map;
    if (!hasExactly(map, ["track", "events"]) || typeof map.track !== "boolean" || typeof map.events !== "boolean") {
      return refuse("The layout map settings are invalid.");
    }
  }
  return { layout: data as unknown as Layout };
}

// ---- Deep links in the URL fragment: #t0=<start>&t1=<end>&c=<cursor>&ch=<key>,<key> ----

export interface View { start?: number; end?: number; cursor?: number; channels?: string[] }

// Read t0, t1, c and ch from a URL fragment and nothing else. Values are only ever numbers or
// keys from the recording, so no text from the URL can reach the page.
export function parseFragment(hash: unknown, keys: string[], first: number, final: number): View | null {
  if (typeof hash !== "string" || hash.length > 4096 || hash[0] !== "#") return null;
  const fields = new Map<string, string>();
  for (const part of hash.slice(1).split("&")) {
    const at = part.indexOf("=");
    const name = part.slice(0, at);
    if (at > 0 && ["t0", "t1", "c", "ch"].includes(name) && !fields.has(name)) fields.set(name, part.slice(at + 1));
  }
  const number = (name: string): number | null => {
    const text = fields.get(name);
    if (text == null || !/^-?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$/.test(text)) return null;
    const value = Number(text);
    return Number.isFinite(value) ? Math.min(final, Math.max(first, value)) : null;
  };
  const view: View = {};
  const start = number("t0");
  const end = number("t1");
  if (start !== null && end !== null && start <= end) Object.assign(view, { start, end });
  const cursor = number("c");
  if (cursor !== null) view.cursor = cursor;
  const list = fields.get("ch");
  if (list != null) {
    const channels = [...new Set(list.split(",").filter(key => keys.includes(key)))];
    if (channels.length || list === "") view.channels = channels;
  }
  return Object.keys(view).length ? view : null;
}

export function formatFragment({ start, end, cursor, channels }: Required<View>): string {
  return "#t0=" + start + "&t1=" + end + "&c=" + cursor + "&ch=" + channels.join(",");
}

// Time search: "t=12.5" (or "t = 12.5") jumps to an elapsed time.
export function parseTimeQuery(query: string): number | null {
  const match = /^t\s*=\s*(-?\d+(?:\.\d+)?)$/i.exec(query.trim());
  return match ? Number(match[1]) : null;
}

export function sortTableRows<T>(rows: T[], valueOf: (row: T) => string | number | null, descending: boolean): T[] {
  const direction = descending ? -1 : 1;
  return [...rows].sort((a, b) => {
    const left = valueOf(a);
    const right = valueOf(b);
    if (left === right) return 0;
    if (left === null) return 1;
    if (right === null) return -1;
    if (typeof left === "number" && typeof right === "number") return (left - right) * direction;
    return String(left).localeCompare(String(right)) * direction;
  });
}
