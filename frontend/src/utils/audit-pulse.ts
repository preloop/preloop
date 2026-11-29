/**
 * The Overview pulse band: types for `GET /audit-logs/pulse`, the link a bar
 * opens, where the "new source" markers sit, and the shared time axis.
 *
 * Kept free of Lit so each rule is a plain function a test can call.
 */

/**
 * The outcomes a failures bar counts, spelled the way the grouped audit
 * filter matches them. This is `PULSE_FAILURE_STATUSES` in
 * `preloop/models/crud/audit_pulse.py` (a standalone policy denial is
 * grouped as `deny`), so every row a bar counts is on the page it opens.
 */
export const PULSE_FAILURE_OUTCOMES = [
  'failed',
  'failure',
  'error',
  'upstream_error',
  'deny',
  'denied',
  'budget_denied',
] as const;

export const PULSE_WINDOWS = ['10m', '1h', '1d', '7d'] as const;
export type PulseWindow = (typeof PULSE_WINDOWS)[number];
export const DEFAULT_PULSE_WINDOW: PulseWindow = '1h';
export const PULSE_WINDOW_STORAGE_KEY = 'overview_pulse_window';

export type PulseMarkerKind = 'agent' | 'device' | 'flow' | 'error_type';

export interface PulseBucket {
  start: string;
  events: number;
  failures: number;
}

export interface PulseMarker {
  kind: PulseMarkerKind;
  key: string;
  label: string;
  first_seen: string;
  bucket: number;
}

export interface PulseResponse {
  window: PulseWindow;
  bucket_seconds: number;
  start: string;
  end: string;
  buckets: PulseBucket[];
  markers: PulseMarker[];
  events_total: number;
  failures_total: number;
}

/** "the last hour", for the meta line and the empty state. */
export const PULSE_WINDOW_PHRASE: Record<PulseWindow, string> = {
  '10m': 'the last 10 minutes',
  '1h': 'the last hour',
  '1d': 'the last 24 hours',
  '7d': 'the last 7 days',
};

export function isPulseWindow(value: unknown): value is PulseWindow {
  return (
    typeof value === 'string' &&
    (PULSE_WINDOWS as readonly string[]).includes(value)
  );
}

/** The server sends UTC; a value without an offset is read as UTC too. */
export function parseUtc(value: string): Date {
  return new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(value) ? value : `${value}Z`);
}

/** The [since, until) instants of one bucket. */
export function bucketRange(
  bucket: PulseBucket,
  bucketSeconds: number
): { since: Date; until: Date } {
  const since = parseUtc(bucket.start);
  return { since, until: new Date(since.getTime() + bucketSeconds * 1000) };
}

/**
 * The Audit page narrowed to one bucket. A failures bar also carries every
 * failure outcome the bar counted, so the page opens on the same rows.
 */
export function pulseSliceHref(
  bucket: PulseBucket,
  bucketSeconds: number,
  series: 'events' | 'failures'
): string {
  const { since, until } = bucketRange(bucket, bucketSeconds);
  const params = new URLSearchParams();
  params.set('since', since.toISOString());
  params.set('until', until.toISOString());
  if (series === 'failures') {
    for (const outcome of PULSE_FAILURE_OUTCOMES) {
      params.append('outcome', outcome);
    }
    params.set('outcome_match', 'any');
  }
  return `/console/audit?${params}`;
}

const MARKER_NOUN: Record<PulseMarkerKind, string> = {
  agent: 'New agent',
  device: 'New device',
  flow: 'New flow',
  error_type: 'New error',
};

/** "New agent: Release bot". */
export function markerText(marker: PulseMarker): string {
  return `${MARKER_NOUN[marker.kind]}: ${marker.label}`;
}

/** Where a marker leads: the object when it has a page, else its bucket. */
export function markerHref(
  marker: PulseMarker,
  data: Pick<PulseResponse, 'buckets' | 'bucket_seconds'>
): string {
  if (marker.kind === 'agent') {
    return `/console/agents/${encodeURIComponent(marker.key)}`;
  }
  if (marker.kind === 'flow') {
    return `/console/flows/${encodeURIComponent(marker.key)}`;
  }
  const bucket = data.buckets[marker.bucket];
  if (!bucket) return '/console/audit';
  return pulseSliceHref(
    bucket,
    data.bucket_seconds,
    marker.kind === 'error_type' ? 'failures' : 'events'
  );
}

export interface PlacedMarker {
  marker: PulseMarker;
  /** Horizontal centre of its bucket, 0..100. */
  left: number;
  /** 0 for the top lane, 1 for the second. */
  lane: number;
  /** The label grows leftwards from the tick when it would overflow. */
  alignEnd: boolean;
  /** Markers folded into this one because no lane had room. */
  more: PulseMarker[];
}

/**
 * Lay markers out in at most `lanes` rows so labels do not overlap.
 *
 * Each label is assumed `labelWidth` px wide. A marker takes the first lane
 * whose previous label ends before it starts; when every lane is taken it
 * folds into the last placed marker as "+N", so a burst of new sources reads
 * as one mark with a count rather than a smear.
 */
export function placeMarkers(
  markers: PulseMarker[],
  bucketCount: number,
  chartWidth: number,
  labelWidth = 168,
  lanes = 2
): PlacedMarker[] {
  if (bucketCount <= 0 || markers.length === 0) return [];
  const width = Math.max(chartWidth, 1);
  const sorted = [...markers].sort(
    (a, b) => a.bucket - b.bucket || a.first_seen.localeCompare(b.first_seen)
  );
  const laneEnds: number[] = new Array(lanes).fill(-Infinity);
  const placed: PlacedMarker[] = [];
  for (const marker of sorted) {
    const bucket = Math.min(Math.max(marker.bucket, 0), bucketCount - 1);
    const left = ((bucket + 0.5) / bucketCount) * 100;
    const x = (left / 100) * width;
    const alignEnd = x + labelWidth > width;
    const from = alignEnd ? x - labelWidth : x;
    const to = alignEnd ? x : x + labelWidth;
    const lane = laneEnds.findIndex((end) => end + 8 <= from);
    if (lane === -1) {
      const host = placed[placed.length - 1];
      if (host) host.more.push(marker);
      continue;
    }
    laneEnds[lane] = to;
    placed.push({ marker, left, lane, alignEnd, more: [] });
  }
  return placed;
}

/** Five evenly spaced tick labels for the shared time axis. */
export function axisTicks(
  data: Pick<PulseResponse, 'window' | 'start' | 'end'>,
  locale?: string
): { left: number; label: string }[] {
  const start = parseUtc(data.start).getTime();
  const end = parseUtc(data.end).getTime();
  const fmt = (time: number): string => {
    const date = new Date(time);
    return data.window === '7d'
      ? date.toLocaleDateString(locale, { weekday: 'short', day: 'numeric' })
      : date.toLocaleTimeString(locale, { hour: '2-digit', minute: '2-digit' });
  };
  return [0, 25, 50, 75, 100].map((left) => ({
    left,
    label: left === 100 ? 'now' : fmt(start + ((end - start) * left) / 100),
  }));
}

/** "14:02 to 14:04" or "Mon 23, 04:00 to 08:00", for a bar's label. */
export function bucketLabel(
  bucket: PulseBucket,
  bucketSeconds: number,
  locale?: string
): string {
  const { since, until } = bucketRange(bucket, bucketSeconds);
  const time = (d: Date) =>
    d.toLocaleTimeString(locale, { hour: '2-digit', minute: '2-digit' });
  if (bucketSeconds >= 3600) {
    const day = since.toLocaleDateString(locale, {
      weekday: 'short',
      day: 'numeric',
    });
    return `${day}, ${time(since)} to ${time(until)}`;
  }
  return `${time(since)} to ${time(until)}`;
}
