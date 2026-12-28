// Data access for the review page (ADR 0001, page_version 2). The generator decides what the
// browser receives: every channel carries one or more levels of {t, v, gaps}, coarsest first.
// Level "raw" holds every recorded sample and shares run.timeline; it is only present when the
// page stayed within its size budget. Summaries and data-quality figures are computed by the
// generator from the raw samples. The browser never parses recording files.
import { lowerBound } from "./format";

export interface LevelInfo { method: string; bins: number | null; multiplier?: number | null; points?: number }
export interface EmbeddedLevel { t?: number[]; v: (number | null)[]; gaps?: number[] }
export interface Level { t: number[]; v: (number | null)[]; gaps: Set<number> }
export interface Summary {
  valid: number; missing: number; min: number | null; min_time_s: number | null;
  max: number | null; max_time_s: number | null; mean: number | null;
}
export interface Channel {
  key: string; label: string; unit?: string; summary: Summary; levels: Level[];
}
export interface Run {
  title: string;
  records: number;
  start_s: number;
  end_s: number;
  origin_us: number | string;
  timeline: { t: number[]; sequences: (number | string | null)[]; gaps: number[] } | null;
  gap_spans: [number, number][];
  levels: LevelInfo[];
  channels: Channel[];
  quality: any[];
  notes: string[];
  warnings: string[];
  [key: string]: any;
}

// Raw levels share the run's timeline; every level gets its gap breaks as a Set.
export function normalizeRun(run: any): Run {
  for (const channel of run.channels) {
    channel.levels = channel.levels.map((level: EmbeddedLevel) => level.t
      ? { t: level.t, v: level.v, gaps: new Set(level.gaps ?? []) }
      : { t: run.timeline.t, v: level.v, gaps: new Set(run.timeline.gaps) });
  }
  return run as Run;
}

export function rawEmbedded(run: Pick<Run, "levels">): boolean {
  return run.levels.some(level => level.method === "raw");
}

export function sortedUnique(arrays: ArrayLike<number>[]): number[] {
  const all = new Float64Array(arrays.reduce((sum, array) => sum + array.length, 0));
  let offset = 0;
  for (const array of arrays) {
    all.set(array, offset);
    offset += array.length;
  }
  all.sort();
  const unique: number[] = [];
  for (const time of all) if (unique.length === 0 || unique[unique.length - 1] !== time) unique.push(time);
  return unique;
}

// Without raw samples, the cursor steps through every kept time of the finest level.
export function runTimes(run: Run): number[] {
  if (run.timeline) return run.timeline.t;
  const unique = sortedUnique(run.channels.map(channel => channel.levels[channel.levels.length - 1].t));
  return unique.length ? unique : [run.start_s];
}

export function levelName(level: LevelInfo): string {
  return level.method === "raw" ? "raw samples" : level.method.toUpperCase() + " " + level.bins + " columns";
}

// The coarsest level that still gives at least one column per device pixel in the window.
export function chooseLevel(levels: LevelInfo[], runStart: number, runEnd: number,
  windowStart: number, windowEnd: number, pixels: number): number {
  const length = runEnd - runStart;
  const fraction = length > 0 ? (windowEnd - windowStart) / length : 1;
  for (let index = 0; index < levels.length; index++) {
    const { bins } = levels[index];
    if (bins == null || bins * fraction >= pixels) return index;
  }
  return levels.length - 1;
}

export function nearestIndex(times: ArrayLike<number>, target: number): number {
  if (times.length === 0) return -1;
  const right = lowerBound(times, target);
  if (right === 0) return 0;
  if (right >= times.length) return times.length - 1;
  return target - times[right - 1] <= times[right] - target ? right - 1 : right;
}

// At most maxRows evenly spaced rows of a series, always ending with its last point.
export function tableSample(series: { t: ArrayLike<number>; v: ArrayLike<number | null> }, from: number, to: number,
  maxRows = 250): { t: number; v: number | null }[] {
  const count = to - from;
  if (count <= 0) return [];
  const step = Math.max(1, Math.ceil(count / maxRows));
  const rows: { t: number; v: number | null }[] = [];
  for (let index = from; index < to; index += step) rows.push({ t: series.t[index], v: series.v[index] });
  if (rows[rows.length - 1].t !== series.t[to - 1]) rows.push({ t: series.t[to - 1], v: series.v[to - 1] });
  return rows;
}
