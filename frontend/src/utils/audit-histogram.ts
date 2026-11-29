import { normalizeTimeRangeKey, resolveTimeRange } from './time-range';

export type AuditHistogramGranularity = 'hour' | 'day' | 'month';

/** One bucket of `GET /audit-logs/histogram`. */
export interface AuditHistogramBucket {
  start: string;
  events: number;
  failures: number;
}

/** `GET /audit-logs/histogram`: both Overview histograms on one axis. */
export interface AuditHistogramResponse {
  granularity: AuditHistogramGranularity;
  buckets: AuditHistogramBucket[];
}

/**
 * The bucket size for a page range: hours up to a day, months for a year,
 * days in between, so each histogram has enough bars to show a burst and
 * few enough to read on a phone.
 */
export function auditHistogramGranularity(
  key: string
): AuditHistogramGranularity {
  const normalized = normalizeTimeRangeKey(key);
  if (normalized === 'today' || normalized === 'last-24h') return 'hour';
  if (normalized === 'this-year' || normalized === 'last-365') return 'month';
  return 'day';
}

/**
 * The histogram request for the page range: the same window every other
 * figure on the page reads. `all` has no lower bound to draw from, so it
 * asks for nothing and the cards show no chart.
 */
export function auditHistogramRequest(
  key: string,
  now: Date = new Date()
): {
  startDate: string;
  endDate: string;
  granularity: AuditHistogramGranularity;
} | null {
  const normalized = normalizeTimeRangeKey(key);
  if (!normalized || normalized === 'all') return null;
  const window = resolveTimeRange(normalized, now);
  if (!window.startDate || !window.endDate) return null;
  return {
    startDate: window.startDate,
    endDate: window.endDate,
    granularity: auditHistogramGranularity(normalized),
  };
}
