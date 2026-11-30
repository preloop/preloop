import { css, html, nothing } from 'lit';

/**
 * The time axis under the Overview's charts (Usage, Fleet activity,
 * Delivery): a few tick labels in one format, so a spike on any of them can
 * be dated the same way.
 *
 * Bucket starts are UTC (the server buckets with `date_trunc` in UTC, and
 * the Usage series keys its days by UTC date), so day and month ticks are
 * labelled in UTC: a UTC day labelled in a zone west of Greenwich would read
 * as the day before. Hour ticks are the reader's local clock, which is what
 * "14:00" means to them; an hour boundary is the same instant in every zone
 * the console is used in.
 */
export type AxisGranularity = 'hour' | 'day' | 'month';

/** Most tick labels an axis prints; the chart is 40px tall and card wide. */
export const MAX_AXIS_TICKS = 4;

const DAY = new Intl.DateTimeFormat('en-US', {
  month: 'short',
  day: 'numeric',
  timeZone: 'UTC',
});
const MONTH = new Intl.DateTimeFormat('en-US', {
  month: 'short',
  timeZone: 'UTC',
});
const MONTH_YEAR = new Intl.DateTimeFormat('en-US', {
  month: 'long',
  year: 'numeric',
  timeZone: 'UTC',
});
const HOUR = new Intl.DateTimeFormat('en-GB', {
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
});
const HOUR_DAY = new Intl.DateTimeFormat('en-US', {
  month: 'short',
  day: 'numeric',
});

function asDate(value: Date | string): Date {
  return value instanceof Date ? value : new Date(value);
}

/** The tick text for a bucket: "14:00", "Nov 3" or "Nov". */
export function bucketTickLabel(
  start: Date | string,
  granularity: AxisGranularity
): string {
  const at = asDate(start);
  if (Number.isNaN(at.getTime())) return '';
  if (granularity === 'hour') return HOUR.format(at);
  if (granularity === 'month') return MONTH.format(at);
  return DAY.format(at);
}

/**
 * What one bucket covers, for a tooltip: "Nov 30, 14:00 to 15:00",
 * "Nov 3 (UTC day)" or "November 2026".
 */
export function bucketRangeLabel(
  start: Date | string,
  granularity: AxisGranularity
): string {
  const at = asDate(start);
  if (Number.isNaN(at.getTime())) return '';
  if (granularity === 'hour') {
    const end = new Date(at.getTime() + 3_600_000);
    return `${HOUR_DAY.format(at)}, ${HOUR.format(at)} to ${HOUR.format(end)}`;
  }
  if (granularity === 'month') return MONTH_YEAR.format(at);
  return `${DAY.format(at)} (UTC day)`;
}

/** Which buckets get a label: the first, the last and evenly between. */
export function tickIndices(count: number, max = MAX_AXIS_TICKS): number[] {
  if (count <= 0) return [];
  if (count === 1) return [0];
  const ticks = Math.min(max, count);
  const picked = new Set<number>();
  for (let k = 0; k < ticks; k += 1) {
    picked.add(Math.round((k * (count - 1)) / (ticks - 1)));
  }
  return [...picked].sort((a, b) => a - b);
}

/**
 * Where bucket `index` sits across the chart, as a share of its width. Bars
 * are centred in their slot; a line chart's points run edge to edge.
 */
export function bucketPosition(
  index: number,
  count: number,
  placement: 'bar' | 'point'
): number {
  if (count <= 0) return 0;
  if (placement === 'bar') return (index + 0.5) / count;
  return count === 1 ? 0.5 : index / (count - 1);
}

/** The axis row: tick labels placed under their buckets. */
export function renderTimeAxis(
  starts: (Date | string)[],
  granularity: AxisGranularity,
  placement: 'bar' | 'point' = 'bar'
) {
  const indices = tickIndices(starts.length);
  if (indices.length === 0) return nothing;
  const last = indices.length - 1;
  return html`<div
    class="chart-axis"
    aria-hidden="true"
    data-testid="chart-axis"
  >
    ${indices.map((index, k) => {
      const left = (
        bucketPosition(index, starts.length, placement) * 100
      ).toFixed(2);
      // The end labels hug the frame instead of hanging off it.
      const align = k === 0 ? 'start' : k === last ? 'end' : 'middle';
      return html`<span class="chart-tick ${align}" style=${`left: ${left}%`}
        >${bucketTickLabel(starts[index], granularity)}</span
      >`;
    })}
  </div>`;
}

export const chartAxisStyles = css`
  .chart-axis {
    color: var(--console-meta-color);
    font-size: 0.6875rem;
    font-variant-numeric: tabular-nums;
    height: 1rem;
    margin-top: 2px;
    position: relative;
  }

  .chart-tick {
    position: absolute;
    top: 0;
    transform: translateX(-50%);
    white-space: nowrap;
  }

  .chart-tick.start {
    transform: none;
  }

  .chart-tick.start:not(:only-child) {
    left: 0 !important;
  }

  .chart-tick.end {
    left: auto !important;
    right: 0;
    transform: none;
  }
`;
