import { ApiError, fetchWithAuth, getAIModelsFailureCounts } from '../../api';
import { REST_API_PREFIX } from '../../api-path';
import type { ConsoleCount, CursorSource } from '../../console-paging';
import { ceilToMinute, resolveTimeRange } from '../../utils/time-range';
import { readPagedList } from '../../utils/console-snapshot';
import type { AIModelAliasFailure, AIModelPricingResponse } from '../../types';
import type { ModelAttentionState } from '../../utils/model-attention';
import { modelSpendRefused } from '../../utils/model-spend';
import {
  readStatus,
  SectionRefused,
  type ConsoleQuery,
  type ConsoleReadCache,
} from '../../console-read-cache';
import { consoleHref, legacyConsolePath } from '../../console-route-aliases';

export type ModelRow = {
  id: string;
  name: string;
  provider: string;
  provider_id: string;
  connection: string;
  ownership: string;
  kind: string;
  identifier: string;
  alias: string | null;
  default: boolean;
  health: string;
  price: string;
  quote: boolean;
  /** How the connection is reached, never its address. */
  route?: string;
  configured: number;
  credentials: string;
  models: number;
  failures: number;
  /** A model's requests without a price; a connection's models without one. */
  unpriced: number;
  /** No price now. Absent from an older server. */
  needs_price?: boolean;
  requests: number | null;
  tokens: number | null;
  cost: number | null;
  /** The priced part of a cost that is not fully known. */
  known_cost?: number | null;
  zero_cost?: ZeroCost;
  cost_withheld?: boolean;
  last_request: string | null;
  last_failure: string | null;
  alias_failures?: AIModelAliasFailure[];
  verified: string | null;
  sessions: number | null;
  reusable: boolean;
  rotatable: boolean;
};

/**
 * Why requests cost nothing: a subscription covered them, or the server could
 * not check them all. Null for a real zero.
 */
export type ZeroCost = 'covered' | 'unclear' | null;

export interface ModelPeriod {
  period_start: string;
  period_end: string;
  summary_refusals?: SummaryRefusals | null;
}

/** Agents without session summaries: their list lacks the default model. */
export interface SummaryRefusals {
  model_id: string;
  model_name: string;
  count: number;
  agents: { id: string; name: string }[];
}

/** Counts belong to one acknowledgement in the current console session. */
export function failureMarker(
  id: string,
  range: string,
  state: ModelAttentionState
): { key: string; pair: string } | null {
  if (state.status !== 'failing' || !state.markerFailureAt) return null;
  return {
    key: JSON.stringify([id, range, state.itemId, state.markerFailureAt]),
    pair: `${id}:${state.markerFailureAt}`,
  };
}

/** Ask only for splits, using the period the server actually allowed. */
export async function readFailureCounts(
  period: ModelPeriod,
  pairs: string[],
  signal: AbortSignal,
  withhold: () => void
): Promise<Record<string, number>> {
  // Never let an incomplete reply widen a scoped window to the API default.
  if (!period.period_start || !period.period_end) return {};
  try {
    return await getAIModelsFailureCounts(
      {
        startDate: period.period_start,
        endDate: period.period_end,
        failedSinceByModel: pairs,
      },
      (overview) => {
        if (!signal.aborted && modelSpendRefused(overview, overview.models))
          withhold();
      },
      signal
    );
  } catch (error) {
    if (!signal.aborted && [401, 403].includes(readStatus(error) ?? 0))
      withhold();
    // The failure is still visible, but its split could not be confirmed.
    return {};
  }
}

export interface ModelCount extends ConsoleCount {
  unpriced: number;
  /** Models with a price now that had requests without one in the period. */
  unpriced_use?: number | null;
  health: Record<string, number>;
  providers: string[];
  requests: number | null;
  cost: number | null;
  known_cost?: number | null;
  prior_cost: number | null;
  zero_cost?: ZeroCost;
  cost_withheld?: boolean;
}

/** Amounts belong only to the current directory read, never to saved pages. */
export interface ModelSpend {
  amounts: WeakMap<
    ModelRow | ModelCount,
    {
      cost: number | null;
      known?: number | null;
      prior?: number | null;
      zero?: ZeroCost;
    }
  >;
  refusedSort: () => void;
}

/**
 * Amounts of a page read ahead of its visit. A visit that starts before that
 * read ends joins it, so its amounts must be found here. They go away with
 * their rows, and the directory shows them only once access is confirmed.
 */
export const aheadSpend: ModelSpend = {
  amounts: new WeakMap(),
  refusedSort: () => undefined,
};

/** The one meaning of "without a price" on Models: the count, filter, chip. */
export function withoutPrice(row: ModelRow): boolean {
  return row.needs_price ?? row.price === 'none';
}

export const priceLabels: Record<string, string> = {
  override: 'Account override',
  model_config: 'Set on the model',
  local: 'Local model, $0',
  catalog: 'Provider catalog',
  none: 'No price',
  shared: 'Shared price',
  mixed: 'Mixed sources',
};

export const modelsPath = REST_API_PREFIX + '/ai-models';

/** Only the UUID spellings accepted by the model endpoints have a common key. */
function modelUuid(id: string): string | null {
  if (/^[0-9a-f]{32}$/i.test(id)) return id.toLowerCase();
  if (id.startsWith('urn:uuid:')) id = id.slice(9);
  else if (id.startsWith('{') && id.endsWith('}')) id = id.slice(1, -1);
  return /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(id)
    ? id.replace(/-/g, '').toLowerCase()
    : null;
}

/** Match API model IDs to route values. Opaque IDs remain case-sensitive. */
export function sameModelId(left: unknown, right: unknown): boolean {
  if (typeof left !== 'string' || typeof right !== 'string') return false;
  if (left === right) return left.trim().length > 0;
  const uuid = modelUuid(left);
  return uuid !== null && uuid === modelUuid(right);
}

export function invalidateModels(cache: ConsoleReadCache): void {
  cache.invalidate(
    'models',
    'models.count',
    'model.title',
    'model.price',
    'model.usage',
    'model.activity',
    'model.activity.count',
    'home',
    'spend'
  );
}

export async function readModel<T>(
  path: string,
  signal: AbortSignal
): Promise<T> {
  const response = await fetchWithAuth(modelsPath + path, {
    signal,
    cache: 'no-store',
    passive: true,
  });
  if (!response.ok)
    throw new ApiError('Could not load models.', response.status);
  return response.json();
}

/** Keep the failed case's filters and anchor when repairing a connection. */
export function returnToCase(): string | null {
  const back = new URLSearchParams(location.search).get('back');
  if (!back?.startsWith('/console/')) return null;
  const url = new URL(back, location.origin);
  if (url.origin !== location.origin) return null;
  const path = legacyConsolePath(url.pathname);
  if (
    !/^\/console\/(?:flows\/executions\/[^/]+|runtime-sessions(?:\/[^/]+)?|cost\/gateway|governance\/findings\/[^/]+|inbox)$/.test(
      path
    )
  )
    return null;
  return consoleHref(url.pathname + url.search + url.hash);
}

export function priceQuery(id: string): ConsoleQuery {
  return { resource: 'model.price', filters: { id } };
}
export async function readPrice(
  id: string,
  signal: AbortSignal
): Promise<AIModelPricingResponse> {
  const price = await readModel<AIModelPricingResponse>(
    '/' + encodeURIComponent(id) + '/pricing',
    signal
  );
  // A warm read and a detail read can share a cache entry. Validate before
  // either one can save a price under the wrong model.
  if (!sameModelId(price?.ai_model_id, id))
    throw new SectionRefused('Unexpected model price.');
  return price;
}

/** Columns whose values and order come from the measured period. */
const USAGE_SORTS = new Set([
  'health',
  'tokens',
  'cost',
  'requests',
  'sessions',
  'last_request',
  'failures',
]);

/** Reads this close together belong to one refresh. */
const WINDOW_REUSE_MS = 15_000;

export function modelSource(
  filters: Record<string, string>,
  range: string,
  sort: string,
  spend?: ModelSpend
): CursorSource<ModelRow> {
  // The pages and their count share one window. A new first page or count
  // moves it, so a list that stays open keeps up with new traffic.
  let path = '';
  let resolved = 0;
  function renew(): void {
    if (path && Date.now() - resolved < WINDOW_REUSE_MS) return;
    resolved = Date.now();
    const { startDate, endDate } = resolveTimeRange(range, ceilToMinute());
    const params = new URLSearchParams({ ...filters, sort });
    if (startDate) params.set('start_date', startDate);
    if (endDate) params.set('end_date', endDate);
    path = '/directory?' + params;
  }
  const byCost = sort === 'cost' || sort === '-cost';
  function checkSort(withheld?: boolean): void {
    if (byCost && withheld !== false && spend) {
      spend.refusedSort();
      throw new SectionRefused('Cost sort unavailable.');
    }
  }
  function read<T>(suffix: string, signal: AbortSignal): Promise<T> {
    return readPagedList('models', signal, async () => {
      try {
        const result = await readModel<T>(path + suffix, signal);
        signal.throwIfAborted();
        return result;
      } catch (error) {
        // Retry an optional sort by name. A refusal there still ends the scope.
        if (!signal.aborted && readStatus(error) === 403) checkSort(true);
        throw error;
      }
    });
  }
  // The measured window decides these, so names cannot come first.
  const measured =
    USAGE_SORTS.has(sort.replace(/^-/, '')) ||
    filters.group === 'true' ||
    !!filters.health ||
    !!filters.unpriced;
  return {
    preview: measured
      ? undefined
      : async (limit, signal) => {
          renew();
          const response = await read<{ items: ModelRow[] }>(
            '&include_usage=false&limit=' + limit,
            signal
          );
          return response.items;
        },
    async page(cursor, limit, signal) {
      if (cursor === null) renew();
      const response = await read<
        ModelPeriod & {
          items: ModelRow[];
          next_cursor: string | null;
          cost_withheld?: boolean;
        }
      >(
        '&limit=' +
          limit +
          (cursor ? '&cursor=' + encodeURIComponent(cursor) : ''),
        signal
      );
      const withheld = response.items.some((row) => row.cost_withheld === true)
        ? true
        : response.cost_withheld;
      checkSort(withheld);
      for (const row of response.items) {
        if (withheld === false)
          spend?.amounts.set(row, {
            cost: row.cost,
            known: row.known_cost,
            zero: row.zero_cost,
          });
        row.cost = row.known_cost = row.zero_cost = null;
      }
      return {
        items: response.items,
        nextCursor: response.next_cursor,
        period_start: response.period_start,
        period_end: response.period_end,
        summary_refusals: response.summary_refusals,
        cost_withheld: withheld,
      };
    },
    async count(signal) {
      renew();
      const count = await read<ModelCount>('&count_only=true', signal);
      checkSort(count.cost_withheld);
      if (count.cost_withheld === false)
        spend?.amounts.set(count, {
          cost: count.cost,
          known: count.known_cost,
          prior: count.prior_cost,
          zero: count.zero_cost,
        });
      count.cost = count.known_cost = count.prior_cost = null;
      count.zero_cost = null;
      return count;
    },
  };
}
