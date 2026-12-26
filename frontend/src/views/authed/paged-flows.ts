import { flowGroups, type FlowGroupBy } from '../../run-groups-api';
import type { FlowGroupVisit } from './grouped-flows';
import { flowTriggerSummary } from '../../utils/flow-trigger';
import { ActivityRefresh } from '../../utils/activity-refresh';
import { onLiveReturn } from '../../utils/live-return';
import { RUNNING_STATUSES } from '../../utils/execution';
import { readPagedList } from '../../utils/console-snapshot';
import { focusFormTitle, type FormRequest } from '../../services/console-form';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import { html, nothing, type LitElement } from 'lit';
import { withSafeIcon } from '../../utils/icon-name';
import type {
  FlowFilterState,
  FlowRange,
  FlowListItem,
  FlowListRow,
} from './flows-view';
import {
  ApiError,
  fetchWithAuth,
  flowWriteErrorMessage,
  type FlowSummary,
} from '../../api';
import { REST_API_PREFIX } from '../../api-path';
import type { CursorPage } from '../../console-paging';
import { consoleRouteLoaders } from '../../components/console-route-loaders';
import { type ConsoleRouteSkeleton } from '../../components/console-route-skeleton';
import {
  type ConsoleWindowedList,
  type ListAnchor,
} from '../../components/console-windowed-list';
import '../../components/console-windowed-list';
import { warmOnIntent } from '../../console-intent';
import { ConsoleWrites } from '../../console-optimistic-write';
import {
  CONSOLE_PAGE_SIZE,
  ConsolePager,
  type CursorSource,
} from '../../console-paging';
import {
  type ConsoleReadCache,
  readStatus,
  SectionRefused,
} from '../../console-read-cache';
import { enterConsolePage } from '../../console-transition';
import type { RouterLocation } from '../../router';
import { hasPermission } from '../../permissions';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import { formatRelativeTime } from '../../utils/date';

import type { ExecutionSubjectSource } from '../../utils/execution-subject';
import { scrollerOf } from './grouped-list';
import {
  flowListVisit,
  rememberFlow,
  type FlowListSession,
} from './flows-route';

const flows = REST_API_PREFIX + '/flows';
const affected = ['flows', 'flows.count', 'flow.summary', 'home'];
/** A run started or changed status, as the live stream describes it. */
export interface RunEvent {
  type: string;
  execution_id: string;
  flow_id?: string;
  timestamp?: string;
  payload: { status: string; end_time?: string; flow_name?: string };
}

/** Logs and tool calls share the topic, but change nothing in a list. */
export function runEvent(message: any): RunEvent | null {
  return (message?.type === 'execution_started' ||
    message?.type === 'status_update') &&
    typeof message.execution_id === 'string' &&
    typeof message.payload?.status === 'string'
    ? message
    : null;
}

/**
 * Apply a run event to its flow's statistics in place.
 *
 * @returns Whether the event replaced the flow's last run.
 */
export function applyRun(row: FlowListItem, event: RunEvent): boolean {
  const stats: Record<string, any> | null | undefined = row.execution_stats;
  if (!stats) return false;
  const { execution_id: id, payload } = event;
  const at = event.timestamp ?? new Date().toISOString();
  const running = RUNNING_STATUSES.has(payload.status);
  const last = stats.last_run;
  const add = (key: string, by: number): void => {
    if (typeof stats[key] === 'number')
      stats[key] = Math.max(0, stats[key] + by);
  };
  if (last?.id === id) {
    if (RUNNING_STATUSES.has(last.status) && !running) {
      add('running_execs', -1);
      if (payload.status === 'FAILED') add('failed', 1);
    }
    stats.last_run = {
      ...last,
      status: payload.status,
      end_time: running ? null : (payload.end_time ?? at),
    };
    return false;
  }
  if (event.type !== 'execution_started') return false;
  stats.last_run = {
    id,
    status: payload.status,
    start_time: at,
    end_time: null,
  };
  stats.last_run_at = at;
  for (const key of ['runs', 'total_execs', 'running_execs']) add(key, 1);
  return true;
}

type FlowPage = CursorPage<FlowListItem> & { total?: number };

export interface FlowQuery {
  filters: FlowFilterState;
  range: FlowRange;
  sort: string[];
}

type FlowAnchor = ListAnchor & { pageScroll?: number };

interface FlowVisit {
  anchor?: FlowAnchor;
  query: FlowQuery;
  since?: string;
  grouping: FlowGroupBy | '';
  groups: FlowGroupVisit;
}
const anchors = new WeakMap<ConsoleReadCache, Map<string, FlowVisit>>();
const initial: FlowQuery = {
  filters: { query: '', presets: [], statuses: [] },
  range: 'month',
  sort: ['-last_run'],
};

/** Clear measurements in place so retained row and subject references stay valid. */
export function withholdFlowUsage(rows: FlowListItem[]): void {
  for (const row of rows) {
    const stats = row.execution_stats;
    if (!stats) continue;
    stats.cost = null;
    stats.window_unpriced_requests = null;
    stats.unpriced_requests = null;
    stats.estimated_cost = null;
    stats.token_usage = null;
  }
}

/** Cache only display fields. Never retain configuration, subjects or their URLs. */
function project(summary: FlowSummary, usage: boolean): FlowListItem {
  const stats = summary.execution_stats;
  const last = stats?.last_run;
  return withSafeIcon({
    id: summary.id,
    name: summary.name,
    is_preset: summary.is_preset,
    account_id: summary.account_id ?? undefined,
    is_enabled: summary.is_enabled,
    retired_at: summary.retired_at ?? null,
    description: summary.description ?? undefined,
    icon: summary.icon ?? undefined,
    model_health: summary.model_health,
    ci_only: summary.ci_only,
    agent_type: summary.agent_type,
    revision: summary.revision ?? undefined,
    source_preset_id: summary.source_preset_id,
    trigger_event_source: summary.trigger_event_source ?? undefined,
    trigger_event_types: summary.trigger_event_types ?? undefined,
    schedule_state: summary.schedule_state,
    execution_stats: stats
      ? {
          since: stats.since,
          runs: stats.runs,
          failed: stats.failed,
          cost: usage ? stats.cost : null,
          window_unpriced_requests: usage
            ? stats.window_unpriced_requests
            : null,
          token_usage: usage ? stats.token_usage : null,
          total_execs: stats.total_execs,
          running_execs: stats.running_execs,
          last_run_at: stats.last_run_at,
          last_run: last && {
            id: last.id,
            status: last.status,
            start_time: last.start_time,
            end_time: last.end_time,
          },
        }
      : stats,
  });
}

export const GROUPING_KEY = 'preloop.console.flows.group';

/** Flows at or above this count open grouped by preset, unless chosen. */
export const LARGE_FLOW_ACCOUNT = 300;

function grouping(
  value: string | null | undefined
): FlowGroupBy | 'none' | null {
  return value === 'preset' ||
    value === 'tracker' ||
    value === 'pool' ||
    value === 'state' ||
    value === 'none'
    ? value
    : null;
}

/**
 * The person's last explicit grouping on this device, `none` for an explicit
 * flat list, or null when they never chose.
 */
export function savedGrouping(): FlowGroupBy | 'none' | null {
  try {
    return grouping(localStorage.getItem(GROUPING_KEY));
  } catch {
    return null;
  }
}

/** The grouping a Flows address names (`?group=`), or null when it names none. */
export function addressGrouping(
  search: string = location.search
): FlowGroupBy | 'none' | null {
  return grouping(new URLSearchParams(search).get('group'));
}

/**
 * The address first, so a shared or reopened link shows the same view, then
 * the saved choice; ungrouped when neither names one.
 */
export function readGrouping(
  search: string = location.search
): FlowGroupBy | '' {
  const chosen = addressGrouping(search) ?? savedGrouping();
  return chosen && chosen !== 'none' ? chosen : '';
}

const ADDRESS_STATUSES = new Set([
  'enabled',
  'paused',
  'draft',
  'scheduled',
  'retired',
  'failing',
]);
const ADDRESS_RANGES: Record<string, FlowRange> = {
  '24h': 'day',
  '7d': 'week',
  '30d': 'month',
  '1y': 'year',
};

/** What a Flows address names besides the grouping; absent keys name nothing. */
export interface FlowAddressFilters {
  statuses?: FlowFilterState['statuses'];
  presets?: string[];
  range?: FlowRange;
}

function listParam(params: URLSearchParams, key: string): string[] {
  return params
    .getAll(key)
    .flatMap((value) => value.split(','))
    .map((value) => value.trim())
    .filter(Boolean);
}

/**
 * Status, flow type and range named by `?status=paused,failing&type=custom
 * &range=7d`. Unknown values are dropped, so a stale link opens what it can.
 */
export function addressFilters(
  search: string = location.search
): FlowAddressFilters {
  const params = new URLSearchParams(search);
  const named: FlowAddressFilters = {};
  if (params.has('status'))
    named.statuses = [
      ...new Set(
        listParam(params, 'status').filter((s) => ADDRESS_STATUSES.has(s))
      ),
    ] as FlowFilterState['statuses'];
  if (params.has('type'))
    named.presets = [...new Set(listParam(params, 'type'))].slice(0, 50);
  const range = params.get('range') ?? '';
  if (Object.prototype.hasOwnProperty.call(ADDRESS_RANGES, range))
    named.range = ADDRESS_RANGES[range];
  else if (
    range === 'day' ||
    range === 'week' ||
    range === 'month' ||
    range === 'year'
  )
    named.range = range;
  return named;
}

/**
 * The address parameters for a Flows view. The 30 day default and empty
 * filters leave the address, so a plain list keeps a plain address.
 */
export function filterAddress(
  filters: FlowFilterState,
  range: FlowRange
): Record<string, string | null> {
  const label = Object.entries(ADDRESS_RANGES).find(([, r]) => r === range);
  return {
    status: filters.statuses.join(',') || null,
    // Older pinned links use preset. Remove it when writing the current
    // selection so clearing a type also clears it on reload.
    preset: null,
    type: filters.presets.join(',') || null,
    range: range === 'month' ? null : (label?.[0] ?? null),
  };
}

export function rangeStartDate(range: FlowRange): string {
  const date = new Date(Date.now());
  if (range === 'year') date.setFullYear(date.getFullYear() - 1);
  else
    date.setTime(
      date.getTime() -
        (range === 'day' ? 1 : range === 'week' ? 7 : 30) * 86400000
    );
  return date.toISOString();
}

function read(
  path: string,
  signal: AbortSignal,
  refuseUsage?: () => void
): Promise<Response> {
  return readPagedList('flows', signal, async () => {
    const response = await fetchWithAuth(flows + path, {
      signal,
      passive: true,
    });
    // Only an explicit refusal of the ordering leaves the list authorized.
    if (response.status === 403 && refuseUsage) {
      const body = await response.json().catch(() => null);
      signal.throwIfAborted();
      if (body?.detail === 'Cost access required') {
        refuseUsage();
        throw new SectionRefused();
      }
    }
    if (!response.ok)
      throw new ApiError('Could not load flows.', response.status);
    return response;
  });
}

function total(response: Response): number | undefined {
  const header = response.headers.get('X-Total-Count');
  return header && /^\d+$/.test(header) ? Number(header) : undefined;
}

function listQuery({ filters, sort, range }: FlowQuery) {
  return {
    resource: 'flows',
    filters: { ...filters },
    range,
    sort: sort.join(','),
  };
}

/** How long live activity reuses the total behind a filtered list. */
const ACCOUNT_TOTAL_MS = 5 * 60_000;
/** A page and its count that start this close together share one cutoff. */
const CUTOFF_MS = 10_000;

function source(
  { filters, sort, range }: FlowQuery,
  usage = false,
  subjects?: WeakMap<FlowListItem, ExecutionSubjectSource>,
  refuseUsage?: () => void
): CursorSource<FlowListItem> {
  const params = new URLSearchParams();
  if (filters.query.trim()) params.set('search', filters.query.trim());
  for (const value of filters.presets) params.append('type', value);
  for (const value of filters.statuses) params.append('status', value);
  // One boundary for all pages and their count. Whichever starts first renews
  // it, and the other one of the same refresh finds it still current.
  let since = rangeStartDate(range);
  let sinceAt = Date.now();
  const renewSince = (): void => {
    if (Date.now() - sinceAt < CUTOFF_MS) return;
    since = rangeStartDate(range);
    sinceAt = Date.now();
  };
  // The page states how many flows match. Only a filtered list has to ask
  // for the account's total as well.
  let accountTotal: number | undefined;
  let totalAt = 0;
  const describe = (summary: FlowSummary): FlowListItem => {
    const item = project(summary, usage);
    const run = summary.execution_stats?.last_run;
    if (subjects && run)
      subjects.set(item, {
        trigger_subject: run.trigger_subject,
        trigger_subject_url: run.trigger_subject_url,
        trigger_subject_ci: run.trigger_subject_ci,
        trigger_subject_ci_url: run.trigger_subject_ci_url,
      });
    return item;
  };
  const byUsage = sort.some((key) => /^-?(cost|tokens)$/.test(key));
  return {
    // Without a spend column there is nothing slow to leave out.
    preview:
      byUsage || !usage
        ? undefined
        : async (limit, signal) => {
            renewSince();
            const query = new URLSearchParams(params);
            query.set('stats_since', since);
            for (const key of sort) query.append('sort', key);
            const response = await read(
              `/summary?skip=0&limit=${limit}&include_stats=true&include_usage=false&${query}`,
              signal
            );
            return ((await response.json()) as FlowSummary[]).map((row) =>
              describe(row)
            );
          },
    async page(cursor, limit, signal): Promise<FlowPage> {
      const skip = Number(cursor);
      if (!skip) renewSince();
      const query = new URLSearchParams(params);
      query.set('stats_since', since);
      for (const key of sort) query.append('sort', key);
      const response = await read(
        `/summary?skip=${skip}&limit=${limit}&include_stats=true&${query}`,
        signal,
        byUsage ? refuseUsage : undefined
      );
      const summaries: FlowSummary[] = await response.json();
      const items = summaries.map(describe);
      const end = skip + items.length;
      const matching = total(response);
      return {
        items,
        total: matching,
        nextCursor:
          items.length === limit && end < (matching ?? Infinity)
            ? String(end)
            : null,
      };
    },
    // A large account opens grouped, which only the count can decide. With a
    // filter, a load the person caused asks for the account's total again.
    countFirst: !!params.size || !savedGrouping(),
    counted(pages) {
      const matched = (pages[0] as FlowPage | undefined)?.total;
      const known = Date.now() - totalAt < ACCOUNT_TOTAL_MS;
      const all = params.size ? (known ? accountTotal : undefined) : matched;
      return matched === undefined || all === undefined
        ? undefined
        : { matched, total: all };
    },
    async count(signal) {
      renewSince();
      const [all, filtered] = await Promise.all([
        read('?limit=0', signal),
        params.size
          ? read(
              '/summary?limit=0&stats_since=' +
                encodeURIComponent(since) +
                '&' +
                params,
              signal
            )
          : undefined,
      ]);
      // An unread body is reported as a cancelled request.
      await Promise.all([all.text(), filtered?.text()]);
      const count = total(all);
      const matched = filtered ? total(filtered) : count;
      if (count === undefined || matched === undefined)
        throw new Error('Count unavailable');
      accountTotal = count;
      totalAt = Date.now();
      return { matched, total: count };
    },
  };
}

// A foreground read joining an unfinished intent needs the very same
// statistics cutoff for its count, member pages and selection.
const warming = new WeakMap<
  ConsoleReadCache,
  { by: FlowGroupBy; since: string }
>();

/**
 * Warm the list's module and first page on a navigation link's intent, keyed
 * exactly as the pager reads it, so the visit starts from the cache.
 */
export function warmFlowsList(session: FlowListSession): () => Promise<void> {
  const { cache } = session;
  const common = {
    cache,
    allowed: () =>
      session.enabled && hasPermission(session.permissions, 'view_flows'),
    load: consoleRouteLoaders['flows-view'],
  };
  const flat = warmOnIntent({
    ...common,
    query: { ...listQuery(initial), cursor: null },
    summary: (signal) =>
      source(initial, hasPermission(session.permissions, 'view_cost')).page(
        null,
        CONSOLE_PAGE_SIZE,
        signal
      ),
  });
  return async () => {
    if (cache.disposed || !common.allowed()) return;
    const choice = savedGrouping();
    const automatic =
      !choice &&
      (cache.peek<{ total: number }>({
        ...listQuery(initial),
        resource: 'flows.count',
      })?.value.total ?? 0) >= LARGE_FLOW_ACCOUNT;
    const by = automatic ? 'preset' : choice;
    if (!by || by === 'none') return flat();
    return warmOnIntent({
      ...common,
      query: {
        resource: 'flows.groups',
        filters: { by, range: initial.range },
        cursor: null,
      },
      summary: async (signal) => {
        const intent = { by, since: rangeStartDate(initial.range) };
        warming.set(cache, intent);
        try {
          return await readPagedList('flows', signal, () =>
            flowGroups(
              by,
              { stats_since: intent.since },
              null,
              CONSOLE_PAGE_SIZE,
              signal
            )
          );
        } finally {
          if (warming.get(cache) === intent) warming.delete(cache);
        }
      },
    })();
  };
}

/** The opt-in list shares the existing flows-view route and leaves its legacy path intact. */
export class PagedFlows {
  pager!: ConsolePager<FlowListItem>;
  /** Subjects and signed links live only for this visit, outside the read cache. */
  private subjects = new WeakMap<FlowListItem, ExecutionSubjectSource>();

  subject(row: FlowListItem): ExecutionSubjectSource | undefined {
    return this.subjects.get(row);
  }

  private query!: FlowQuery;
  private key = '';
  private readonly changed: (busy: boolean) => void;
  private readonly writes: ConsoleWrites;
  private readonly pending = new Map<string, boolean>();
  private readonly cache: ConsoleReadCache;
  private readonly cleanup: Array<() => void> = [];
  private message = '';
  private connected = true;
  private refreshActive?: () => Promise<void>;
  private activeUnknown = false;
  /** Messages may have been missed, so the groups can be out of date. */
  private missed = false;
  private readonly activity = new ActivityRefresh(() => void this.revalidate());

  constructor(
    private readonly host: LitElement & { location?: RouterLocation },
    private readonly session: FlowListSession,
    changed: (busy: boolean) => void
  ) {
    this.cache = session.cache;
    this.writes = new ConsoleWrites(this.cache);
    this.changed = changed;
    // A lazy leaf can connect before the shell marks Back, so the list also
    // recognises its own history entry. Only an opaque id goes into history.
    const listed = /^\/console\/flows\/?$/.test(location.pathname);
    this.visit = listed ? flowListVisit() : '';
    if (this.visit || session.back)
      this.back = anchors.get(this.cache)?.get(this.visit);
    this.groupVisit = this.back?.groups ?? {};
  }

  private readonly visit: string;
  readonly groupVisit: FlowGroupVisit;
  /** This visit returns to the list: Back, Forward or the same entry. */
  private readonly back?: FlowVisit;

  get backQuery(): FlowQuery | undefined {
    return this.back?.query;
  }

  /** Return to an automatically grouped visit even after applying filters. */
  get backGrouping(): FlowGroupBy | '' | undefined {
    return this.back?.grouping;
  }

  private grouped: FlowGroupBy | '' = '';
  /** A grouped visit, including Back, has one cutoff for all pages and writes. */
  groupSince?: string;

  update(query: FlowQuery, grouped: FlowGroupBy | '' = ''): void {
    if (!this.allowed || !this.connected) return;
    const key = JSON.stringify(listQuery(query));
    if (key === this.key && this.grouped === grouped) return;
    if (!grouped) this.groupSince = undefined;
    else if (!this.groupSince || this.query?.range !== query.range) {
      const previous =
        !this.key && this.back?.query.range === query.range
          ? this.back.since
          : undefined;
      const intent = warming.get(this.cache);
      const joining =
        intent?.by === grouped &&
        query.range === initial.range &&
        !query.filters.query.trim() &&
        !query.filters.presets.length &&
        !query.filters.statuses.length;
      this.groupSince =
        previous ?? (joining ? intent.since : rangeStartDate(query.range));
    }
    this.grouped = grouped;
    this.key = key;
    this.query = query;
    const previous = this.pager;
    this.pager = new ConsolePager(
      this.cache,
      listQuery(query),
      source(
        query,
        this.can('view_cost') && !this.usageRefused,
        this.subjects,
        () => {
          this.usageRefused = true;
          this.withdrawUsage();
          this.host.requestUpdate();
        }
      ),
      () => {
        if (this.connected)
          this.changed(
            !this.pager.ready && !this.pager.pageFailed && this.allowed
          );
        this.restoreList();
      }
    );
    previous?.disconnect();
    if (!grouped) this.refresh();
  }

  private refresh(): void {
    void this.activity.run(() => this.pager.refresh());
  }

  /** Live activity re-reads the rows, never the read already under way. */
  private async revalidate(): Promise<void> {
    if (!this.connected || !this.allowed) return;
    const active = this.activeUnknown ? this.refreshActive?.() : undefined;
    this.activeUnknown = false;
    const { missed } = this;
    this.missed = false;
    await this.activity.run(async () => {
      await Promise.all([
        active,
        !this.grouped
          ? this.pager.revalidate()
          : missed
            ? this.host.renderRoot
                .querySelector('console-flow-groups')
                ?.revalidate()
            : undefined,
      ]);
    });
  }

  /** This tab may have missed events. Check behind the rows on screen. */
  returned(): void {
    if (!this.allowed) return;
    this.activeUnknown = this.missed = true;
    this.activity.prompt();
  }

  /** Show a run's start or result on its flow before the next read. */
  private noteRun(event: RunEvent): void {
    const { flow_id: flowId } = event;
    if (!flowId || !this.pager) return;
    this.pager.patch(flowId, (row) => {
      if (this.shared(row)) return;
      // The subject on file belongs to the run this one replaces.
      if (applyRun(row, event)) this.subjects.delete(row);
    });
  }

  usageRefused = false;

  /** Cancel any page that started with the previous grants. */
  withdrawUsage(): void {
    this.cache.invalidate('flows');
    if (this.pager) withholdFlowUsage(this.pager.rows);
  }

  invalidate(): void {
    this.cache.invalidate(...affected);
    if (this.connected && this.allowed && !this.grouped) this.refresh();
  }

  can(permission: string): boolean {
    return this.allowed && hasPermission(this.session.permissions, permission);
  }

  shared(row: FlowListItem): boolean {
    return !!row.account_id && row.account_id !== this.cache.scope.account;
  }

  get allowed(): boolean {
    return (
      !this.cache.disposed &&
      hasPermission(this.session.permissions, 'view_flows')
    );
  }

  private get list(): ConsoleWindowedList<FlowListRow> | null {
    return this.host.renderRoot.querySelector('flow-windowed-list');
  }

  connect(
    query: FlowQuery,
    refreshActive: () => Promise<void>,
    noteActive: (event: RunEvent) => boolean,
    grouped: FlowGroupBy | '' = ''
  ): void {
    if (!this.allowed) return;
    this.refreshActive = refreshActive;
    this.update(query, grouped);
    const unsubscribe = unifiedWebSocketManager.subscribe(
      'flow_executions',
      (message) => {
        const event = runEvent(message);
        if (!event || !this.allowed) return;
        this.noteRun(event);
        if (!noteActive(event)) this.activeUnknown = true;
        this.cache.expire('flow.summary', 'home');
        this.activity.request();
      }
    );
    this.cleanup.push(
      unsubscribe,
      onLiveReturn(() => {
        this.activeUnknown = this.missed = true;
        this.cache.expire('flow.summary', 'home');
        this.activity.request();
      }),
      this.cache.onDispose(() => this.disconnect())
    );
    void this.host.updateComplete.then(async () => {
      if (!this.connected) return;
      const skeleton = this.host.renderRoot.querySelector<ConsoleRouteSkeleton>(
        'console-route-skeleton'
      );
      if (!skeleton) return;
      if (!this.session.transitioned)
        this.cleanup.push(
          enterConsolePage(skeleton, this.host.location?.transitionStart)
        );
      await skeleton.updateComplete;
      if (!this.connected) return;
      const anchor = this.back?.anchor;
      if (!anchor || !this.list) {
        skeleton.focusHeading();
        return;
      }
      // A cold return can mount the table before the page is available.
      this.restoreAnchor = anchor;
      this.restoreList();
    });
  }

  private restoreAnchor?: FlowAnchor;
  private pageScroll?: number;

  rememberRow(id: string, event: MouseEvent | KeyboardEvent): void {
    // The shell scrolls independently of the table and detaches before disconnect.
    this.pageScroll = scrollerOf(this.host).scrollTop;
    rememberFlow(this.cache, id, event);
  }

  private restoreList(): void {
    const anchor = this.restoreAnchor;
    if (!anchor || !this.connected || !this.pager.ready) return;
    this.restoreAnchor = undefined;
    void this.host.updateComplete.then(async () => {
      if (!this.connected || !this.allowed || !this.list) return;
      const list = this.list;
      await list.updateComplete;
      if (!this.connected || !list.isConnected) return;
      await list.restore(anchor);
      if (
        anchor.pageScroll !== undefined &&
        this.connected &&
        this.allowed &&
        this.list === list &&
        list.isConnected
      )
        scrollerOf(this.host).scrollTop = anchor.pageScroll;
    });
  }

  disconnect(): void {
    if (!this.connected) return;
    this.connected = false;
    const anchor = this.list?.anchor();
    if ((anchor || this.grouped) && this.allowed) {
      const entries = anchors.get(this.cache) ?? new Map<string, FlowVisit>();
      entries.set(this.visit, {
        anchor: anchor && { ...anchor, pageScroll: this.pageScroll },
        query: this.query,
        since: this.groupSince,
        grouping: this.grouped,
        groups: this.groupVisit,
      });
      while (entries.size > 8) entries.delete(entries.keys().next().value!);
      anchors.set(this.cache, entries);
    }
    if (this.cache.disposed) anchors.delete(this.cache);
    this.pending.clear();
    this.subjects = new WeakMap();
    this.message = '';
    this.activity.reset();
    for (const release of this.cleanup.splice(0)) release();
    this.pager?.disconnect();
    this.pausePager?.disconnect();
    this.host.requestUpdate();
  }

  /**
   * Row intent only fetches the detail page's module. There is no per-id
   * summary endpoint, and an offset read can miss after inserts or deletes,
   * so a row never warms data.
   */
  private rowModule?: Promise<unknown>;
  warmRow = (): void => {
    if (this.cache.disposed || !this.connected || !this.allowed) return;
    this.rowModule ??= consoleRouteLoaders['flow-view']().catch(() => {
      this.rowModule = undefined;
    });
  };

  private pausePager?: ConsolePager<FlowListItem>;
  private pauseSelection: string | null = null;

  async openConsoleForm({ id, signal }: FormRequest): Promise<void> {
    if (
      id !== 'flow.pause' ||
      signal.aborted ||
      !this.allowed ||
      !hasPermission(this.session.permissions, 'edit_flows')
    )
      return;
    this.pauseSelection = '';
    this.pausePager?.disconnect();
    const query: FlowQuery = {
      ...initial,
      filters: { ...initial.filters, statuses: ['enabled'] },
      sort: ['flow'],
    };
    this.pausePager = new ConsolePager(
      this.cache,
      listQuery(query),
      source(query),
      () => this.host.requestUpdate()
    );
    void this.pausePager.refresh();
    signal.addEventListener('abort', this.closePause, { once: true });
    this.host.requestUpdate();
    await focusFormTitle(this.host, signal);
  }

  private closePause = (): void => {
    this.pauseSelection = null;
    this.pausePager?.disconnect();
    this.pausePager = undefined;
    this.host.requestUpdate();
  };

  /** Find never chooses or changes a flow on the person's behalf. */
  renderPause(): unknown {
    if (this.pauseSelection === null || !this.pausePager) return nothing;
    const pager = this.pausePager;
    const enabled = pager.rows.filter(
      (row) =>
        row.is_enabled && !row.retired_at && !row.is_preset && !this.shared(row)
    );
    const selected = enabled.find((row) => row.id === this.pauseSelection);
    return html`<sl-dialog
      label="Pause flow"
      open
      @sl-request-close=${this.closePause}
    >
      <p>Active runs will finish. No new runs will start.</p>
      <sl-select
        label="Flow"
        placeholder="Choose a flow"
        .value=${this.pauseSelection}
        @sl-change=${(event: Event) => {
          this.pauseSelection = (event.target as HTMLSelectElement).value;
          this.host.requestUpdate();
        }}
      >
        ${enabled.map((row) => html`<sl-option value=${row.id}>${row.name} · ${row.trigger_event_source === 'manual' ? 'Manual' : flowTriggerSummary(row, {}).label}</sl-option>`)}
      </sl-select>
      ${
        pager.pageFailed
          ? html`<p role="alert">
              Could not load flows.
              <button @click=${() => pager.retry()}>Retry</button>
            </p>`
          : pager.loading
            ? html`<p role="status">Loading flows…</p>`
            : pager.hasMore
              ? html`<sl-button @click=${() => pager.loadMore()}
                  >Load more</sl-button
                >`
              : !enabled.length
                ? html`<p>No enabled flows.</p>`
                : nothing
      }
      <sl-button slot="footer" @click=${this.closePause}>Cancel</sl-button>
      <sl-button
        slot="footer"
        variant="primary"
        ?disabled=${!selected || pager.pageFailed || !!pager.staleSince || this.writes.busy(selected.id)}
        @click=${() => {
          if (!selected?.is_enabled || this.pauseSelection !== selected.id)
            return;
          this.closePause();
          void this.toggle({ id: selected.id, status: 'enabled' });
        }}
        >Pause flow</sl-button
      >
    </sl-dialog>`;
  }

  pendingState(id: string): boolean | undefined {
    return this.pending.get(id);
  }

  busy(id: string): boolean {
    return this.writes.busy(id);
  }

  async toggle(row: Pick<FlowListRow, 'id' | 'status'>): Promise<void> {
    if (
      !this.connected ||
      !this.allowed ||
      !hasPermission(this.session.permissions, 'edit_flows')
    )
      return;
    const button = this.list?.shadowRoot?.querySelector<HTMLElement>(
      `[data-id="${CSS.escape(row.id)}"] .action button`
    );
    const next = row.status === 'paused';
    const path = '/' + encodeURIComponent(row.id);
    this.message = '';
    await this.writes.run({
      key: row.id,
      invalidate: affected,
      pending: () => {
        this.pending.set(row.id, next);
        this.host.requestUpdate();
        return () => {
          this.pending.delete(row.id);
          this.host.requestUpdate();
        };
      },
      send: async () => {
        const response = await fetchWithAuth(flows + path, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ is_enabled: next }),
        });
        const data = await response.json().catch(() => null);
        if (!response.ok)
          throw new ApiError(
            flowWriteErrorMessage(data, 'Could not update this flow.'),
            response.status
          );
        if (typeof data?.is_enabled !== 'boolean')
          throw new Error('Missing receipt');
        return data.is_enabled as boolean;
      },
      verify: async () => {
        const response = await fetchWithAuth(flows + path, { passive: true });
        if (!response.ok)
          throw new ApiError('Could not check this flow.', response.status);
        const actual = await response.json();
        if (typeof actual.is_enabled !== 'boolean')
          throw new Error('Missing state');
        return actual.is_enabled as boolean;
      },
      commit: (enabled) => {
        this.pending.delete(row.id);
        const current = this.pager.rows.find((item) => item.id === row.id);
        if (current) current.is_enabled = enabled;
        if (this.connected && !this.grouped) this.refresh();
      },
      refused: (error, verified) => {
        if (verified === next) return;
        this.message =
          verified !== undefined ||
          readStatus(error) === 409 ||
          readStatus(error) === 412
            ? 'This flow changed. Check its current state.'
            : error instanceof ApiError
              ? error.message
              : 'Could not confirm the change. Refresh before trying again.';
      },
      focus: () => {
        if (button?.isConnected) button.focus({ preventScroll: true });
      },
    });
    this.host.requestUpdate();
  }

  notice(): unknown {
    const pager = this.pager;
    const failed = pager.pageFailed || pager.countFailed;
    const age = pager.staleSince;
    return html`
      ${
        failed || this.message
          ? html`<div slot="notice" role="alert">
              ${this.message || (pager.pageFailed ? 'Could not load flows.' : 'Could not load the flow count.')}
              ${age ? 'Showing results saved ' + formatRelativeTime(new Date(age).toISOString()) + '.' : nothing}
              <sl-button
                size="small"
                @click=${async () => {
                  this.message = '';
                  await pager.retry();
                  if (!pager.pageFailed)
                    for (const row of pager.rows) this.writes.verified(row.id);
                  this.host.requestUpdate();
                }}
                >Retry</sl-button
              >
            </div>`
          : nothing
      }
    `;
  }
}
