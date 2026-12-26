/**
 * One wording for what some model use cost, on every page of the console.
 *
 * Use is billed per request (an estimate), covered by a subscription (with
 * what it would have cost at list price), or has no known price. A sum of
 * covered requests is zero, but the use was not free, so it is never shown
 * as a bare "$0.00".
 */
import { hasLegacyZero } from './agent-spend';
import { formatUsd, formatUsdExact } from './money';

/** The part a subscription paid for. */
export interface CoveredUse {
  request_count: number;
  /** Requests with a list price; null while the server has not counted them. */
  covered_requests?: number | null;
  /** What those would have cost at list price. */
  api_equivalent_cost?: number | null;
}

export interface CostFacts {
  /** Sum of the priced requests; null when none has a price. */
  amount: number | null | undefined;
  requests: number | null | undefined;
  /** Requests without a price; null when the server could not check. */
  unpriced: number | null | undefined;
  /** Requests that ended in an error; missing when the server did not say. */
  failed?: number | null;
  /** Null: nothing was covered. Undefined: the server did not say. */
  covered?: CoveredUse | null;
}

export interface CostLabel {
  kind: 'billed' | 'covered' | 'unpriced' | 'unknown';
  /** The figure or the word for it. */
  text: string;
  /** A short second line; empty when the figure says it all. */
  note: string;
  /** Exact figures in one sentence. */
  title: string;
}

const count = (n: number): string =>
  `${n.toLocaleString('en-US')} ${n === 1 ? 'request' : 'requests'}`;

/** `about $12.30 at list price`, or why there is no such figure. */
export function listPriceText(
  use: CoveredUse,
  format: (value: number) => string = formatUsd
): string {
  const { covered_requests: known, api_equivalent_cost: value } = use;
  if (known == null || value == null) return '';
  if (!known) return 'no list price';
  return `${known < use.request_count ? 'at least' : 'about'} ${format(value)} at list price`;
}

/**
 * Say what some use cost.
 *
 * @param facts Figures of one agent, session, group or period.
 * @param format Formats an amount; pages with another currency pass theirs.
 */
export function costLabel(
  facts: CostFacts,
  format: (value: number) => string = formatUsd,
  exact: (value: number) => string = formatUsdExact
): CostLabel {
  const covered = facts.covered?.request_count ? facts.covered : null;
  const amount =
    typeof facts.amount === 'number' && Number.isFinite(facts.amount)
      ? facts.amount
      : null;
  const gaps = facts.unpriced ?? 0;
  const list = covered ? listPriceText(covered, format) : '';
  const coveredTitle = covered
    ? `${count(covered.request_count)} covered by a subscription${list ? `, ${list}` : ''}. The list price is an estimate, not a bill.`
    : '';
  if (amount) {
    const partial = gaps > 0 || facts.unpriced === null;
    return {
      kind: 'billed',
      text: `${partial ? '≥ ' : ''}${format(amount)} est.`,
      note: covered ? `plus subscription${list ? `, ${list}` : ''}` : '',
      title: [
        `${exact(amount)} estimated${gaps ? `, without ${count(gaps)} that ${gaps === 1 ? 'has' : 'have'} no price` : ''}${facts.unpriced === null ? '; price coverage not checked yet' : ''}.`,
        coveredTitle,
      ]
        .filter(Boolean)
        .join(' '),
    };
  }
  // Nothing but covered use needs no sum and no price check.
  const only =
    !!covered && !gaps && (facts.requests ?? 0) <= covered.request_count;
  if (!only && (gaps > 0 || facts.unpriced === null))
    return {
      kind: 'unpriced',
      text: 'Unpriced',
      note: covered
        ? `${gaps ? `${count(gaps)}, ` : ''}plus subscription${list ? `, ${list}` : ''}`
        : '',
      title: [
        gaps
          ? `${count(gaps)} without a price.`
          : 'No price recorded yet; price coverage not checked.',
        coveredTitle,
      ]
        .filter(Boolean)
        .join(' '),
    };
  if (covered && (only || amount !== null))
    return {
      kind: 'covered',
      text: 'Covered by subscription',
      note: list,
      title: coveredTitle,
    };
  // A refused request used no tokens: it has no price, and misses none.
  if (amount === null && facts.requests && facts.failed === facts.requests)
    return {
      kind: 'billed',
      text: 'No cost',
      note:
        facts.requests === 1 ? 'the request failed' : 'every request failed',
      title: `${count(facts.requests)} failed and used no tokens.`,
    };
  if (amount === null)
    return { kind: 'unknown', text: '—', note: '', title: 'No cost recorded' };
  return {
    kind: 'billed',
    text: `${format(0)} est.`,
    note: '',
    title: facts.requests ? 'Every request had a price of zero.' : 'No use yet',
  };
}

interface UsageSummary {
  estimated_cost?: number | null;
  total_requests?: number | null;
  cost_unpriced_requests?: number | null;
  subscription_usage?: CoveredUse | null;
  subscription_usage_computed?: boolean;
}

/** Facts of an agent summary; a zero of unknown coverage is not a price. */
export function agentCostFacts(usage: UsageSummary): CostFacts {
  const legacy = hasLegacyZero(usage as Parameters<typeof hasLegacyZero>[0]);
  return {
    amount: usage.estimated_cost,
    requests: usage.total_requests,
    unpriced: legacy ? null : usage.cost_unpriced_requests,
    covered:
      usage.subscription_usage_computed === false && !usage.subscription_usage
        ? undefined
        : usage.subscription_usage,
  };
}
