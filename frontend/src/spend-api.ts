/**
 * Reads behind the new Spend page and Gateway traffic: the cumulative series,
 * grouped costs with their own count, the work behind a group, the combined
 * notice, traffic coverage and the bound reprice preview.
 *
 * Each read is independent, so the chart, the groups, the count and the
 * notice paint and fail on their own.
 */
import {
  aheadOfVisit,
  type ConsoleQuery,
  type ConsoleReadCache,
} from './console-read-cache';
import {
  extractErrorMessage,
  fetchWithAuth,
  reviewedWriteCurrent,
} from './api';
import { REST_API_PREFIX } from './api-path';
import {
  consoleSessionReady,
  consoleSessionResolving,
  currentConsoleSession,
} from './console-session';
import { hasPermission } from './permissions';
import type { CoveredUse } from './utils/cost-label';

/** Bind the mounted report to the resolved membership until it is revoked. */
export function bindSpendScope(
  load: () => void,
  clear: () => void
): () => void {
  let stopped = false;
  let release: (() => void) | undefined;
  const start = () => {
    if (stopped) return;
    const session = currentConsoleSession();
    if (!session || !hasPermission(session.permissions, 'view_cost'))
      return clear();
    const { person, effectivePerson, account, scope } = session.cache.scope;
    if (!person || !effectivePerson || !account || !scope) return clear();
    release = session.cache.onDispose(clear);
    load();
  };
  if (consoleSessionResolving()) void consoleSessionReady().then(start);
  else start();
  return () => {
    stopped = true;
    release?.();
  };
}

/** The projection version keeps answers of an older shape apart. */
const spendKey = (
  resource: string,
  filters: Record<string, string | number>
): ConsoleQuery => ({ resource, filters: { ...filters, projection: 3 } });

/** Read one region of Spend before its page opens. */
export async function primeSpend(
  cache: ConsoleReadCache,
  resource: string,
  filters: Record<string, string | number>,
  load: (signal: AbortSignal) => Promise<unknown>
): Promise<void> {
  const key = spendKey(resource, filters);
  if (!cache.disposed && !cache.peek(key))
    await cache.read(key, aheadOfVisit(load)).refresh;
}

/** Keep old report shapes out of both saved reads and in-flight refreshes. */
export function readSpend<T>(
  signal: AbortSignal,
  resource: string,
  filters: Record<string, string | number>,
  load: (signal: AbortSignal) => Promise<T>
): { hit?: T; refresh: Promise<T> } {
  const cache = currentConsoleSession()?.cache;
  if (!cache || signal.aborted)
    return {
      refresh: Promise.reject(new DOMException('Aborted', 'AbortError')),
    };
  const { hit, refresh } = cache.read<T>(
    spendKey(resource, filters),
    async (inner) => {
      try {
        return await load(inner);
      } catch (error) {
        // The shared cache already handles 401 and 403. A changed scope
        // also invalidates independent counts and all pending pages.
        if (error instanceof SpendReadError && error.status === 409)
          cache.dispose();
        throw error;
      }
    },
    signal
  );
  return { hit: hit?.value, refresh };
}

export type SpendDimension = 'person' | 'agent' | 'flow' | 'model';
export type SpendRange = 'period' | '24h' | '7d' | '30d' | '1y';
export type GroupState =
  'Actual' | 'Estimated' | 'Partial' | 'Unpriced' | 'Free' | 'Covered';

export interface SpendWindow {
  range: SpendRange | 'custom';
  start: string;
  end: string;
  prior_start: string;
  label: string;
  closed: boolean;
}

export interface SpendSelection {
  range?: SpendRange;
  /** `YYYY-MM`; wins over `range`. */
  month?: string;
  /** Exact UTC dates with an exclusive end; win over both. */
  dates?: SpendDates;
}

export interface SpendDates {
  start: string;
  end: string;
}

export interface SpendPoint {
  subscription_fees?: number | null;
  date: string;
  amount: number | null;
  cumulative: number | null;
  requests: number;
  unpriced: number;
}

export interface SpendSeries {
  subscription_fees?: import('./types').SubscriptionFees | null;
  total_cost?: number | null;
  window: SpendWindow;
  points: SpendPoint[];
  total: number;
  unpriced_requests: number;
  /** Absent from an older server. */
  volume?: {
    requests: number;
    tokens: number;
    subscription_requests: number;
    subscription_tokens: number;
  };
  last_observed: string | null;
  limit: {
    policy_id: string;
    period: string;
    limit_usd: number;
    threshold_usd: number | null;
    label: string;
  } | null;
  remaining_usd: number | null;
  limit_note: string | null;
}

export interface SpendGroup {
  key: string | null;
  label: string;
  amount: number | null;
  share: number | null;
  trend: number | null;
  trend_note: string | null;
  state: GroupState;
  requests: number;
  unpriced: number;
  free: number;
  ranked: boolean;
  note: string | null;
}

/**
 * What a subscription covered in the window, with its list price. This reads
 * stored request records, so it is its own read and never holds up the page.
 */
export async function getCoveredUse(
  window: SpendWindow,
  signal?: AbortSignal
): Promise<CoveredUse | null> {
  const params = new URLSearchParams({
    projection: 'subscription',
    start_date: window.start,
    end_date: window.end,
  });
  const body = await read<{ subscription_usage?: CoveredUse | null }>(
    '/cost/summary',
    params,
    signal
  );
  return body?.subscription_usage ?? null;
}

export interface SpendGroups {
  window: SpendWindow;
  dimension: SpendDimension;
  total_usd: number;
  unpriced_requests: number;
  groups: SpendGroup[];
  offset: number;
  limit: number;
  has_more: boolean;
}

export interface SpendWorkUnit {
  kind: 'run' | 'session' | 'request';
  id: string;
  label: string;
  href: string | null;
  cost_href: string | null;
  pull_request?: string | null;
  pull_request_url?: string | null;
  flow_id: string | null;
  flow_name: string | null;
  amount: number | null;
  requests: number;
  unpriced: number;
  retries: number;
  last_at: string | null;
}

export interface SpendWork {
  units: SpendWorkUnit[];
  total: number;
  offset: number;
  limit: number;
}

export interface SpendPriceGap {
  model_alias: string;
  ai_model_id: string | null;
  requests: number;
  first_at: string | null;
  last_at: string | null;
  fix_href: string;
}

export interface SpendBudgetNotice {
  policy_id: string;
  label: string;
  spent_usd: number;
  threshold_usd: number | null;
  limit_usd: number | null;
  level: 'warning' | 'limit';
  href: string;
}

export interface SpendAttention {
  message: string | null;
  budgets: SpendBudgetNotice[];
  price_gaps: SpendPriceGap[];
  /** The person can enter a price for these models. */
  can_set_prices?: boolean;
}

export interface TrafficCoverage {
  period_start: string;
  period_end: string;
  requests: number;
  failed: number;
  rate_limited: number;
  unpriced: number;
  unpriced_models: number;
  priced: number;
  actual: number;
  free: number;
  price_gaps: SpendPriceGap[];
  headline: string;
}

export interface RepricePreview {
  account_label?: string;
  source_changes?: Record<string, number>;
  rows_examined: number | null;
  rows_updated: number | null;
  rows_skipped: number | null;
  cost_before: number | null;
  cost_after: number | null;
  dry_run: boolean;
  preview_token?: string | null;
}

/** An HTTP failure that keeps its status, so 403 reads as no access. */
export class SpendReadError extends Error {
  constructor(
    message: string,
    readonly status: number
  ) {
    super(message);
  }
}

function selection(params: URLSearchParams, value: SpendSelection): void {
  if (value.dates) {
    params.set('start', value.dates.start);
    params.set('end', value.dates.end);
  } else if (value.month) params.set('month', value.month);
  else if (value.range) params.set('range', value.range);
}

export async function read<T>(
  path: string,
  params: URLSearchParams,
  signal?: AbortSignal
): Promise<T> {
  const query = params.toString();
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}${path}${query ? '?' + query : ''}`,
    { signal, cache: 'no-store' }
  );
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new SpendReadError(
      extractErrorMessage(body, 'Could not load Spend.'),
      response.status
    );
  }
  return response.json() as Promise<T>;
}

export function getSpendSeries(
  value: SpendSelection,
  signal?: AbortSignal
): Promise<SpendSeries> {
  const params = new URLSearchParams();
  selection(params, value);
  return read<SpendSeries>('/cost/spend/series', params, signal).then(
    (series) => {
      if (!Array.isArray(series?.points) || !series.window)
        throw new SpendReadError('Could not load Spend.', 502);
      return series;
    }
  );
}

export interface GroupQuery extends SpendSelection {
  dimension: SpendDimension;
  search?: string;
  sort?: 'amount' | 'name';
  limit?: number;
  offset?: number;
}

export function getSpendGroups(
  query: GroupQuery,
  signal?: AbortSignal
): Promise<SpendGroups> {
  const params = new URLSearchParams({ dimension: query.dimension });
  selection(params, query);
  if (query.search) params.set('search', query.search);
  if (query.sort && query.sort !== 'amount') params.set('sort', query.sort);
  params.set('limit', String(query.limit ?? 50));
  if (query.offset) params.set('offset', String(query.offset));
  return read<SpendGroups>('/cost/spend/groups', params, signal).then(
    (group) => {
      if (!Array.isArray(group?.groups))
        throw new SpendReadError('Could not load Spend.', 502);
      return group;
    }
  );
}

export interface SpendGroupCount {
  /** Rows of the table. */
  count: number;
  /** Those that are a person, agent, flow or model. */
  named: number;
}

export async function countSpendGroups(
  query: GroupQuery,
  signal?: AbortSignal
): Promise<SpendGroupCount> {
  const params = new URLSearchParams({ dimension: query.dimension });
  selection(params, query);
  if (query.search) params.set('search', query.search);
  const body = await read<{ count: number; named?: number }>(
    '/cost/spend/groups/count',
    params,
    signal
  );
  if (!Number.isSafeInteger(body?.count) || body.count < 0)
    throw new SpendReadError('Could not load the count.', 502);
  return { count: body.count, named: body.named ?? body.count };
}

export function getSpendWork(
  query: SpendSelection & {
    dimension: SpendDimension;
    key: string | null;
    offset?: number;
  },
  signal?: AbortSignal
): Promise<SpendWork> {
  const params = new URLSearchParams({ dimension: query.dimension });
  selection(params, query);
  if (query.key !== null) params.set('key', query.key);
  params.set('limit', '20');
  if (query.offset) params.set('offset', String(query.offset));
  return read('/cost/spend/work', params, signal);
}

export function getSpendAttention(
  value: SpendSelection,
  signal?: AbortSignal
): Promise<SpendAttention> {
  const params = new URLSearchParams();
  selection(params, value);
  return read('/cost/spend/attention', params, signal);
}

export function getTrafficCoverage(
  window: { start: string; end: string },
  signal?: AbortSignal
): Promise<TrafficCoverage> {
  const params = new URLSearchParams({
    start_date: window.start,
    end_date: window.end,
  });
  return read('/account/gateway-usage/coverage', params, signal);
}

// Only the preview shown in this session can be submitted, once. The server
// independently checks the person, dates, selection, rates and scanned rows.
const reviews = new WeakMap<RepricePreview, () => boolean>();

/**
 * Preview (dry run) or apply a reprice of past estimates across the account.
 * An apply sends the preview's token; a 409 means the rates or dates moved
 * and the person must review again.
 */
export async function repricePastUsage(body: {
  start_date: string;
  end_date: string;
  only_unpriced: boolean;
  dry_run: boolean;
  preview?: RepricePreview;
}): Promise<RepricePreview> {
  const { preview, ...selection } = body;
  const current = reviewedWriteCurrent();
  if (
    !current() ||
    (!body.dry_run && (!preview?.preview_token || !reviews.get(preview)?.()))
  ) {
    throw new SpendReadError('Review the change again.', 409);
  }
  if (preview) reviews.delete(preview);
  const unconfirmed = new Error(
    body.dry_run
      ? 'Could not verify the preview. Review the change again.'
      : 'Could not confirm the change. Check Spend before applying again.'
  );
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/cost/reprice/reviewed`,
    {
      method: 'POST',
      noReplay: true,
      isCurrent: current,
      redirect: 'error',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ...selection,
        reviewed: true,
        preview_token: body.dry_run ? undefined : preview?.preview_token,
      }),
    }
  ).catch(() => {
    throw unconfirmed;
  });
  if (!current() || response.status >= 500) throw unconfirmed;
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new SpendReadError(
      [404, 405].includes(response.status)
        ? 'Reviewed changes to past usage are unavailable here. Try again later.'
        : extractErrorMessage(data, 'Could not apply to past usage.'),
      response.status
    );
  }
  const result = await response.json().catch(() => null);
  if (
    !current() ||
    response.status !== 200 ||
    result?.dry_run !== body.dry_run ||
    result.submitted_async ||
    ![result.rows_examined, result.rows_updated, result.rows_skipped].every(
      (n) => Number.isSafeInteger(n) && n >= 0
    ) ||
    result.rows_updated + result.rows_skipped > result.rows_examined ||
    !Number.isFinite(result.cost_before) ||
    !Number.isFinite(result.cost_after) ||
    (body.dry_run &&
      (typeof result.preview_token !== 'string' ||
        !result.preview_token.trim()))
  ) {
    throw unconfirmed;
  }
  if (body.dry_run) reviews.set(result, current);
  return result;
}

const USD = new Intl.NumberFormat('en-US', {
  style: 'currency',
  currency: 'USD',
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

/** `$1,284.00`; amounts under a cent keep two significant digits. */
export function formatUsd(value: number): string {
  if (value > 0 && value < 0.01) return '$' + value.toPrecision(2);
  return USD.format(value);
}

/** `28.40%`. */
export function formatShare(value: number): string {
  return (value * 100).toFixed(2) + '%';
}

/** `▲ 18%` or `▼ 6%`; flat under half a percent. */
export function formatTrend(value: number): string {
  const percent = Math.round(Math.abs(value) * 100);
  if (percent === 0) return '0%';
  return (value > 0 ? '▲ ' : '▼ ') + percent + '%';
}

export type TrafficResult = 'allowed' | 'failed' | 'rate_limited' | 'unpriced';

export interface TrafficRequest {
  api_usage_id: string;
  ai_model_id: string | null;
  timestamp: string;
  status_code: number;
  error_class: string | null;
  provider_name: string | null;
  model_alias: string | null;
  flow_id: string | null;
  flow_name: string | null;
  flow_execution_id: string | null;
  runtime_session_id: string | null;
  runtime_principal_type: string | null;
  runtime_principal_name: string | null;
  api_key_id: string | null;
  api_key_name: string | null;
  estimated_cost: number | null;
  rate_source?: string | null;
  unpriced?: boolean;
}

export interface TrafficPage {
  period_start: string | null;
  period_end: string | null;
  has_more: boolean;
  limit: number;
  offset: number;
  items: TrafficRequest[];
}

export interface TrafficQuery {
  start: string;
  end: string;
  query?: string;
  result?: TrafficResult;
  providerName?: string;
  modelAlias?: string;
  apiKeyId?: string;
  agentId?: string;
  flowId?: string;
  offset?: number;
  limit?: number;
}

function trafficParams(value: TrafficQuery): URLSearchParams {
  const params = new URLSearchParams({
    start_date: value.start,
    end_date: value.end,
  });
  if (value.query) params.set('search', value.query);
  if (value.result) params.set('result', value.result);
  if (value.providerName) params.set('provider_name', value.providerName);
  if (value.modelAlias) params.set('model_alias', value.modelAlias);
  if (value.apiKeyId) params.set('api_key_id', value.apiKeyId);
  if (value.agentId) params.set('agent_id', value.agentId);
  if (value.flowId) params.set('flow_id', value.flowId);
  return params;
}

/** Every gateway request of the selection, newest first, without content. */
export function listGatewayRequests(
  value: TrafficQuery,
  signal?: AbortSignal
): Promise<TrafficPage> {
  const params = trafficParams(value);
  params.set('limit', String(value.limit ?? 50));
  if (value.offset) params.set('offset', String(value.offset));
  return read('/account/gateway-usage/requests', params, signal);
}

/** The count of the same selection, read on its own. */
export async function countGatewayRequests(
  value: TrafficQuery,
  signal?: AbortSignal
): Promise<number> {
  const body = await read<{ count: number }>(
    '/account/gateway-usage/requests/count',
    trafficParams(value),
    signal
  );
  return body.count;
}
