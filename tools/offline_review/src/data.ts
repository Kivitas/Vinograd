// Data access for the review page: raw samples when embedded, otherwise the
// export-time M4 levels (coarsest first). The browser never parses files.

export interface LevelChannel {
  t: number[];
  v: (number | null)[];
}

export interface Level {
  columns: number;
  channels: Record<string, LevelChannel>;
}

export interface Recording {
  title?: string;
  raw_embedded?: boolean;
  times?: number[];
  channels?: { key: string; label: string; unit?: string; samples?: (number | null)[] }[];
  levels?: Level[];
  summary?: Record<string, any>;
  integrity?: { status: string; message?: string; files?: any[] };
  gaps?: boolean[];
  compare?: any;
  [key: string]: any;
}

export const BASE_COLUMNS = 1000;

export function rawEmbedded(recording: Recording): boolean {
  return recording.raw_embedded !== false
    && Array.isArray(recording.times) && recording.times.length > 0
    && Array.isArray(recording.channels)
    && recording.channels.some(channel => Array.isArray(channel.samples) && channel.samples.length > 0);
}

export function reducedTimeline(recording: Recording): number[] {
  const level = recording.levels && recording.levels[0];
  if (!level || !level.channels) return [];
  const times = new Set<number>();
  for (const key of Object.keys(level.channels)) {
    for (const t of level.channels[key].t) times.add(t);
  }
  return [...times].sort((a, b) => a - b);
}

export function chooseLevel(levels: Level[] | undefined, visibleFraction: number): Level | null {
  if (!levels || levels.length === 0) return null;
  const fraction = Math.max(1e-6, Math.min(1, Number.isFinite(visibleFraction) ? visibleFraction : 1));
  const wanted = Math.ceil(BASE_COLUMNS / fraction);
  let best = levels[0];
  for (const level of levels) {
    if (level.columns <= wanted) best = level;
  }
  return best;
}

export function seriesFor(
  recording: Recording,
  channel: { key: string; samples?: (number | null)[] },
  visibleFraction: number,
): LevelChannel {
  if (rawEmbedded(recording)) {
    return { t: recording.times as number[], v: channel.samples as (number | null)[] };
  }
  const level = chooseLevel(recording.levels, visibleFraction);
  const entry = level && level.channels ? level.channels[channel.key] : undefined;
  return entry ? entry : { t: [], v: [] };
}

export function nearestIndex(times: number[], target: number): number {
  if (times.length === 0) return 0;
  let start = 0;
  let end = times.length;
  while (start < end) {
    const middle = Math.floor((start + end) / 2);
    if (times[middle] < target) start = middle + 1;
    else end = middle;
  }
  const right = start;
  if (right === 0) return 0;
  if (right >= times.length) return times.length - 1;
  return target - times[right - 1] <= times[right] - target ? right - 1 : right;
}

export function tableSample(series: LevelChannel, maxRows = 250): { t: number; v: number | null }[] {
  const count = series.t.length;
  if (count <= maxRows) return series.t.map((t, index) => ({ t, v: series.v[index] }));
  const step = Math.ceil(count / maxRows);
  const rows: { t: number; v: number | null }[] = [];
  for (let index = 0; index < count; index += step) rows.push({ t: series.t[index], v: series.v[index] });
  if (rows[rows.length - 1].t !== series.t[count - 1]) {
    rows.push({ t: series.t[count - 1], v: series.v[count - 1] });
  }
  return rows;
}
