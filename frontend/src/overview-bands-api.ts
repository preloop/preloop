/**
 * Reads behind the Overview's Pulse and Work delivered bands.
 *
 * Both routes are bounded server-side aggregations over one named window;
 * the page never derives the histograms from a page of rows.
 */
import { REST_API_PREFIX } from './api-path';
import { fetchWithAuth } from './api';

export type BandWindow = '10m' | '1h' | '1d' | '7d';

export const BAND_WINDOWS: { value: BandWindow; label: string }[] = [
  { value: '10m', label: '10m' },
  { value: '1h', label: '1h' },
  { value: '1d', label: '1d' },
  { value: '7d', label: '7d' },
];

export interface PulseBucket {
  start: string;
  activity: number;
  failures: number;
}

export type MarkerDimension = 'error_type' | 'agent' | 'device' | 'flow';

export interface PulseMarker {
  dimension: MarkerDimension;
  key: string;
  label: string;
  at: string;
  bucket: number;
  href: string | null;
}

export interface PulseResponse {
  window: BandWindow;
  since: string;
  until: string;
  bucket_seconds: number;
  buckets: PulseBucket[];
  markers: PulseMarker[];
  elapsed_ms: number;
}

export interface WorkRule {
  key: string;
  kind: string;
  source: string;
  label: string;
}

export interface WorkItem {
  kind: string;
  label: string;
  at: string;
  bucket: number;
  title: string;
  url: string | null;
  sources: string[];
  session_id: string | null;
  session_title: string | null;
  actor: string | null;
}

export interface WorkDeliveredResponse {
  window: BandWindow;
  since: string;
  until: string;
  bucket_seconds: number;
  rules: WorkRule[];
  totals: { kind: string; label: string; count: number }[];
  buckets: { start: string; counts: Record<string, number> }[];
  items: WorkItem[];
  truncated: boolean;
  elapsed_ms: number;
}

/** A band read failed; a 403 means the band is hidden, not broken. */
export class BandReadError extends Error {
  constructor(readonly status: number) {
    super('This could not be loaded. Retry to refresh it.');
  }
}

async function get<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetchWithAuth(`${REST_API_PREFIX}${path}`, {
    signal,
  });
  if (!response.ok) throw new BandReadError(response.status);
  return response.json();
}

export const getPulse = (
  window: BandWindow,
  signal?: AbortSignal
): Promise<PulseResponse> =>
  get(`/overview/pulse?window=${encodeURIComponent(window)}`, signal);

export const getWorkDelivered = (
  window: BandWindow,
  signal?: AbortSignal
): Promise<WorkDeliveredResponse> =>
  get(`/overview/work-delivered?window=${encodeURIComponent(window)}`, signal);

/** Axis label of a bucket start, short enough for a tick. */
export function bucketLabel(iso: string, bucketSeconds: number): string {
  const date = new Date(iso);
  if (bucketSeconds >= 6 * 3600)
    return date.toLocaleDateString(undefined, {
      weekday: 'short',
      hour: '2-digit',
    });
  return date.toLocaleTimeString(undefined, {
    hour: '2-digit',
    minute: '2-digit',
  });
}

/** "14:00 to 14:02" for a selected bucket. */
export function bucketRange(iso: string, bucketSeconds: number): string {
  const start = new Date(iso);
  const end = new Date(start.getTime() + bucketSeconds * 1000);
  const opts: Intl.DateTimeFormatOptions =
    bucketSeconds >= 3600
      ? { weekday: 'short', hour: '2-digit', minute: '2-digit' }
      : { hour: '2-digit', minute: '2-digit', second: '2-digit' };
  return `${start.toLocaleString(undefined, opts)} to ${end.toLocaleString(
    undefined,
    opts
  )}`;
}

export const MARKER_LABELS: Record<MarkerDimension, string> = {
  error_type: 'New error type',
  agent: 'New agent',
  device: 'New device',
  flow: 'New flow',
};
