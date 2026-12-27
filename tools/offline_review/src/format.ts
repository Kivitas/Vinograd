// Pure helpers for the offline review page. No DOM access: unit-testable in Node.

export function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value));
}

export function lowerBound<T>(items: T[], target: number, timeOf: (item: T) => number = (value: any) => value): number {
  let start = 0;
  let end = items.length;
  while (start < end) {
    const middle = Math.floor((start + end) / 2);
    if (timeOf(items[middle]) < target) start = middle + 1;
    else end = middle;
  }
  return start;
}

export function upperBound<T>(items: T[], target: number, timeOf: (item: T) => number = (value: any) => value): number {
  let start = 0;
  let end = items.length;
  while (start < end) {
    const middle = Math.floor((start + end) / 2);
    if (timeOf(items[middle]) <= target) start = middle + 1;
    else end = middle;
  }
  return start;
}

export interface DeepLink {
  t: number | null;
  channels: string[];
  start: number | null;
  end: number | null;
}

export function parseDeepLink(hash: string): DeepLink {
  const result: DeepLink = { t: null, channels: [], start: null, end: null };
  const raw = (hash || "").replace(/^#/, "");
  if (!raw) return result;
  const params = new URLSearchParams(raw);
  const time = params.get("t");
  if (time !== null && time.trim() !== "" && Number.isFinite(Number(time))) result.t = Number(time);
  const channels = params.get("ch");
  if (channels) result.channels = channels.split(",").map(item => item.trim()).filter(Boolean);
  for (const key of ["start", "end"] as const) {
    const value = params.get(key);
    if (value !== null && value.trim() !== "" && Number.isFinite(Number(value))) result[key] = Number(value);
  }
  return result;
}

export function buildDeepLink(t: number, channels: string[], start: number | null, end: number | null): string {
  const params = new URLSearchParams();
  params.set("t", String(Math.round(t * 1e6) / 1e6));
  if (channels.length) params.set("ch", channels.join(","));
  if (start !== null && end !== null) {
    params.set("start", String(Math.round(start * 1e6) / 1e6));
    params.set("end", String(Math.round(end * 1e6) / 1e6));
  }
  return "#" + params.toString();
}

export interface Layout {
  version: 1;
  channels: string[];
  start: number | null;
  end: number | null;
  speedUnit: string;
  map: { track: boolean; events: boolean };
}

export function makeLayout(channels: string[], start: number | null, end: number | null, speedUnit: string, track: boolean, events: boolean): Layout {
  return { version: 1, channels: [...channels], start, end, speedUnit, map: { track, events } };
}

export function parseLayout(text: string): Layout {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    throw new Error("Layout file is not valid JSON.");
  }
  if (!value || typeof value !== "object") throw new Error("Layout file must be a JSON object.");
  const record = value as Record<string, unknown>;
  if (record.version !== 1) throw new Error("Unsupported layout version (expected 1).");
  if (!Array.isArray(record.channels) || !record.channels.every(item => typeof item === "string")) {
    throw new Error("Layout channels must be an array of channel keys.");
  }
  const numberOrNull = (input: unknown): number | null =>
    typeof input === "number" && Number.isFinite(input) ? input : null;
  const mapValue = (record.map && typeof record.map === "object" ? record.map : {}) as Record<string, unknown>;
  return {
    version: 1,
    channels: record.channels as string[],
    start: numberOrNull(record.start),
    end: numberOrNull(record.end),
    speedUnit: typeof record.speedUnit === "string" ? record.speedUnit : "m/s",
    map: { track: mapValue.track !== false, events: mapValue.events !== false },
  };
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
