import { fetchWithAuth } from './api';
import { REST_API_PREFIX } from './api-path';
import { policyProposalsEndpoint } from './policy-proposals-api';
import type { Route } from './router';
import { isNewConsole } from './utils/console-preferences';
import { isReportLink } from './weekly-report-routes';
import {
  currentConsoleSession,
  consoleSessionReady,
  consoleSessionResolving,
} from './console-session';
import type { ConsoleReadCache } from './console-read-cache';
import type { ConsoleScope } from './console-read-cache';
import { readStatus, sameScope } from './console-read-cache';
import {
  canPreviewPolicies,
  policyPreview,
  readPolicyPreview,
} from './console-inbox-policy';
import type { CursorSource } from './console-paging';
import type { IfDecided } from './utils/continuation';

export type InboxKind =
  | 'access'
  | 'steps'
  | 'discoveries'
  | 'approvals'
  | 'failures'
  | 'limits'
  | 'questions'
  | 'assignments';

/** The server projects evidence and eligibility before paging and counting. */
export interface ConsoleInboxItem<Evidence = unknown> {
  readonly id: string;
  readonly kind: InboxKind;
  readonly scope: ConsoleScope;
  readonly eligible: boolean;
  /** Urgent first, then nearest deadline, oldest request and stable id. */
  readonly sortKey: readonly [
    priority: number,
    deadline: number | null,
    requested: number,
    id: string,
  ];
  readonly evidence: Evidence;
  readonly decisionRevision: string;
  readonly caseId?: string;
}

export type InboxSource<Evidence> = CursorSource<ConsoleInboxItem<Evidence>>;

/** Reject a misrouted item even when a source reuses ids across accounts. */
export function canDecide(
  item: ConsoleInboxItem,
  scope: ConsoleScope
): boolean {
  return (
    item.eligible === true &&
    sameScope(item.scope, scope) &&
    item.id.length > 0 &&
    item.sortKey[3] === item.id &&
    item.evidence != null &&
    item.decisionRevision.length > 0
  );
}

// ---------------------------------------------------------------------------
// The routed queue as the console Inbox, Home and the badge read it.
// ---------------------------------------------------------------------------

export type InboxState = 'waiting' | 'decided';
export type InboxRange = '24h' | '7d' | '30d' | '1y' | 'all';
export const INBOX_RANGES: readonly InboxRange[] = [
  '24h',
  '7d',
  '30d',
  '1y',
  'all',
];

/** Kinds in the order of the kind filter, with their words on screen. */
export const INBOX_KINDS: ReadonlyArray<readonly [InboxKind, string]> = [
  ['approvals', 'Approvals'],
  ['questions', 'Questions'],
  ['access', 'Access requests'],
  ['steps', 'Plan steps'],
  ['discoveries', 'Skills and extensions'],
  ['failures', 'Failures and setup'],
  ['limits', 'Limits and prices'],
  ['assignments', 'Assignments'],
];

/** One row as `GET /console/inbox` projects it for the caller. */
export interface InboxRow {
  delivery?: { channel: string; state: string; reason: string | null }[];
  unreachable?: boolean;
  id: string;
  kind: InboxKind;
  priority: number;
  deadline: string | null;
  requested_at: string | null;
  /** When it last happened; the one age a grouped notice shows. */
  latest_at?: string | null;
  decided_at: string | null;
  revision: string;
  eligible: boolean;
  title: string;
  detail: string;
  evidence: Record<string, unknown>;
  case_id: string | null;
  fingerprint: string | null;
  state: InboxState;
  /** What became of whoever asked; null when nobody waits for the row. */
  asker?: InboxAsker | null;
  /** Why the row needs nobody any more. Such a row is listed under Earlier. */
  settled?: { reason: string; text: string } | null;
  /** Whether this person may close it without deciding. */
  can_dismiss?: boolean;
  /**
   * What a decision does next and the other ways it offers. Missing on a
   * server without continuation plans: the row then reads as it did before.
   */
  if_decided?: IfDecided | null;
}

/** The process or session behind a row, and since when. */
export interface InboxAsker {
  state: 'waiting' | 'running' | 'ended' | 'unknown';
  session_id: string | null;
  since: string | null;
}

/** A decision must have a caller, a tool and its complete permitted input. */
export function hasDecisionFacts(row: InboxRow): boolean {
  const e = row.evidence;
  return (
    !!e &&
    typeof e.request_id === 'string' &&
    !!e.request_id &&
    row.id === 'approval:' + e.request_id &&
    e.my_vote == null &&
    typeof e.can_approve === 'boolean' &&
    typeof e.agent === 'string' &&
    !!e.agent.trim() &&
    typeof e.tool === 'string' &&
    !!e.tool.trim() &&
    e.status === 'pending' &&
    e.arguments_complete === true &&
    !!e.arguments &&
    typeof e.arguments === 'object' &&
    !Array.isArray(e.arguments)
  );
}

/** How the decided approvals and questions in a list ended. */
export interface InboxOutcomes {
  pending: number;
  approved: number;
  declined: number;
  expired: number;
  cancelled: number;
  /** The part of `approved` whose caller had gone. */
  did_not_run: number;
  by_person: number;
  auto: number;
  avg_response_minutes: number | null;
  /** Answered questions of supervised workers, which are no approval. */
  worker_answers?: number;
}

export interface InboxCounts {
  outcomes?: Partial<InboxOutcomes>;
  scope?: string;
  count?: number;
  next_expiry?: string | null;
  partial?: boolean;
  waiting: number;
  /** The part of `waiting` a person asked for: approvals, questions, access. */
  decisions?: number;
  /** Waiting approvals and questions whose rule names this person. */
  routed_to_me?: number;
  /** What other people decide, in the state asked for. In no other number. */
  for_others?: number;
  /** Worker rows that need nobody any more. In no other number. */
  earlier?: number;
  decided: number;
  mine: number;
  mine_by_kind?: Partial<Record<InboxKind, number>>;
  tools?: string[];
  by_kind: Partial<Record<InboxKind, number>>;
}

export interface DismissedRow extends InboxRow {
  reason: 'expected' | 'snoozed' | 'fixed';
  snooze_until: string | null;
  dismissed_by_user_id: string | null;
  dismissed_at: string | null;
}

/** Filters live in the URL so a link, Back and a pinned view restore them. */
export const INBOX_STATUSES = [
  ['pending', 'Pending'],
  ['approved', 'Approved'],
  ['declined', 'Denied'],
  ['expired', 'Not answered'],
  ['cancelled', 'Dismissed or cancelled'],
] as const;

export interface InboxFilters {
  state: InboxState;
  kind: InboxKind | null;
  q: string;
  range: InboxRange;
  status?: string;
  tool?: string;
  /** Only requests whose rule names this person (`?routed=me`). */
  routed?: boolean;
  /** Only requests that other people decide (`?routed=others`). */
  others?: boolean;
  /** The place on the Inbox. A read without one returns every kind. */
  group?: InboxGroup;
  /** Only extensions a model read in full without finding a risk. */
  clear?: boolean;
}

/** What a person must decide, and what went wrong. */
export type InboxGroup = 'requests' | 'problems';

const PROBLEM_KINDS: ReadonlySet<InboxKind> = new Set([
  'failures',
  'limits',
  'assignments',
]);

/** Where a kind is listed. New and changed extensions are a choice, so with requests. */
export function groupOf(kind: InboxKind): InboxGroup {
  return PROBLEM_KINDS.has(kind) ? 'problems' : 'requests';
}

/** Item ids of requests, handed steps and discoveries; every other id is a problem's. */
const REQUEST_ID =
  /^(approval|access|server-request|assignment|discovery|review):/;

/** The place that lists one linked item or one exact notice search. */
function groupOfLink(params: URLSearchParams): InboxGroup {
  const q = params.get('q') ?? '';
  if (/^(price|governor-hold):/.test(q)) return 'problems';
  return groupOfItem(params.get('item'));
}

/** The place that lists the item a link names. */
export function groupOfItem(id: string | null): InboxGroup {
  return id?.includes(':') && !REQUEST_ID.test(id) ? 'problems' : 'requests';
}

/** How many wait in one place, apart from the extensions to review. */
export function groupCount(counts: InboxCounts, group: InboxGroup): number {
  const kinds: Iterable<InboxKind> =
    group === 'problems' ? PROBLEM_KINDS : REQUEST_KINDS;
  let sum = 0;
  for (const kind of kinds) sum += counts.by_kind[kind] ?? 0;
  return sum;
}

/** "3 problems", or "at least 3 problems" when a source was cut short. */
export function problemsText(counts: InboxCounts): string {
  const n = groupCount(counts, 'problems');
  return `${counts.partial ? 'at least ' : ''}${n.toLocaleString()} problem${n === 1 ? '' : 's'}`;
}

/** What waits beside the decisions, when the counts are split by kind. */
export interface InboxAsides {
  steps: number;
  discoveries: number;
}

export function inboxAsides(
  counts: Partial<Pick<InboxCounts, 'by_kind'>> | undefined
): InboxAsides {
  return {
    steps: counts?.by_kind?.steps ?? 0,
    discoveries: counts?.by_kind?.discoveries ?? 0,
  };
}

/** Waiting decisions, steps, discoveries and notices, counted apart (#3355). */
export function decisionSentence(
  decisions: number,
  notices: number,
  { steps, discoveries }: InboxAsides = { steps: 0, discoveries: 0 }
): string {
  const say = (n: number, one: string, many: string): string[] =>
    n ? [n === 1 ? `1 ${one}` : `${n.toLocaleString()} ${many}`] : [];
  const parts = [
    ...say(
      decisions,
      'request needs your decision.',
      'requests need your decision.'
    ),
    ...say(
      steps,
      'plan step was handed to you.',
      'plan steps were handed to you.'
    ),
    ...say(
      discoveries,
      'new or changed extension to review.',
      'new or changed extensions to review.'
    ),
  ];
  if (!parts.length) {
    if (!notices) return 'Nothing is waiting for you.';
    parts.push('No requests need your decision.');
  }
  return [...parts, ...say(notices, 'problem.', 'problems.')].join(' ');
}

/** Kinds that someone asked for and this person decides. */
export const DECISION_KINDS: ReadonlySet<InboxKind> = new Set([
  'approvals',
  'questions',
  'access',
]);

/** Everything a person asked of this person. The rest are notices. */
export const REQUEST_KINDS: ReadonlySet<InboxKind> = new Set([
  ...DECISION_KINDS,
  'steps',
]);

const INBOX = REST_API_PREFIX + '/console/inbox';
const KIND_KEYS = new Set<string>(INBOX_KINDS.map(([kind]) => kind));

/** Longest free-text Inbox search, as the server accepts it. */
export const INBOX_SEARCH_LIMIT = 200;

/** Longest exact price notice id: `price:` and an alias of up to 255. */
const PRICE_ID_LIMIT = 'price:'.length + 255;

/**
 * A search as the server accepts it: free text up to 200 characters, or one
 * exact price notice id up to its own bound, so a link reaches any notice.
 */
export function inboxSearch(value: string): string {
  // Match the API's character count even for supplementary Unicode characters.
  if (value.startsWith('price:') && [...value].length <= PRICE_ID_LIMIT)
    return value;
  return value.slice(0, INBOX_SEARCH_LIMIT);
}

/** Read filters from a location. The approvals paths imply their kind. */
export function inboxFilters(pathname: string, search: string): InboxFilters {
  const params = new URLSearchParams(search);
  const kind = params.get('kind');
  const range = params.get('range') as InboxRange | null;
  const approvalsPath = /\/console\/(inbox\/)?approvals\/?$/.test(pathname);
  const tab = params.get('state') ?? params.get('tab');
  const rawStatus = params.get('status')?.trim().toLowerCase();
  const status = rawStatus === 'denied' ? 'declined' : rawStatus;
  const tool = params.get('tool');
  const decided =
    tab === 'decided' ||
    (!tab &&
      approvalsPath &&
      status !== 'pending' &&
      (status === 'all' ||
        status === 'decided' ||
        INBOX_STATUSES.some(([value]) => value === status)));
  const known = kind && KIND_KEYS.has(kind) ? (kind as InboxKind) : null;
  const routed = !decided && params.get('routed') === 'me';
  const others = params.get('routed') === 'others';
  return {
    state: decided ? 'decided' : 'waiting',
    ...(!decided &&
      !routed &&
      !others && {
        group: known
          ? groupOf(known)
          : approvalsPath
            ? 'requests'
            : tab === 'problems'
              ? 'problems'
              : groupOfLink(params),
      }),
    ...(decided &&
      status &&
      INBOX_STATUSES.some(([value]) => value === status) && { status }),
    ...(decided &&
      tool &&
      tool.length <= 255 &&
      !(tool === 'all' && /^\/console\/approvals\/?$/.test(pathname)) && {
        tool,
      }),
    // What waits for others is one list, whatever the kind.
    kind:
      others && !decided
        ? null
        : (known ?? (approvalsPath ? 'approvals' : null)),
    q: inboxSearch(params.get('q') ?? ''),
    // Only the decided history offers all time.
    range:
      range && INBOX_RANGES.includes(range) && (decided || range !== 'all')
        ? range
        : '30d',
    ...(routed && { routed: true }),
    ...(others && { others: true }),
  };
}

/** The canonical address of a filtered Inbox. Defaults are omitted. */
export function inboxHref(filters: Partial<InboxFilters>): string {
  const params = new URLSearchParams();
  if (filters.state === 'decided') params.set('state', 'decided');
  // A kind already says which place lists it.
  else if (filters.group === 'problems' && !filters.kind && !filters.routed)
    params.set('tab', 'problems');
  if (filters.kind && filters.kind !== 'approvals')
    params.set('kind', filters.kind);
  if (filters.state === 'decided') {
    if (filters.status) params.set('status', filters.status);
    if (filters.tool) params.set('tool', filters.tool);
  }
  if (filters.q) params.set('q', filters.q);
  if (filters.range && filters.range !== '30d')
    params.set('range', filters.range);
  if (filters.others) params.set('routed', 'others');
  else if (filters.routed && filters.state !== 'decided')
    params.set('routed', 'me');
  const path =
    filters.kind === 'approvals'
      ? '/console/inbox/approvals'
      : '/console/inbox';
  const query = params.toString();
  return query ? `${path}?${query}` : path;
}

function query(
  filters: Partial<InboxFilters>,
  extra: Record<string, string> = {}
): string {
  const params = new URLSearchParams(extra);
  if (filters.state) params.set('state', filters.state);
  if (filters.kind) params.set('kind', filters.kind);
  if (filters.state === 'decided') {
    if (filters.status) params.set('status', filters.status);
    if (filters.tool) params.set('tool', filters.tool);
  }
  if (filters.q) params.set('q', filters.q);
  if (filters.range) params.set('range', filters.range);
  if (filters.others) params.set('routed', 'others');
  else if (filters.routed && filters.state !== 'decided')
    params.set('routed', 'me');
  else if (filters.group && !filters.kind && filters.state === 'waiting')
    params.set('group', filters.group);
  if (filters.clear) params.set('clear', 'true');
  return params.toString();
}

async function readJson<T>(url: string, signal?: AbortSignal): Promise<T> {
  const cache = currentConsoleSession()?.cache;
  const response = await fetchWithAuth(url, {
    signal,
    passive: true,
    priority: url.endsWith('/inbox/home') ? 'high' : 'auto',
  });
  if (!response.ok)
    throw Object.assign(new Error('Could not load the Inbox.'), {
      status: response.status,
    });
  const data = await response.json();
  signal?.throwIfAborted();
  if (
    cache &&
    (cache.disposed ||
      (data.scope !== undefined &&
        data.scope !== cache.scope.scope.replace(/:as$/, '')))
  )
    throw Object.assign(new Error('The active account changed.'), {
      status: 403,
    });
  return data as T;
}

/** One page of routed rows in tab order. */
export function readInboxPage(
  filters: Partial<InboxFilters>,
  cursor: string | null,
  limit: number,
  signal?: AbortSignal
): Promise<{ items: InboxRow[]; next_cursor: string | null }> {
  const extra: Record<string, string> = { limit: String(limit) };
  if (cursor) extra.cursor = cursor;
  return readJson(`${INBOX}?${query(filters, extra)}`, signal);
}

/** One page of the rows that need nobody any more. */
export function readEarlier(
  cursor: string | null,
  signal?: AbortSignal
): Promise<{ items: InboxRow[]; next_cursor: string | null }> {
  const params = new URLSearchParams({
    state: 'waiting',
    group: 'earlier',
    limit: '50',
  });
  if (cursor) params.set('cursor', cursor);
  return readJson(`${INBOX}?${params}`, signal);
}

/** The waiting queue as Home shows it. A part that failed is null. */
export interface HomeInbox {
  page: { items: InboxRow[]; next_cursor: string | null } | null;
  behind: Partial<Record<'limits' | 'failures', InboxRow[]>> | null;
  counts: InboxCounts | null;
  failed: ('notices' | 'workers' | 'items' | 'counts')[];
}

/** When an older server said that it has no answer for Home as a whole. */
let homeMissingAt: number | undefined;
const HOME_RETRY_MS = 60_000;

/** For tests: a server with or without an answer for Home as a whole. */
export function setHomeInboxForTest(known: boolean): void {
  homeMissingAt = known ? undefined : Date.now();
}

/**
 * One request for the rows, the notices behind them and the count of one Home
 * load. It ends early only when everybody who asked has left.
 *
 * @returns A reader that answers null when the parts must be read apart.
 */
export function homeInboxReader(
  cache?: ConsoleReadCache
): (signal?: AbortSignal) => Promise<HomeInbox | null> {
  let controller: AbortController | undefined;
  let answer: Promise<HomeInbox | null> | undefined;
  let readers = 0;
  return async (signal) => {
    signal?.throwIfAborted();
    if (
      homeMissingAt !== undefined &&
      Date.now() - homeMissingAt < HOME_RETRY_MS
    )
      return null;
    if (!answer || controller?.signal.aborted) {
      controller = new AbortController();
      readers = 0;
      answer = cache
        ? cache.read(homeQuery, readHomeInbox, controller.signal).refresh
        : readHomeInbox(controller.signal);
    }
    const shared = controller!;
    readers++;
    signal?.addEventListener(
      'abort',
      () => {
        if (shared === controller && !--readers) shared.abort();
      },
      { once: true }
    );
    return answer;
  };
}

const homeQuery = {
  resource: 'console.home.inbox',
  filters: { part: 'whole' },
};

/** Start the same scoped request the strip will consume when it connects. */
export function beginHomeInbox(
  cache: ConsoleReadCache,
  signal: AbortSignal
): void {
  if (
    homeMissingAt === undefined ||
    Date.now() - homeMissingAt >= HOME_RETRY_MS
  )
    cache.begin(homeQuery, readHomeInbox, signal);
}

async function readHomeInbox(signal: AbortSignal): Promise<HomeInbox | null> {
  try {
    const home = await readJson<HomeInbox>(`${INBOX}/home`, signal);
    homeMissingAt = undefined;
    return home;
  } catch (error) {
    const status = (error as { status?: number }).status;
    // During an update an older server may answer. It has the parts.
    if (status === 404 || status === 405) homeMissingAt = Date.now();
    else if (status !== 500) throw error;
    return null;
  }
}

export function inboxCountKey(filters: Partial<InboxFilters>) {
  const { q = '', range = '30d' } = filters;
  const history =
    filters.state === 'decided'
      ? {
          state: filters.state,
          kind: filters.kind,
          status: filters.status,
          tool: filters.tool,
        }
      : {};
  const params = query({
    ...history,
    q,
    range: range === '30d' ? undefined : range,
  });
  return { resource: 'console.inbox.count', filters: { params }, range };
}

/** Paint the scoped totals with a cached page, without publishing an old badge. */
export function cachedInboxCounts(
  filters: InboxFilters,
  cache: ConsoleReadCache
): InboxCounts | undefined {
  return cache.peek<InboxCounts>(inboxCountKey(filters))?.value;
}

/** Share the aggregate across filters, the pager, Home and the frame.
 * Only an unfiltered waiting count can update the navigation badge. */
export function readInboxCounts(
  filters: Partial<InboxFilters> = {},
  signal?: AbortSignal,
  cache = currentConsoleSession()?.cache,
  /** The count of a wider answer, or null to ask for it alone. */
  wider?: (signal?: AbortSignal) => Promise<InboxCounts | null>
): Promise<InboxCounts> {
  const key = inboxCountKey(filters);
  const { params } = key.filters;
  const url = `${INBOX}/count${params ? '?' + params : ''}`;
  const load = async (request?: AbortSignal): Promise<InboxCounts> =>
    (await wider?.(request)) ?? readJson<InboxCounts>(url, request);
  if (!cache) return load(signal);
  const scope = bindCount();
  return cache.read(
    key,
    async (request) => {
      const counts = await load(request);
      request.throwIfAborted();
      if (
        (counts.scope !== undefined &&
          counts.scope !== cache.scope.scope.replace(/:as$/, '')) ||
        !Number.isSafeInteger(counts.waiting) ||
        counts.waiting < 0
      )
        throw new Error('Inbox count is unavailable for this account.');
      if (
        !params &&
        scope === generation &&
        cache === boundCache &&
        currentConsoleSession()?.enabled
      )
        publish(counts);
      return counts;
    },
    signal
  ).refresh;
}

/** The header and the Inbox hear the same event. The second one reuses this. */
export async function renewInboxCounts(
  filters: Partial<InboxFilters> = {},
  signal?: AbortSignal,
  cache = currentConsoleSession()?.cache
): Promise<InboxCounts> {
  return (
    cache?.fresh<InboxCounts>(inboxCountKey(filters), 30_000) ??
    readInboxCounts(filters, signal, cache, async (request) => {
      // The header can reach its wait limit before the Home strip mounts.
      if (inboxCountKey(filters).filters.params) return null;
      try {
        const home = await cache?.joinBegun<HomeInbox | null>(
          homeQuery,
          request
        );
        return home?.counts ?? null;
      } catch (error) {
        request?.throwIfAborted();
        if ([401, 403].includes(readStatus(error) ?? 0)) throw error;
        return null;
      }
    })
  );
}

/** Advisory rows hidden by a dismissal that still matches their evidence. */
export async function readDismissed(
  signal?: AbortSignal
): Promise<DismissedRow[]> {
  return (
    await readJson<{ items: DismissedRow[] }>(`${INBOX}/dismissed`, signal)
  ).items;
}

/** The matched count for a filter, from the independent count read. */
export function matchedCount(
  counts: InboxCounts,
  filters: InboxFilters
): number {
  if (filters.others) return counts.for_others ?? 0;
  if (filters.state === 'decided') return counts.decided;
  if (filters.routed) return counts.routed_to_me ?? 0;
  if (filters.kind)
    return (
      (counts.by_kind[filters.kind] ?? 0) +
      (counts.mine_by_kind?.[filters.kind] ?? 0)
    );
  if (filters.group === 'problems') return groupCount(counts, 'problems');
  if (filters.group)
    return (
      groupCount(counts, 'requests') +
      (counts.by_kind.discoveries ?? 0) +
      counts.mine
    );
  return counts.waiting + counts.mine;
}

// ---------------------------------------------------------------------------
// One waiting count for the Inbox, Home and the navigation badge.
// ---------------------------------------------------------------------------

/** Same event name the old frame's header uses for its approvals badge. */
export const INBOX_COUNT_EVENT = 'preloop-pending-approvals';
/** Fired after any decision so every view of the queue re-reads together. */
export const INBOX_CHANGED_EVENT = 'preloop-inbox-changed';

export const INBOX_POLICIES_EVENT = 'preloop-inbox-policies';
let policyExpiry: number | undefined;

/** Retire even a preview read started while the reviewer was deciding. */
export function invalidateInboxPolicies(cache: ConsoleReadCache): void {
  cache.invalidate(policyProposalsEndpoint);
  if (cache !== currentConsoleSession()?.cache) return;
  clearTimeout(policyExpiry);
  window.dispatchEvent(new Event(INBOX_POLICIES_EVENT));
  if (published && cache === boundCache) publish(published);
}

/** Optional work has no bearing on the routed page, count or cursor. */
export async function refreshInboxPolicies(
  cache?: ConsoleReadCache,
  signal?: AbortSignal
): Promise<void> {
  if (!canPreviewPolicies(cache)) return;
  const scope = bindCount();
  await readPolicyPreview(cache, signal);
  if (signal?.aborted || scope !== generation || !canPreviewPolicies(cache))
    return;
  clearTimeout(policyExpiry);
  policyExpiry = undefined;
  const expires = policyPreview(cache)?.expires;
  if (expires) {
    policyExpiry = window.setTimeout(
      () => {
        if (scope !== generation || !canPreviewPolicies(cache)) return;
        window.dispatchEvent(new Event(INBOX_POLICIES_EVENT));
        if (published) publish(published);
        void refreshInboxPolicies(cache);
      },
      Math.min(Math.max(1, expires - Date.now()), 2147483647)
    );
  }
  window.dispatchEvent(new Event(INBOX_POLICIES_EVENT));
  if (published) publish(published);
}

let boundCache:
  NonNullable<ReturnType<typeof currentConsoleSession>>['cache'] | undefined;
let release: (() => void) | undefined;
let generation = 0;

/** Preserve the numeric event used by the classic frame. */
export class InboxCountEvent extends CustomEvent<number> {
  constructor(
    count: number,
    readonly partial: boolean,
    /** The decisions within `count`, when the server reports them. */
    readonly decisions?: number,
    /** False when the count was dropped, so nothing is known yet. */
    readonly known = true
  ) {
    super(INBOX_COUNT_EVENT, { detail: count });
  }
}

type BadgeSnapshot = Pick<
  InboxCounts,
  'waiting' | 'partial' | 'count' | 'scope' | 'next_expiry' | 'decisions'
> &
  Partial<Pick<InboxCounts, 'by_kind'>>;
let published: BadgeSnapshot | undefined;
let pendingDelta = 0;

/** Drop counts, unfinished reads and optimistic deltas with the old membership. */
function resetInboxCount(): void {
  generation++;
  clearTimeout(policyExpiry);
  policyExpiry = undefined;
  release?.();
  boundCache = undefined;
  release = undefined;
  const clear = published !== undefined;
  published = undefined;
  pendingDelta = 0;
  if (clear)
    window.dispatchEvent(new InboxCountEvent(0, false, undefined, false));
}

/** The cache the Inbox, Home and the badge read through, if any. */
export function currentInboxCache(): typeof boundCache {
  return currentConsoleSession()?.cache;
}

function bindCount(): number {
  const cache = currentConsoleSession()?.cache;
  if (cache !== boundCache) {
    resetInboxCount();
    boundCache = cache;
    release = cache?.onDispose(resetInboxCount);
  }
  return generation;
}

function publish(snapshot: BadgeSnapshot): void {
  const { waiting, count, scope, partial, next_expiry, decisions, by_kind } =
    snapshot;
  if (!Number.isSafeInteger(waiting) || waiting < 0) return;
  published = {
    waiting,
    count,
    scope,
    partial,
    next_expiry,
    decisions,
    by_kind,
  };
  const badge = inboxBadge(boundCache);
  window.dispatchEvent(
    new InboxCountEvent(
      badge?.waiting ?? Math.max(0, waiting + pendingDelta),
      !!(badge?.partial ?? partial),
      inboxDecisions()
    )
  );
}

/**
 * Waiting requests (approvals, questions, access requests and handed plan
 * steps) for the navigation badge, so notices never inflate it. Undefined when the server
 * does not report the split.
 */
export function inboxDecisions(): number | undefined {
  const decisions = published?.decisions;
  if (decisions === undefined || !Number.isSafeInteger(decisions)) return;
  // Pending policy reviews are decisions too, as in inboxBadge().
  const preview = policyPreview(boundCache)?.count ?? 0;
  return (
    Math.max(0, decisions + pendingDelta) +
    preview +
    inboxAsides(published).steps
  );
}

/** The last waiting count published to the badge, if any. */
export function inboxWaiting(): number | undefined {
  if (!published) return;
  return (
    inboxBadge(boundCache)?.waiting ??
    Math.max(0, published.waiting + pendingDelta)
  );
}

/** Navigation includes pending policy reviews, never in the tool subtotal. */
export function inboxBadge(
  cache: typeof boundCache
): BadgeSnapshot | undefined {
  const routed = routedInboxBadge(cache);
  if (!routed) return;
  const preview = policyPreview(cache);
  return preview
    ? {
        ...routed,
        waiting: routed.waiting + preview.count,
        partial: !!routed.partial || preview.partial,
      }
    : routed;
}

/** Routed counts alone drive Home backfill, personal hides and tool previews. */
export function routedInboxBadge(
  cache: typeof boundCache
): BadgeSnapshot | undefined {
  if (!cache || cache !== boundCache || !published) return;
  const waiting = Math.max(0, published.waiting + pendingDelta);
  // A local optimistic change has no trustworthy decision subtotal.
  return {
    ...published,
    waiting,
    count: pendingDelta ? undefined : published.count,
    decisions:
      published.decisions === undefined
        ? undefined
        : Math.max(0, published.decisions + pendingDelta),
  };
}

/** Only split a complete badge from the same unfiltered, scoped read. */
export function inboxBreakdown(
  cache: typeof boundCache,
  standalone?: BadgeSnapshot
): { decisions: number; others: number } | undefined {
  const badge = cache ? routedInboxBadge(cache) : standalone;
  if (
    (cache && !currentConsoleSession()?.enabled) ||
    !badge?.scope ||
    badge.partial ||
    (badge.next_expiry && !(Date.parse(badge.next_expiry) > Date.now()))
  )
    return;
  const decisions = badge.count;
  if (
    decisions === undefined ||
    !Number.isSafeInteger(decisions) ||
    decisions < 0 ||
    decisions > badge.waiting
  )
    return;
  return { decisions, others: badge.waiting - decisions };
}

/** Re-read the routed waiting count and publish it to the badge. */
export async function refreshInboxCount(): Promise<number | undefined> {
  const scope = bindCount();
  try {
    const counts = await readInboxCounts();
    if (scope !== generation) return undefined;
    if (!boundCache) publish(counts);
    return counts.waiting;
  } catch {
    return undefined;
  }
}

/**
 * Lower the badge and Home at once while a decision is in flight. Call the
 * returned function to settle: with `refused` the count is restored.
 */
export function pendingDecision(
  source?: HTMLElement,
  row?: InboxRow,
  refresh = true
): (refused: boolean) => void {
  const change = (pending: boolean) =>
    source &&
    row &&
    source.dispatchEvent(
      new CustomEvent('inbox-sending', {
        detail: { row, pending },
        bubbles: true,
        composed: true,
      })
    );
  change(true);
  const scope = bindCount();
  const decision = !row || DECISION_KINDS.has(row.kind);
  if (!decision)
    return () => {
      change(false);
    };
  pendingDelta -= 1;
  if (published !== undefined) publish(published);
  let settled = false;
  return (refused) => {
    if (settled || scope !== generation) return;
    settled = true;
    pendingDelta += 1;
    change(false);
    if (refused) {
      if (published !== undefined) publish(published);
    } else {
      if (published)
        published = {
          ...published,
          count: undefined,
          waiting: Math.max(0, published.waiting - 1),
          decisions:
            published.decisions === undefined
              ? undefined
              : Math.max(0, published.decisions - 1),
        };
      if (!refresh) {
        if (published) publish(published);
        return;
      }
      boundCache?.invalidate(
        'console.inbox',
        'console.inbox.count',
        'console.home.inbox'
      );
      window.dispatchEvent(new CustomEvent(INBOX_CHANGED_EVENT));
      void refreshInboxCount();
    }
  };
}

export const resetInboxCountForTest = resetInboxCount;

// ---------------------------------------------------------------------------
// Routes: the new frame mounts the unified Inbox on every Inbox address.
// ---------------------------------------------------------------------------

/** Inbox addresses, relative to `/console`. Old aliases keep working. */
export const INBOX_PATHS = [
  'inbox',
  'inbox/approvals',
  'attention',
  'approvals',
];

/**
 * Routes placed ahead of the aliases. They match only with the new console
 * on, so the old frame keeps attention-view and approvals-view unchanged.
 */
export function inboxRoutes(): Route[] {
  return INBOX_PATHS.map((path) => ({
    path,
    component: 'inbox-view',
    // Keep explicit classic bookmarks and report links on their original hosts.
    matchesSearch: (params: URLSearchParams) =>
      isNewConsole() &&
      params.get('classic') !== '1' &&
      !isReportLink(params) &&
      !(path.endsWith('approvals') && params.has('conversation_id')),
  }));
}

/**
 * Whether a legacy Inbox leaf should hand over to the unified Inbox.
 *
 * On a cold load the router attaches attention-view or approvals-view before
 * the shell knows the person's frame. Those leaves call this, like the Flows
 * list does: `undefined` means the answer is already known to be "keep the
 * legacy page" (no shell is resolving and the old frame is on), so the old
 * frame starts exactly as before, without waiting a tick.
 */
export function unifiedInboxKnownOff(search = window.location.search): boolean {
  return (
    new URLSearchParams(search).get('classic') === '1' ||
    (!consoleSessionResolving() && !isNewConsole())
  );
}

/** Wait for the frame, then say whether the unified Inbox replaces the page. */
export async function unifiedInboxChosen(
  search = window.location.search
): Promise<boolean> {
  if (unifiedInboxKnownOff(search)) return false;
  const session = await consoleSessionReady();
  return (
    Boolean(session?.enabled) &&
    new URLSearchParams(search).get('classic') !== '1'
  );
}

/** Return information is memory-only and scoped to the current membership. */
export interface InboxReturn {
  href: string;
  id: string;
  marker: string;
  link: string;
  top: number;
  start: number;
  expanded: string[];
  filtersOpen: boolean;
}

export const inboxOrigins = new WeakMap<ConsoleReadCache, InboxReturn>();
export function inboxOrigin(): string {
  const cache = currentConsoleSession()?.cache;
  const saved = cache && !cache.disposed ? inboxOrigins.get(cache) : undefined;
  return saved?.link === location.href ? saved.href : '/console/inbox';
}
