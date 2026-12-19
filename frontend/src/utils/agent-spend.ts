/**
 * What an agent's spend figure means, decided once for every view.
 *
 * The server withholds cost from a reader without `view_cost`, but the
 * console does not rely on that alone: an older server, a cached page, a
 * reply that arrives after a permission change or an event payload may
 * still carry a figure. A reader who may not see cost gets no amount, no
 * order by amount and no subscription estimate, whatever the data holds.
 *
 * For a reader who may, a missing price is not a zero: `estimated_cost` is
 * null when every request is unpriced, and `cost_unpriced_requests` counts
 * the requests a figure leaves out. A real zero stays `$0.00`.
 */

import type { GatewayTokenUsage } from '../types';

/** Keys that carry spend on an agent summary or a flow's run stats. */
const COST_KEY = /cost|spend|price|pricing|subscription|billing|budget/i;

export type AgentSpend =
  /** The reader may not see cost (permission, scope or server refusal). */
  | { kind: 'withheld' }
  /**
   * A priced figure. `unpriced` counts requests it leaves out; null when the
   * server could not check coverage yet, undefined from an older server.
   */
  | { kind: 'amount'; value: number; unpriced?: number | null }
  /** Requests ran but none has a price: unknown, not zero. */
  | { kind: 'unpriced'; count: number | null }
  /** No figure and no reason given. */
  | { kind: 'unknown' };

interface SpendSource {
  total_requests?: number | null;
  successful_requests?: number | null;
  failed_requests?: number | null;
  token_usage?: Partial<GatewayTokenUsage> | null;
  estimated_cost?: unknown;
  cost_withheld?: boolean;
  is_shared?: boolean;
  usage_computed?: boolean;
  cost_unpriced_requests?: number | null;
}

// Older summaries sum missing prices as zero. Check each direction
// independently because an omitted alias can also arrive as a default zero.
export function hasLegacyZero(source: SpendSource): boolean {
  const tokens = source.token_usage;
  return (
    source.estimated_cost === 0 &&
    source.cost_unpriced_requests === undefined &&
    [
      source.total_requests,
      source.successful_requests,
      source.failed_requests,
      tokens?.total_tokens,
      tokens?.input_tokens,
      tokens?.prompt_tokens,
      tokens?.output_tokens,
      tokens?.completion_tokens,
      tokens?.cache_read_tokens,
      tokens?.cache_write_tokens,
      tokens?.uncached_input_tokens,
    ].some((count) => (count ?? 0) > 0)
  );
}

/**
 * Decide what one figure means for this reader.
 *
 * @param source The summary or run stats carrying the figure.
 * @param allowed Whether the reader may see cost here.
 * @returns The spend to show.
 */
export function agentSpendOf(
  source: SpendSource | null | undefined,
  allowed: boolean
): AgentSpend {
  if (!allowed || source?.cost_withheld === true || source?.is_shared)
    return { kind: 'withheld' };
  if (source?.usage_computed === false) return { kind: 'unknown' };
  if (source && hasLegacyZero(source))
    return { kind: 'amount', value: 0, unpriced: null };
  const value = source?.estimated_cost;
  const unpriced = source?.cost_unpriced_requests;
  if (value === 0 && (unpriced === null || (unpriced ?? 0) > 0))
    return { kind: 'unpriced', count: unpriced ?? null };
  if (typeof value === 'number' && Number.isFinite(value))
    return { kind: 'amount', value, unpriced };
  if (typeof unpriced === 'number' && unpriced > 0)
    return { kind: 'unpriced', count: unpriced };
  if (unpriced === null && source && 'cost_unpriced_requests' in source)
    return { kind: 'unpriced', count: null };
  return { kind: 'unknown' };
}

/**
 * Sort value of a spend: amounts by value (a partial one by what is priced),
 * everything else after them and tied, so no hidden figure shapes the order.
 */
export function agentSpendSortValue(spend: AgentSpend): number {
  return spend.kind === 'amount' ? spend.value : Number.MIN_SAFE_INTEGER;
}

/** Whether a record still holds any spend key with a value. */
function carriesCost(record: Record<string, unknown>): boolean {
  return Object.entries(record).some(
    ([key, value]) =>
      key !== 'cost_withheld' &&
      COST_KEY.test(key) &&
      value !== null &&
      value !== undefined &&
      value !== false
  );
}

/**
 * Copy an agent summary without any spend, marked withheld.
 *
 * Returns the same object when it carries nothing to remove, so callers can
 * tell whether state changed.
 */
export function withholdAgentCost<T extends object>(agent: T): T {
  const record = agent as Record<string, unknown>;
  if (record.cost_withheld === true && !carriesCost(record)) return agent;
  const copy: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(record))
    if (!COST_KEY.test(key)) copy[key] = value;
  copy.estimated_cost = null;
  copy.cost_unpriced_requests = null;
  copy.subscription_usage = null;
  copy.subscription_usage_computed = false;
  copy.cost_withheld = true;
  return copy as T;
}

/**
 * Copy a flow summary without spend or tokens in its run stats, marked withheld.
 *
 * Returns the same object when there is nothing to remove.
 */
export function withholdFlowCost<T extends object>(flow: T): T {
  const record = flow as Record<string, unknown>;
  const stats = record.execution_stats as Record<string, unknown> | undefined;
  const statsCarry =
    !!stats && (carriesCost(stats) || stats.token_usage != null);
  if (record.cost_withheld === true && !statsCarry && !carriesCost(record))
    return flow;
  const copy: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(record))
    if (!COST_KEY.test(key)) copy[key] = value;
  if (stats) {
    const kept: Record<string, unknown> = {};
    for (const [key, value] of Object.entries(stats))
      if (key !== 'token_usage' && !COST_KEY.test(key)) kept[key] = value;
    copy.execution_stats = kept;
  }
  copy.cost_withheld = true;
  return copy as T;
}

interface AggregateSource {
  estimated_cost?: number | null;
  unpriced_requests?: number | null;
  token_usage?: { total_tokens?: number | null } | null;
}

/**
 * The spend of a usage aggregate (agent detail). Its `estimated_cost` sums
 * priced requests only, so a zero with unpriced requests is unknown, not
 * free, and a figure with some is a lower bound.
 */
export function aggregateSpend(aggregate: AggregateSource): AgentSpend {
  const cost = aggregate.estimated_cost;
  const unpriced = aggregate.unpriced_requests;
  if (
    (cost == null || cost === 0) &&
    typeof unpriced === 'number' &&
    unpriced > 0
  )
    return { kind: 'unpriced', count: unpriced };
  if ((cost == null || cost === 0) && unpriced === null)
    return { kind: 'unpriced', count: null };
  if (typeof cost !== 'number' || !Number.isFinite(cost))
    return { kind: 'unknown' };
  return { kind: 'amount', value: cost, unpriced };
}

/**
 * Plain words for a spend: the visible text and a fuller title.
 *
 * @param spend The spend to describe.
 * @param format Formats an amount for display.
 * @param exact Formats an amount exactly, for the title.
 */
export function spendWords(
  spend: AgentSpend,
  format: (value: number) => string,
  exact: (value: number) => string
): { text: string; title: string } {
  if (spend.kind === 'amount') {
    if (typeof spend.unpriced === 'number' && spend.unpriced > 0)
      return {
        text: `≥ ${format(spend.value)}`,
        title: `${exact(spend.value)} priced; leaves out ${spend.unpriced.toLocaleString()} unpriced ${spend.unpriced === 1 ? 'request' : 'requests'}`,
      };
    if (spend.unpriced === null && spend.value === 0)
      return {
        text: `${format(0)} · Coverage unknown`,
        title: 'Reported zero · Price coverage unknown',
      };
    if (spend.unpriced === null)
      return {
        text: `≥ ${format(spend.value)}`,
        title: `${exact(spend.value)}; price coverage not checked yet`,
      };
    return { text: format(spend.value), title: exact(spend.value) };
  }
  if (spend.kind === 'unpriced')
    return {
      text: 'Unpriced',
      title:
        spend.count === null
          ? 'No price recorded yet; coverage not checked'
          : `${spend.count.toLocaleString()} ${spend.count === 1 ? 'request has' : 'requests have'} no price`,
    };
  return {
    text: '—',
    title:
      spend.kind === 'withheld' ? 'Cost not shown to you' : 'No spend recorded',
  };
}

/** One model's usage row as the agent detail Models tab reads it. */
interface ModelUsageSource {
  request_count?: number | null;
  estimated_cost?: number | null;
  unpriced_request_count?: number | null;
  zero_priced_request_count?: number | null;
  /** Null or absent when the server did not check price coverage. */
  subscription_request_count?: number | null;
}

export type ModelSpend =
  | { kind: 'withheld' }
  /** Usage was read and this model has none in the range. */
  | { kind: 'none' }
  /** A figure. `unpriced` > 0 makes it a lower bound; null: not checked. */
  | {
      kind: 'amount';
      value: number;
      unpriced: number | null;
      subscription: number;
    }
  /** Requests ran and none has a price. */
  | { kind: 'unpriced'; count: number; requests: number }
  /** Every request with tokens was covered by a subscription. */
  | { kind: 'subscription'; count: number }
  /** No figure and coverage not checked: not free, not known unpriced. */
  | { kind: 'unknown' };

/**
 * Decide what one model's spend means for this reader.
 *
 * @param usage The model's usage row, or null when it has none.
 * @param allowed Whether the reader may see cost here.
 * @param loaded Whether the per-model usage was read for this reader.
 */
export function modelSpendOf(
  usage: ModelUsageSource | null | undefined,
  allowed: boolean,
  loaded: boolean
): ModelSpend {
  if (!allowed) return { kind: 'withheld' };
  if (!usage) return loaded ? { kind: 'none' } : { kind: 'unknown' };
  const raw = usage.estimated_cost;
  const value = typeof raw === 'number' && Number.isFinite(raw) ? raw : null;
  const checked =
    usage.subscription_request_count !== null &&
    usage.unpriced_request_count != null;
  if (!checked)
    return value !== null && value > 0
      ? { kind: 'amount', value, unpriced: null, subscription: 0 }
      : { kind: 'unknown' };
  const unpriced = Math.max(0, Number(usage.unpriced_request_count ?? 0));
  const subscription = Number(usage.subscription_request_count ?? 0);
  const zero = Math.max(0, Number(usage.zero_priced_request_count ?? 0));
  const requests = Math.max(0, Number(usage.request_count ?? 0));
  if ((value ?? 0) === 0 && unpriced > 0)
    return { kind: 'unpriced', count: unpriced, requests };
  // A cancellation can still contribute a recorded $0 without raising a
  // price question. Only claim coverage for the whole group when it is known.
  if (
    (value ?? 0) === 0 &&
    subscription > 0 &&
    subscription === requests &&
    zero === 0
  )
    return { kind: 'subscription', count: subscription };
  if (value === null) return { kind: 'unknown' };
  return { kind: 'amount', value, unpriced, subscription };
}

/**
 * Visible words for a model's spend: the figure, a short note that stays on
 * screen (narrow screens have no hover) and a fuller title.
 */
export function modelSpendWords(
  spend: ModelSpend,
  format: (value: number) => string,
  exact: (value: number) => string
): { text: string; note: string; title: string } {
  const requests = (n: number) =>
    `${n.toLocaleString()} ${n === 1 ? 'request' : 'requests'}`;
  switch (spend.kind) {
    case 'withheld':
      return { text: '', note: '', title: 'Cost not shown to you' };
    case 'none':
      return {
        text: 'No use',
        note: '',
        title: 'No requests in this range',
      };
    case 'unknown':
      return {
        text: 'Spend unknown',
        note: 'price coverage not checked',
        title: 'No priced figure, and price coverage was not checked',
      };
    case 'unpriced':
      return {
        text: 'Unpriced',
        note:
          spend.requests > spend.count
            ? `${spend.count.toLocaleString()} of ${requests(spend.requests)} have no price`
            : `${requests(spend.count)} with no price`,
        title: `${requests(spend.count)} ${spend.count === 1 ? 'has' : 'have'} no price, so the spend is not known`,
      };
    case 'subscription':
      return {
        text: 'Covered by subscription',
        note: '',
        title: `${requests(spend.count)} covered by a subscription; no metered spend`,
      };
    case 'amount': {
      if (spend.unpriced === null)
        return {
          text: `≥ ${format(spend.value)}`,
          note: 'price coverage not checked',
          title: `${exact(spend.value)}; price coverage not checked`,
        };
      const notes: string[] = [];
      const titles = [exact(spend.value)];
      if (spend.unpriced > 0) {
        notes.push(`leaves out ${requests(spend.unpriced)} with no price`);
        titles.push(
          `priced; leaves out ${requests(spend.unpriced)} with no price`
        );
      }
      if (spend.subscription > 0) {
        notes.push(`plus ${requests(spend.subscription)} on a subscription`);
        titles.push(
          `plus ${requests(spend.subscription)} covered by a subscription`
        );
      }
      return {
        text:
          spend.unpriced > 0 ? `≥ ${format(spend.value)}` : format(spend.value),
        note: notes.join('; '),
        title: titles.join('; '),
      };
    }
  }
}
