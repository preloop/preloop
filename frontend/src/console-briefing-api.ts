/**
 * Home's six operator sections, each its own scoped read
 * (`GET /console/briefing/{section}`). Every read goes through the frame's
 * read cache, keyed by section, range and filters, so a return visit paints
 * the last answer at once and refreshes behind it. Nothing here invents a
 * value: a missing measurement stays `null`, a series with fewer than two
 * observations is absent and a null prior never means zero.
 */
import type { FailureGroup } from './utils/inbox-wording';
import { ApiError, fetchWithAuth } from './api';
import { REST_API_PREFIX } from './api-path';
import { currentConsoleSession } from './console-session';
import type { ConsoleQuery, ConsoleReadCache } from './console-read-cache';
import { getConsolePreferences } from './utils/console-preferences';

export const BRIEFING_SECTIONS = [
  'usage',
  'activity',
  'delivery',
  'compliance',
  'gateway',
  'inventory',
] as const;
export type BriefingSectionId = (typeof BRIEFING_SECTIONS)[number];

export const BRIEFING_RANGES = [
  '24h',
  '7d',
  '30d',
  '1y',
  'today',
  'this-month',
] as const;
export type BriefingRange = (typeof BRIEFING_RANGES)[number];
export const DEFAULT_BRIEFING_RANGE: BriefingRange = '30d';

/** Usage and Activity start open; the others start closed. */
export const DEFAULT_OPEN: Readonly<Record<BriefingSectionId, boolean>> = {
  usage: true,
  activity: true,
  delivery: false,
  compliance: false,
  gateway: false,
  inventory: false,
};

export type UsageUnit = 'dollars' | 'tokens';
export type InventoryTab =
  'agents' | 'flows' | 'models' | 'tools' | 'people' | 'devices';
export const INVENTORY_TABS: readonly InventoryTab[] = [
  'agents',
  'flows',
  'models',
  'tools',
  'people',
  'devices',
];

/** One section's envelope, as the server returns it. */
export interface BriefingSection<
  D = Record<string, unknown>,
  I = Record<string, unknown>,
> {
  section: string;
  scope: string;
  range: BriefingRange;
  since: string;
  until: string;
  prior_since: string;
  prior_until: string;
  as_of: string;
  buckets: string[];
  visible: boolean;
  unit: string;
  headline: number | null;
  prior: number | null;
  series?: (number | null)[];
  coverage: Record<string, unknown>;
  details: D;
  items: I[];
  next_cursor: string | null;
}

export interface UsageFacts {
  requests: number;
  failed: number;
  rate_limited?: number;
  unpriced: number;
  zero_priced?: number;
  missing_tokens: number;
  input: number | null;
  output: number | null;
  cache_read: number | null;
  cache_creation: number | null;
  reasoning: number | null;
  tokens: number | null;
  dollars: number | null;
  dollars_series?: (number | null)[];
  /** Priced subtotal only where a bucket also has unpriced requests. */
  partial_dollars_series?: (number | null)[];
  tokens_series?: (number | null)[];
  requests_series?: (number | null)[];
}

export interface BudgetFact {
  id: string;
  subject_id: string | null;
  period: string;
  start: string | null;
  end: string | null;
  soft: number | null;
  hard: number | null;
  spend: number | null;
  forecast: number | null;
  matches_range: boolean;
}

export interface UsageDetails {
  source?: string;
  scope?: string;
  current?: UsageFacts;
  prior?: UsageFacts | null;
  can_manage?: boolean;
  /** The person can enter a price that changes these figures. */
  can_set_prices?: boolean;
  tool_calls?: number;
  budgets?: BudgetFact[];
  scoped_budgets?: number;
}

export interface ActivityItem {
  id: string;
  kind: 'tool' | 'approval' | 'run' | 'session' | 'audit';
  at: string;
  status: string | null;
  subject: string | null;
  count: number;
  ids: string[];
  case_id: string | null;
  approval_id: string | null;
  execution_id: string | null;
  flow_id: string | null;
  agent_id: string | null;
  agent_name: string | null;
  actor_name?: string | null;
  object_name?: string | null;
  /** The tool set that refused this call. */
  tool_set?: string;
  /** Why the gateway refused this model request, when it did. */
  denied_by?: string;
  /** The server that did not answer this call, or empty when unnamed. */
  unreachable?: string;
  estimated_cost?: number | null;
  audit_id: string | null;
  terminal_location?: Pick<
    import('./types').TerminalLocation,
    'multiplexer' | 'tab_label'
  >;
}

/** One caller's calls that went as planned, folded into one line. */
export interface RoutineLine {
  agent_id: string | null;
  agent_name: string | null;
  actor_name?: string | null;
  at: string;
  calls: number;
  allowed: number;
  other: number;
}

/** The newest events, exceptions first. Only on the unfiltered first page. */
export interface ActivityDigest {
  exceptions: ActivityItem[];
  /** Kinds of exception beyond the ones listed. */
  more: number;
  events: number;
  routine: RoutineLine[];
}

export interface ActivityDetails {
  digest?: ActivityDigest;
  totals_deferred?: boolean;
  counts?: Record<'calls' | 'errors' | 'work', number> &
    Partial<
      Record<'total' | 'sessions' | 'decided' | 'audit' | 'failed_runs', number>
    >;
  personal?: boolean;
  histogram?: Record<'calls' | 'errors' | 'work', (number | null)[]> & {
    total?: (number | null)[];
    sessions?: (number | null)[];
    failed_runs?: (number | null)[];
  };
}

export interface DeliveryItem {
  id: string;
  kind: string;
  at: string;
  subject: string | null;
  definition_id: string | null;
  action: string;
  artifact_id?: string;
  session_id?: string;
  execution_id?: string;
  flow_id?: string;
  approval_id?: string;
  /** The key of a merged request's own page in Spend, when it may be read. */
  pull_request?: string;
  estimated_cost?: number;
}

export interface DeliveryDetails {
  can_manage?: boolean;
  can_view_definition?: boolean;
  revision?: number;
  counts?: Record<string, number>;
  outcomes?: Record<string, number>;
  prior_counts?: Record<string, number>;
  prior_outcomes?: Record<string, number>;
  can_view_report?: boolean;
  attributed?: number;
  total?: number;
  per_pull_request_usd?: number | null;
  per_review_usd?: number | null;
  counted?: number | null;
  merged?: number | null;
  per_output_usd?: number | null;
}

export interface ComplianceItem {
  id: string;
  scope: 'now' | 'period';
  value: number | null;
  state: string;
  target: string;
}

export interface ComplianceDetails {
  partial?: boolean;
  checked?: string[];
}

export interface GatewayPlane {
  served: boolean;
  requests: number;
  failed: number;
  rate_limited?: number;
  /** What most failed requests have in common, largest group first. */
  failures?: (FailureGroup & { model?: string | null })[];
  requests_series?: (number | null)[];
  failed_series?: (number | null)[];
  endpoints: string[];
  docs: string;
  limits?: {
    provider: string | null;
    model: string | null;
    at: string;
    requests_limit?: number;
    requests_remaining?: number;
    tokens_limit?: number;
    tokens_remaining?: number;
  }[];
}

export interface GatewayDetails {
  planes?: { model?: GatewayPlane; tool?: GatewayPlane };
  active_keys?: number;
  manage_keys?: string;
}

export interface InventoryDetails {
  counts?: Partial<Record<InventoryTab, number | null>>;
  first?: InventoryTab | null;
  /** Machines that sent a report in the last days, of the devices counted. */
  reported?: { machines: number; days: number };
  sorts?: Partial<Record<InventoryTab, string[]>>;
  tab?: InventoryTab;
  sort?: string;
  direction?: 'asc' | 'desc';
  range?: BriefingRange;
}

export type InventoryRow = Record<string, string | number | null> & {
  id: string;
  name: string | null;
};

export type SectionFilters = Readonly<Record<string, string | number>>;

/** Only the four supported ranges travel; anything else reads as 30d. */
export function normalizeRange(value: unknown): BriefingRange {
  return (BRIEFING_RANGES as readonly unknown[]).includes(value)
    ? (value as BriefingRange)
    : DEFAULT_BRIEFING_RANGE;
}

function rangeKey(): string {
  const scope = currentConsoleSession()?.cache.scope;
  return (
    'preloop.console.briefing.range:' +
    JSON.stringify([
      scope?.person,
      scope?.effectivePerson,
      scope?.account,
      scope?.scope,
    ])
  );
}

/** The person's last range on this browser, else 30d. */
export function storedRange(): BriefingRange {
  try {
    return normalizeRange(localStorage.getItem(rangeKey()));
  } catch {
    return DEFAULT_BRIEFING_RANGE;
  }
}

export function storeRange(range: BriefingRange): void {
  try {
    localStorage.setItem(rangeKey(), range);
  } catch {
    /* The range still applies for this visit. */
  }
}

/** The query string for one read. Never carries free text or URLs. */
export function sectionQuery(
  range: BriefingRange,
  filters: SectionFilters = {},
  cursor?: string | null
): string {
  const params = new URLSearchParams({ range });
  const scope = getConsolePreferences().scope;
  if (scope.length === 64) params.set('scope', scope);
  for (const [key, value] of Object.entries(filters))
    if (value !== '' && value !== undefined) params.set(key, String(value));
  if (cursor) params.set('cursor', cursor);
  return params.toString();
}

export async function fetchSection<T extends BriefingSection<object, object>>(
  path: string,
  range: BriefingRange,
  filters: SectionFilters = {},
  cursor?: string | null,
  signal?: AbortSignal
): Promise<T> {
  const scope = getConsolePreferences().scope;
  // Keep the projection in the cache key but off the query string. Older
  // servers reject unknown query fields and safely ignore the header.
  if (path === 'delivery') filters = { measure: 'definition', ...filters };
  const { lean, ...query } = filters;
  const leanActivity =
    path === 'activity' &&
    lean !== 'false' &&
    !query.kind &&
    !query.agent_id &&
    !query.filter;
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/console/briefing/${path}?${sectionQuery(range, query, cursor)}`,
    {
      signal,
      cache: 'no-store',
      passive: true,
      headers: leanActivity ? { 'X-Preloop-Lean-Activity': '1' } : undefined,
    }
  );
  if (!response.ok)
    throw new ApiError('This section could not load.', response.status);
  const data = (await response.json()) as T;
  if (!data || typeof data !== 'object' || !('visible' in data))
    throw new ApiError('This section could not load.', 502);
  if (
    data.section !== path.split('/')[0] ||
    data.range !== range ||
    (scope.length === 64 && data.scope !== scope)
  )
    throw new ApiError('This selection changed.', 409);
  return data;
}

/** Match only the exact scoped projection used by the section reader. */
export function sectionCacheKey(
  path: string,
  range: BriefingRange,
  filters: SectionFilters
): ConsoleQuery {
  return {
    resource: 'console.briefing.' + path,
    range,
    filters: { ...filters, projection: path === 'activity' ? 3 : 2 },
  };
}

/**
 * Paint the cached answer at once and share one background refresh. A
 * continuation (cursor) is never cached: it is frozen to its first page.
 */
export function readSection<T extends BriefingSection<object, object>>(
  cache: ConsoleReadCache | undefined,
  path: string,
  range: BriefingRange,
  filters: SectionFilters = {},
  signal?: AbortSignal
): { hit?: T; refresh: Promise<T> } {
  const load = (inner?: AbortSignal): Promise<T> =>
    fetchSection<T>(path, range, filters, null, inner);
  if (!cache) return { refresh: load(signal) };
  const { hit, refresh } = cache.read<T>(
    sectionCacheKey(path, range, filters),
    load,
    signal
  );
  return { hit: hit?.value, refresh };
}
