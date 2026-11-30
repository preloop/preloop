import { timeRangeComparisonLabel } from './time-range';

/**
 * The change against the previous window, in the Usage card's words.
 *
 * Usage, Delivery and anything else on the Overview that compares with "the
 * previous window" say it the same way: "▲ 12% vs prior month", "▼ 3% vs
 * prior 30d", "No change vs prior week". There is no delta when the prior
 * window has nothing to compare with: "up 100% from nothing" is noise, not
 * news. The arrow is the only marker; it is not coloured, because a change
 * is information and not an alarm.
 */
export function periodChange(current: number, prior: number): number | null {
  if (!Number.isFinite(prior) || prior <= 0) return null;
  return Math.round(((current - prior) / prior) * 100);
}

/** "▲ 12%", "▼ 3%" or "No change"; null without a prior figure. */
export function periodChangeShort(
  current: number,
  prior: number
): string | null {
  const change = periodChange(current, prior);
  if (change == null) return null;
  if (change === 0) return 'No change';
  return `${change > 0 ? '▲' : '▼'} ${Math.abs(change)}%`;
}

/** "▲ 12% vs prior month"; null without a prior figure. */
export function periodDeltaText(
  current: number,
  prior: number,
  range: string
): string | null {
  const short = periodChangeShort(current, prior);
  if (short == null) return null;
  return `${short} vs ${timeRangeComparisonLabel(range)}`;
}
