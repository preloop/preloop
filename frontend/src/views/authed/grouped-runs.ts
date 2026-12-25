import { failureCategoryLabel } from '../../utils/failure-category';
import { disclose } from '../../console-motion';
import { bindRetryAccess, retryDisplayedRun } from './execution-retry';
import { pinControl } from '../../components/pin-view';
/**
 * Runs, grouped by flow, outcome or cause, for people on the new console.
 *
 * All reads of one view share a filter snapshot (`as_of`): the first groups
 * read returns it and every later read (counts, other tabs, filters, open
 * groups) echoes it, so totals and pages agree while new runs arrive. New
 * runs are announced, never inserted between the rows someone is reading.
 */
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import type { PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import { statusBadge, type StatusTone } from '../../utils/status-badge';
import { onLiveReturn } from '../../utils/live-return';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/drawer/drawer.js';
import {
  sendCommandToExecution,
  getRunners,
  getTrackers,
  getFlowSummaries,
} from '../../api';
import { CONSOLE_PAGE_SIZE } from '../../console-paging';
import { aheadOfVisit } from '../../console-read-cache';
import { currentConsoleSession } from '../../console-session';
import { readRunCase } from '../../work-case-api';
import { randomUuid } from '../../utils/random-uuid';
import { RunWindow } from './run-window';
import {
  countAllRuns,
  readAllRuns,
  sortLoadedRuns,
  type AllRunsFilters,
} from './all-runs';
import { caseHref, runTime, runSubject, runColumns } from './run-columns';
import {
  ListTable,
  renderListHeaders,
  renderListCells,
  renderHeaderColumnPicker,
  listTableStyles,
} from '../../table';
import {
  FLOW_EXECUTION_QUERY_MAX,
  FLOW_EXECUTION_STATUSES,
  FLOW_EXECUTION_STATUS_LABELS,
  isFlowExecutionStatus,
  type FlowExecutionStatus,
} from '../../utils/list-filters';
import {
  executionStatusLabel,
  executionModelCss,
  renderExecutionRunner,
  parkedRowTitle,
} from '../../utils/execution-presentation';
import {
  isManualRepair,
  canRetryExecution,
  confirmStopExecution,
} from '../../actions/flow-execution-actions';
import { consoleRouteLoaders } from '../../components/console-route-loaders';
import {
  type WorkSelectionDialog,
  type WorkDialogOptions,
} from '../../components/work-selection';
import '../../components/work-selection';
import {
  enterConsolePage,
  focusConsoleHeading,
  pressConsoleLink,
} from '../../console-transition';
import { hasPermission } from '../../permissions';
import { Router } from '../../router';
import {
  groupRuns,
  groupRunCount,
  runCount,
  runGroups,
  RUN_OUTCOMES,
  type RunCount,
  type RunFilters,
  type RunGroup,
  type RunGroupBy,
  type RunOutcome,
  type RunRow,
} from '../../run-groups-api';
import {
  ConnectionState,
  unifiedWebSocketManager,
} from '../../services/unified-websocket-manager';
import { formatLocalDateTime, formatRelativeTime } from '../../utils/date';
import { executionSubjectCss } from '../../utils/execution-subject';
import type { FlowListSession } from './flows-route';
import {
  chevron,
  cleanFilters,
  CursorChain,
  filterIcon,
  focusedAnchor,
  formatCount,
  formatSpend,
  groupedStyles,
  MenuState,
  placeholderGroups,
  plural,
  type PagePlace,
  readCount,
  rowMenu,
  searchIcon,
  scrollerOf,
  type MenuItem,
} from './grouped-list';

export type RunRange = '24h' | '7d' | '30d' | '90d' | '1y' | 'all';
const RANGES: Record<RunRange, { ms: number; words: string }> = {
  '24h': { ms: 864e5, words: 'in the last 24 hours' },
  '7d': { ms: 7 * 864e5, words: 'in the last 7 days' },
  '30d': { ms: 30 * 864e5, words: 'in the last 30 days' },
  '90d': { ms: 90 * 864e5, words: 'in the last 90 days' },
  '1y': { ms: 365 * 864e5, words: 'in the last year' },
  // The Range menu lists these in key order: shortest first, all dates last.
  all: { ms: 0, words: 'across all dates' },
};

/** The grouped views, and every run in one list. */
export type RunsView = RunGroupBy | 'all';

export interface RunsState {
  by: RunsView;
  search: string;
  flow: string;
  runner: string;
  tracker: string;
  outcomes: RunOutcome[];
  exact: FlowExecutionStatus;
  cause: string;
  after: string;
  before: string;
  sort: string;
  skipped: boolean;
  range: RunRange;
  /** When the range was anchored, so the range bound is a stable value. */
  anchor: string;
  asOf?: string;
}

const OUTCOME_LABEL: Record<RunOutcome, string> = {
  waiting: 'Waiting',
  running: 'Running',
  succeeded: 'Succeeded',
  failed: 'Failed',
  cancelled: 'Cancelled',
  skipped: 'Skipped',
};

function outcomeVariant(outcome: RunOutcome): StatusTone {
  if (outcome === 'failed') return 'danger';
  if (outcome === 'succeeded') return 'success';
  return 'neutral';
}

const TABS: ReadonlyArray<[RunsView, string]> = [
  ['flow', 'Flow'],
  ['outcome', 'Outcome'],
  ['cause', 'Cause'],
  ['all', 'All runs'],
];

/** Filters only the grouped reads have, by the name the panel gives them. */
const GROUP_ONLY = [
  ['runner', 'runner'],
  ['tracker', 'tracker'],
  ['cause', 'cause'],
  ['before', 'end date'],
] as const;

interface Visit extends PagePlace<RunsState> {
  groupPages: number;
  url: string;
  filtersOpen: boolean;
  groupWindow: RunWindow;
  memberWindow: RunWindow;
}
const visits = new WeakMap<FlowListSession['cache'], Map<string, Visit>>();
const RESOURCES = [
  'runs.groups',
  'runs.count',
  'runs.group.runs',
  'runs.group.count',
  'run-case',
  'home',
];
const cleared = {
  flow: '',
  search: '',
  runner: '',
  tracker: '',
  outcomes: [],
  skipped: true,
  cause: '',
  exact: 'all' as const,
  after: '',
  before: '',
};
/** The range bound of a page read ahead, so the visit asks the same thing. */
const warmed = new WeakMap<FlowListSession['cache'], string>();
const WARM_MS = 60_000;
function warmAnchor(cache: FlowListSession['cache']): string | undefined {
  const anchor = warmed.get(cache);
  return anchor && Date.now() - Date.parse(anchor) < WARM_MS
    ? anchor
    : undefined;
}
const remembered = new WeakMap<FlowListSession['cache'], string>();

const DISCLOSURE_SELECTOR =
  'button.detail-toggle, details.run-details > summary';
const DISCLOSURE_INTERRUPTS = [
  'focusin',
  'pointerdown',
  'keydown',
  'wheel',
  'touchmove',
];

/** Allow for the incoming control's 2px focus outline and 2px offset. */
export function disclosureScrollDelta(
  target: Element,
  outlet: HTMLElement,
  margin = 4
): number {
  const rect = target.getBoundingClientRect();
  const top = outlet.getBoundingClientRect().top + outlet.clientTop;
  const bottom = top + outlet.clientHeight;
  const start = rect.top - margin;
  const end = rect.bottom + margin;
  if (start < top) return Math.floor(start - top);
  if (end > bottom) return Math.ceil(end - bottom);
  return 0;
}

/** Older Run cases emitted this one bookmark. Other outcomes are unrelated. */
function legacyFailures(params: URLSearchParams): boolean {
  const outcomes = params.getAll('outcome');
  return outcomes.length === 1 && outcomes[0] === 'failed';
}

export function defaultRunsState(search = ''): RunsState {
  const params = new URLSearchParams(search);
  const group = params.get('group');
  const rawStatus =
    !params.has('status') &&
    !params.has('exact_status') &&
    legacyFailures(params)
      ? 'failed'
      : params.getAll('status').join(',');
  const status = rawStatus.toLowerCase();
  const exact = (
    params.get('exact_status') ||
    (!RUN_OUTCOMES.some((o) => o === status) ||
    (!group && rawStatus === rawStatus.toUpperCase())
      ? rawStatus
      : '')
  )
    .toUpperCase()
    .replace(/^TIMED_OUT$/, 'TIMEOUT');
  const outcomes = RUN_OUTCOMES.filter((outcome) =>
    status.split(',').includes(outcome)
  );
  const flow = params.get('flow_id') || params.get('flow') || '';
  const legacy: Record<string, RunRange> = {
    day: '24h',
    week: '7d',
    month: '30d',
    year: '1y',
  };
  const raw = params.get('range') ?? '';
  const range = Object.keys(legacy).includes(raw)
    ? legacy[raw]
    : (raw as RunRange);
  return {
    by:
      group === 'outcome' || group === 'cause' || group === 'all'
        ? group
        : 'flow',
    search: (params.get('q') ?? '').slice(0, FLOW_EXECUTION_QUERY_MAX),
    exact: isFlowExecutionStatus(exact) ? exact : 'all',
    cause: params.get('cause') ?? '',
    after: params.get('started_after') ?? params.get('from') ?? '',
    before: params.get('started_before') ?? params.get('to') ?? '',
    sort: params.get('sort') || '-started',
    runner: params.get('runner_id') ?? '',
    tracker: params.get('tracker_id') ?? '',
    outcomes,
    skipped: params.get('skipped') !== 'hidden',
    flow,
    range:
      range && Object.keys(RANGES).includes(range)
        ? range
        : flow ||
            (!group && (rawStatus || exact)) ||
            params.has('from') ||
            params.has('started_after')
          ? 'all'
          : '30d',
    anchor: new Date().toISOString(),
  };
}

/** The filters every run read of this view sends, as_of included. */
export function runFilters(state: RunsState): RunFilters {
  return {
    search: state.search.trim() || undefined,
    flow_id: state.flow || undefined,
    runner_id: state.runner || undefined,
    tracker_id: state.tracker || undefined,
    status: state.outcomes.length ? state.outcomes : undefined,
    exact_status: state.exact === 'all' ? undefined : state.exact,
    cause: state.cause || undefined,
    include_skipped:
      state.skipped ||
      state.outcomes.includes('skipped') ||
      state.exact === 'SKIPPED',
    started_before: state.before || undefined,
    started_after:
      state.after ||
      (state.range === 'all'
        ? undefined
        : new Date(
            Date.parse(state.anchor) - RANGES[state.range].ms
          ).toISOString()),
    as_of: state.asOf,
  };
}

function groupTotals(by: RunGroupBy, groups: readonly RunGroup[]): RunCount {
  const total = groups.reduce((sum, group) => sum + group.runs, 0);
  return { matched: total, total, groups: { [by]: groups.length } };
}

function filtered(state: RunsState): boolean {
  return Boolean(
    state.exact !== 'all' ||
    state.cause ||
    state.after ||
    state.before ||
    state.flow ||
    state.search.trim() ||
    state.runner ||
    state.tracker ||
    state.outcomes.length ||
    !state.skipped
  );
}

/** Read the first groups of Runs ahead of a likely first visit. */
export async function warmRuns(session: FlowListSession): Promise<void> {
  const { cache, permissions } = session;
  // A page opened before in this scope keeps its own bound and its rows.
  if (!hasPermission(permissions, 'view_flows') || visits.has(cache)) return;
  if (warmAnchor(cache)) return;
  const state = defaultRunsState();
  const { by, anchor } = state;
  if (by === 'all') return;
  const filters = runFilters(state);
  warmed.set(cache, anchor);
  await cache.read(
    {
      resource: 'runs.groups',
      filters: cleanFilters({ ...filters, by, as_of: anchor }),
      cursor: null,
    },
    aheadOfVisit((signal) =>
      runGroups(by, filters, null, CONSOLE_PAGE_SIZE, signal)
    )
  ).refresh;
}

@customElement('console-runs-page')
export class ConsoleRunsPage extends LitElement {
  @property({ attribute: false }) session!: FlowListSession;
  @state() private state: RunsState = defaultRunsState();
  @state() private count?: RunCount;
  @state() private countFailed = false;
  /** Filters taken off because the flat list cannot apply them. */
  @state() private dropped: string[] = [];
  @state() private open: string | null = null;
  private readonly expandedRuns = new Set<string>();
  @state() private filtersOpen = false;
  @state() private narrow = false;
  @state() private fresh = false;
  /** Live updates were away, so runs may have changed unseen. */
  @state() private missed = false;
  @state() private refusal?: { id: string; message: string };
  @state() private runnerChoices: Array<{ id: string; name: string }> = [];
  @state() private trackerChoices: Array<{ id: string; name: string }> = [];
  private readonly memberPages = new Map<string, number>();
  private readonly pending = new Map<string, string>();
  private confirming?: RunRow;
  private retryAllowed = () => false;
  private readonly menu = new MenuState(this);
  private groups?: CursorChain<RunGroup>;
  private members?: CursorChain<RunRow>;
  private renderedRows?: RunRow[];
  private disclosureVisible = false;
  private pendingDisclosure?: { target: HTMLElement; reveal: boolean };
  private lifetime = new AbortController();
  private cleanup: Array<() => void> = [];
  private searchTimer?: number;
  private media?: MediaQueryList;
  private observer?: IntersectionObserver;
  private resize?: ResizeObserver;
  private frame = 0;
  private scroller?: HTMLElement;
  private offset = 0;
  private lastAnchor: string | null = null;
  private url = '';
  private visit = '';
  private departing = false;
  private groupWindow = new RunWindow();
  private memberWindow = new RunWindow();
  private get canViewCost(): boolean {
    return hasPermission(this.session.permissions, 'view_cost');
  }
  private get columns() {
    return this.table.columns.filter((column) => column.available?.() ?? true);
  }
  private readonly table = new ListTable<RunRow>(this, {
    listId: 'flow-executions',
    columns: runColumns(
      (row) => this.runStatus(row),
      (event, row) => this.rememberLink(event, row, 'flow'),
      () => this.canViewCost
    ),
    mode: 'server',
    getRowId: (row) => row.id,
    onQueryChange: ({ sorting }) => {
      const order =
        sorting
          .filter(({ id }) => this.columns.some((col) => col.id === id))
          .map((entry) => (entry.desc ? '-' : '') + entry.id)
          .join(',') || '-started';
      if (order === this.state.sort) return;
      this.memberPages.clear();
      this.state = { ...this.state, sort: order };
      this.writeUrl();
      // The flat list orders what is loaded; the read stays newest first.
      if (this.open) this.expand(this.open, 1, true);
    },
  });
  private countTime?: number;
  private memberCountTime?: number;
  private countRequest?: AbortController;
  private memberRequest?: AbortController;
  @state() private memberCount?: number;
  @state() private memberCountFailed = false;
  @state() private choicesFailed = false;
  @state() private loadingChoices = false;
  @state() private flowChoices: Array<{ id: string; name: string }> = [];
  @state() private moreFlows = true;
  @state() private live =
    unifiedWebSocketManager.getState() === ConnectionState.CONNECTED;
  private wasLive = this.live;
  private tick?: number;
  private restoring = false;
  private get compact(): boolean {
    return (
      this.paneWidth < 900 ||
      (this.paneWidth < 1060 && window.matchMedia('(pointer:coarse)').matches)
    );
  }
  @state() private paneWidth = innerWidth;

  private readonly cancelDisclosureFocus = (): void => {
    if (!this.pendingDisclosure) return;
    this.pendingDisclosure = undefined;
    for (const event of DISCLOSURE_INTERRUPTS)
      this.ownerDocument.removeEventListener(
        event,
        this.cancelDisclosureFocus,
        true
      );
  };

  private readonly measure = (): void => {
    if (this.frame || !this.isConnected || this.lifetime.signal.aborted) return;
    this.frame = requestAnimationFrame(() => {
      this.frame = 0;
      if (!this.isConnected || this.cache.disposed) return;
      const root = this.renderRoot;
      const width = this.clientWidth;
      // Media queries can move the old control before Lit swaps layouts.
      // Keep its last measured visibility across the resize.
      if (width === this.paneWidth) this.rememberDisclosureVisibility();
      this.paneWidth = width;
      const scroller = scrollerOf(this);
      if (this.scroller !== scroller) {
        this.scroller?.removeEventListener('scroll', this.measure);
        this.scroller = scroller;
        scroller.addEventListener('scroll', this.measure, { passive: true });
      }
      // A detached or restoring list can report intrinsic placeholder
      // heights before the scroller returns to the saved window.
      if (this.restoring || this.departing) return;
      this.offset = scroller.scrollTop;
      const groups = this.groupWindow.measure(
        root.querySelector('[aria-label="Run groups"]'),
        this.groups?.rows.map((r) => r.key) ?? [],
        69
      );
      const members = this.memberWindow.measure(
        root.querySelector('.run-rows'),
        this.listedRuns.map((r) => r.id),
        this.compact ? 104 : 66
      );
      if (groups || members) this.requestUpdate();
      else if (this.pendingDisclosure) {
        // Focusing before the new rows have settled makes the disclosure
        // the scroll anchor while the window is still changing height.
        const { target, reveal } = this.pendingDisclosure;
        this.cancelDisclosureFocus();
        if (
          this.allowed &&
          this.shadowRoot?.contains(target) &&
          this.ownerDocument.hasFocus() &&
          this.ownerDocument.activeElement === this.ownerDocument.body
        ) {
          target.focus({ preventScroll: true });
          if (
            reveal &&
            this.shadowRoot.activeElement === target &&
            scroller !== this.ownerDocument.scrollingElement
          ) {
            const delta = disclosureScrollDelta(target, scroller);
            if (delta) scroller.scrollTop += delta;
          }
        }
      }
    });
  };

  protected override update(changed: PropertyValues): void {
    const doc = this.ownerDocument;
    const focused = this.shadowRoot?.activeElement;
    const row = focused?.matches(DISCLOSURE_SELECTOR)
      ? focused.closest<HTMLElement>('.run-rows > [data-window]')
      : null;
    const member = row?.dataset.window;
    const reveal = this.disclosureVisible;
    super.update(changed);

    // Lit can reinsert a pinned tbody when the window moves past it.
    if (
      focused instanceof HTMLElement &&
      doc.activeElement === doc.body &&
      this.shadowRoot?.contains(focused) &&
      focused.closest('table.run-rows > tbody[data-window]')
    )
      focused.focus({ preventScroll: true });

    // Only the opposite layout's disclosure in the same results can
    // inherit focus. A remembered Back anchor may no longer be active.
    const sameResults =
      this.renderedRows === this.members?.rows &&
      !changed.has('session') &&
      !changed.has('state');
    this.renderedRows = this.members?.rows;
    if (
      !sameResults ||
      doc.activeElement !== doc.body ||
      !this.isConnected ||
      this.departing ||
      this.restoring
    ) {
      this.cancelDisclosureFocus();
      return;
    }
    if (!member || !focused || focused.isConnected) return;
    const counterpart =
      focused.localName === 'summary'
        ? 'button.detail-toggle'
        : 'details.run-details > summary';
    const target = this.renderRoot.querySelector<HTMLElement>(
      `.run-rows > [data-window="${CSS.escape(member)}"] ${counterpart}`
    );
    if (!target) return;
    this.pendingDisclosure = { target, reveal };
    // User input takes precedence. Layout shifts can also fire scroll events.
    for (const event of DISCLOSURE_INTERRUPTS)
      doc.addEventListener(event, this.cancelDisclosureFocus, {
        capture: true,
        passive: true,
      });
  }

  protected updated(): void {
    this.measure();
    this.observer?.disconnect();
    for (const element of this.renderRoot.querySelectorAll('[data-more]'))
      this.observer?.observe(element);
    const live = this.members?.rows.some((row) => row.can_stop);
    if (live && !this.tick)
      this.tick = window.setInterval(() => this.requestUpdate(), 1000);
    if (!live && this.tick) {
      clearInterval(this.tick);
      this.tick = undefined;
    }
  }

  private rememberDisclosureVisibility(): void {
    const target = this.shadowRoot?.activeElement;
    // The outgoing button only needs to fit inside the outlet itself.
    this.disclosureVisible = !!(
      this.scroller &&
      target?.matches(DISCLOSURE_SELECTOR) &&
      disclosureScrollDelta(target, this.scroller, 0) === 0
    );
  }

  private rememberFocus(): void {
    this.lastAnchor = focusedAnchor(this.shadowRoot);
    this.rememberDisclosureVisibility();
    if (this.scroller) this.offset = this.scroller.scrollTop;
  }

  private warm(id: string): void {
    if (this.restoring || !this.allowed || this.cache.disposed) return;
    void consoleRouteLoaders['flow-execution-view']().catch(() => undefined);
    if (currentConsoleSession()?.cache === this.cache)
      void readRunCase(id, this.lifetime.signal).refresh.catch(() => undefined);
  }

  private get allowed(): boolean {
    return hasPermission(this.session.permissions, 'view_flows');
  }
  private get canExecute(): boolean {
    return hasPermission(this.session.permissions, 'execute_flows');
  }
  private get cache() {
    return this.session.cache;
  }

  /** Read by tests and Back restoration. */
  get viewState(): Readonly<RunsState> {
    return this.state;
  }

  connectedCallback(): void {
    super.connectedCallback();
    this.lifetime = new AbortController();
    this.departing = false;
    this.frame = 0;
    this.tick = undefined;
    this.scroller = undefined;
    this.menu.connect();
    this.media = window.matchMedia('(max-width: 767px)');
    this.narrow = this.media.matches;
    const narrow = (event: MediaQueryListEvent) =>
      (this.narrow = event.matches);
    this.media.addEventListener('change', narrow);
    this.cleanup.push(() => this.media?.removeEventListener('change', narrow));
    if (!this.allowed || this.cache.disposed) return;
    const cache = this.cache;
    const allowed = bindRetryAccess(this.session.permissions);
    this.retryAllowed = () =>
      currentConsoleSession()?.cache === cache && allowed();
    this.url = location.pathname + location.search;
    this.paneWidth = this.clientWidth || innerWidth;
    // A cold lazy route can connect after the shell's popstate flag resets.
    // Store only an opaque reference in browser history.
    this.visit = history.state?.runsVisit || randomUuid();
    history.replaceState(
      { ...history.state, runsVisit: this.visit },
      '',
      location.href
    );
    const entries = visits.get(this.cache);
    const saved = entries?.get(this.visit);
    const place = saved?.url === this.url ? saved : undefined;
    this.restoring = !!place;
    const query = location.search || remembered.get(this.cache) || '';
    const initial = defaultRunsState(query);
    const recent =
      entries &&
      [...entries.values()].reverse().find((item) => item.url === this.url);
    if (!place)
      initial.anchor =
        recent?.state.anchor ?? warmAnchor(this.cache) ?? initial.anchor;
    this.state = place ? { ...place.state } : initial;
    const sorting = this.state.sort
      .split(',')
      .map((sort) => ({
        id: sort.replace(/^-/, ''),
        desc: sort.startsWith('-'),
      }))
      .filter(({ id }) => this.columns.some((col) => col.id === id));
    this.table.setSorting(
      sorting.length ? sorting : [{ id: 'started', desc: true }]
    );
    this.dropGroupFilters();
    this.lastAnchor = place?.focus ?? null;
    this.filtersOpen = !!place?.filtersOpen && !this.narrow;
    this.resize = new ResizeObserver(this.measure);
    this.resize.observe(this);
    window.addEventListener('scroll', this.measure, {
      passive: true,
      signal: this.lifetime.signal,
    });
    this.observer = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (
          !entry.isIntersecting ||
          this.restoring ||
          !entry.target.isConnected
        )
          continue;
        if (!this.state.asOf) continue;
        const list =
          entry.target.getAttribute('data-more') === 'groups'
            ? this.groups
            : this.members;
        if (list && !list.failed && !list.loading) void list.more();
      }
    });
    const loaded = this.start(
      place ? place.open : this.namedGroup(),
      place?.pages ?? 1,
      place?.groupPages ?? 1
    );
    const groups = this.groups;
    const members = this.members;
    if (place) {
      this.groupWindow = place.groupWindow;
      this.memberWindow = place.memberWindow;
    }
    if (this.filtersOpen) void this.loadChoices();
    this.cleanup.push(
      unifiedWebSocketManager.subscribe('flow_executions', () => {
        if (!this.fresh) {
          this.fresh = true;
          // The first event must not abort the page's own first reads.
          this.cache.expire(...RESOURCES);
        }
      }),
      unifiedWebSocketManager.onStateChange((state) => {
        this.live = state === ConnectionState.CONNECTED;
        this.wasLive ||= this.live;
      }),
      onLiveReturn(() => {
        if (this.fresh) return;
        this.missed = true;
        this.cache.expire(...RESOURCES);
      }),
      this.cache.onDispose(() => {
        visits.delete(this.cache);
        remembered.delete(this.cache);
        this.lifetime.abort();
        this.countRequest?.abort();
        this.memberRequest?.abort();
        clearTimeout(this.searchTimer);
        this.members = this.groups = undefined;
        this.state = defaultRunsState();
        this.flowChoices = this.runnerChoices = this.trackerChoices = [];
        this.refusal = undefined;
        this.pending.clear();
        this.expandedRuns.clear();
        this.requestUpdate();
      })
    );
    void this.updateComplete.then(async () => {
      const page = this.renderRoot.querySelector<HTMLElement>('.page');
      if (page && !this.session.transitioned)
        this.cleanup.push(enterConsolePage(page));
      if (place) {
        // A cached prefix may end before the saved window. Only wait for
        // the missing chains, or the browser will clamp the offset.
        if ((groups?.pages ?? 0) < place.groupPages) await loaded.groups;
        if (place.open && (members?.pages ?? 0) < place.pages)
          await loaded.members;
        await this.updateComplete;
        const current = () =>
          this.isConnected &&
          !this.cache.disposed &&
          this.groups === groups &&
          this.members === members;
        const frame = () =>
          new Promise<void>((resolve) =>
            requestAnimationFrame(() => resolve())
          );
        await frame();
        if (current()) {
          const scroller = scrollerOf(this);
          scroller.scrollTop = place.scroll;
          // Content visibility can change row heights on the first frame.
          // The outlet can still be translating, so viewport coordinates
          // would add the entrance animation to the saved scroll offset.
          await frame();
          if (current()) {
            scroller.scrollTop = place.scroll;
            if (place.focus)
              this.anchor(place.focus)?.focus({ preventScroll: true });
          }
        }
        this.restoring = false;
        this.measure();
        if (!current()) return;
      }
      const heading = this.renderRoot.querySelector('h1');
      if (heading && !this.shadowRoot?.activeElement)
        focusConsoleHeading(heading);
    });
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.cancelDisclosureFocus();
    if (this.allowed && !this.cache.disposed) {
      const entries = visits.get(this.cache) ?? new Map<string, Visit>();
      entries.set(this.visit, {
        state: this.state,
        open: this.open,
        pages: this.members?.pages ?? 1,
        focus: focusedAnchor(this.shadowRoot) ?? this.lastAnchor,
        scroll: this.offset,
        groupWindow: this.groupWindow,
        memberWindow: this.memberWindow,
        url: this.url,
        filtersOpen: this.filtersOpen,
        groupPages: this.groups?.pages ?? 1,
      });
      while (entries.size > 8) entries.delete(entries.keys().next().value!);
      visits.set(this.cache, entries);
    }
    this.menu.disconnect();
    this.scroller?.removeEventListener('scroll', this.measure);
    this.resize?.disconnect();
    this.observer?.disconnect();
    this.countRequest?.abort();
    this.memberRequest?.abort();
    cancelAnimationFrame(this.frame);
    clearInterval(this.tick);
    this.lifetime.abort();
    this.groups?.dispose();
    this.members?.dispose();
    clearTimeout(this.searchTimer);
    for (const release of this.cleanup.splice(0)) release();
  }

  private anchor(name: string): HTMLElement | null {
    return this.renderRoot.querySelector<HTMLElement>(
      `[data-anchor="${CSS.escape(name)}"] a, a[data-anchor="${CSS.escape(name)}"], button[data-anchor="${CSS.escape(name)}"], [data-anchor="${CSS.escape(name)}"] button`
    );
  }

  /**
   * The one group a link names: its flow, or its cause. A link that says
   * "open these runs" shows the runs, not one closed line about them.
   */
  private namedGroup(): string | null {
    const { by, flow, cause } = this.state;
    return (by === 'flow' ? flow : by === 'cause' ? cause : '') || null;
  }

  private keyFilters(extra: object = {}) {
    return cleanFilters({ ...runFilters(this.state), ...extra });
  }

  /** The flat list says which filters it dropped; it never ignores one. */
  private dropGroupFilters(): void {
    this.dropped =
      this.state.by === 'all'
        ? GROUP_ONLY.filter(([key]) => this.state[key]).map(([, name]) => name)
        : [];
    if (this.dropped.length)
      this.state = {
        ...this.state,
        runner: '',
        tracker: '',
        cause: '',
        before: '',
      };
  }

  private allFilters(): AllRunsFilters {
    const { search, flow, outcomes, exact } = this.state;
    const { started_after, include_skipped } = runFilters(this.state);
    return {
      search,
      flow,
      outcomes,
      exact,
      skipped: include_skipped ?? true,
      startedAfter: started_after,
    };
  }

  /** Read every run, newest first, a page at a time. */
  private readAll(pages: number, previous?: CursorChain<RunRow>) {
    const filters = this.allFilters();
    // The list read has no snapshot. This only opens the row actions that
    // wait for one, and is dropped again on the way back to the groups.
    if (!this.state.asOf)
      this.state = { ...this.state, asOf: this.state.anchor };
    if (!previous) {
      this.memberWindow.clear();
      this.expandedRuns.clear();
      this.memberCount = undefined;
    }
    this.groups = undefined;
    this.open = null;
    this.readCount();
    const access = { cost: this.canViewCost, execute: this.canExecute };
    this.members = new CursorChain<RunRow>(
      this.cache,
      'runs.group.runs',
      cleanFilters({ by: 'all', ...access, ...filters }),
      (cursor, limit, signal) =>
        readAllRuns(filters, access, cursor, limit, signal),
      () => this.requestUpdate()
    );
    if (previous?.ready) this.members.retain(previous);
    return { groups: this.members.load(Math.max(1, pages)) };
  }

  /** (Re)read the groups and count for the current state. */
  private start(
    open: string | null = null,
    pages = 1,
    groupPages = 1,
    refresh = false
  ): { groups: Promise<void>; members?: Promise<void> } {
    const all = this.state.by === 'all';
    const previousRows = refresh ? this.members : undefined;
    const previous = refresh ? (all ? this.members : this.groups) : undefined;
    if (!previous) this.groupWindow.clear();
    this.memberPages.clear();
    this.countRequest?.abort();
    this.memberRequest?.abort();
    if (!previous) {
      this.count = undefined;
      this.countTime = undefined;
    }
    this.countFailed = false;
    this.groups?.dispose();
    this.members?.dispose();
    if (!previous) {
      this.members = undefined;
      this.open = null;
    }
    if (this.state.by === 'all') return this.readAll(pages, previousRows);
    const by = this.state.by;
    const filters = runFilters(this.state);
    const previousGroups = refresh ? this.groups : undefined;
    this.groups = new CursorChain<RunGroup>(
      this.cache,
      'runs.groups',
      this.keyFilters({ by, as_of: this.state.anchor }),
      (cursor, limit, signal) =>
        runGroups(
          by,
          { ...filters, as_of: this.state.asOf },
          cursor,
          limit,
          signal
        ),
      () => this.requestUpdate(),
      (page) => {
        const asOf = (page as { as_of?: string }).as_of;
        if (asOf && asOf !== this.state.asOf) {
          this.state = { ...this.state, asOf };
          // One page with every group already adds up to the total.
          this.readCount(
            page.next_cursor === null && !filtered(this.state)
              ? groupTotals(by, page.items)
              : undefined
          );
          if (open && (!this.open || this.open === open))
            this.expand(open, pages, true, refresh);
        }
      }
    );
    if (previousGroups?.ready) this.groups.retain(previousGroups);
    if (this.state.asOf) this.readCount();
    const members =
      this.state.asOf && open ? this.expand(open, pages) : undefined;
    return { groups: this.groups.load(Math.max(1, groupPages)), members };
  }

  private readCount(known?: RunCount): void {
    this.countRequest?.abort();
    const request = (this.countRequest = new AbortController());
    const filters = runFilters(this.state);
    const all = this.state.by === 'all' ? this.allFilters() : null;
    this.countFailed = false;
    let read: ReturnType<typeof readCount<RunCount>>;
    try {
      read = readCount(
        this.cache,
        'runs.count',
        // A count added up from one page knows only this grouping.
        all
          ? cleanFilters({ by: 'all', ...all })
          : this.keyFilters({ by: this.state.by }),
        all
          ? async (signal) => {
              const matched = await countAllRuns(all, signal);
              return {
                matched,
                total: matched,
                groups: { flow: 0, outcome: 0, cause: 0 },
              };
            }
          : (signal) =>
              known ? Promise.resolve(known) : runCount(filters, signal),
        request.signal
      );
    } catch {
      return;
    }
    if (read.hit) {
      this.count = read.hit;
      this.countTime = read.savedAt;
      if (all) this.memberCount = read.hit.matched;
    }
    read.refresh.then(
      (count) => {
        if (!request.signal.aborted) {
          this.count = count;
          this.countTime = Date.now();
          if (all) this.memberCount = count.matched;
        }
      },
      () => {
        if (!request.signal.aborted) this.countFailed = true;
      }
    );
  }

  private expand(
    key: string,
    pages = 1,
    force = false,
    refresh = false
  ): Promise<void> | undefined {
    const previous = refresh ? this.members : undefined;
    if (!previous) {
      this.memberWindow.clear();
      this.expandedRuns.clear();
    }
    if (this.open && this.members && !force)
      this.memberPages.set(this.open, this.members.pages);
    this.memberRequest?.abort();
    if (!previous) {
      this.memberCount = undefined;
      this.memberCountTime = undefined;
    }
    this.memberCountFailed = false;
    this.members?.dispose();
    if (!force && this.open === key) {
      this.open = null;
      this.members = undefined;
      return;
    }
    const by = this.state.by;
    if (by === 'all') return;
    const filters = runFilters(this.state);
    this.open = key;
    const sort = this.state.sort;
    this.readMemberCount();
    this.members = new CursorChain<RunRow>(
      this.cache,
      'runs.group.runs',
      this.keyFilters({ by, key, sort }),
      (cursor, limit, signal) =>
        groupRuns(by, key, filters, cursor, limit, signal, sort),
      () => this.requestUpdate()
    );
    if (previous?.ready) this.members.retain(previous);
    return this.members.load(
      Math.max(1, !force ? (this.memberPages.get(key) ?? pages) : pages)
    );
  }

  private readMemberCount(): void {
    if (!this.open) return;
    const key = this.open;
    const by = this.state.by;
    if (by === 'all') return;
    const filters = runFilters(this.state);
    this.memberRequest?.abort();
    this.memberCountFailed = false;
    const request = (this.memberRequest = new AbortController());
    const read = readCount(
      this.cache,
      'runs.group.count',
      this.keyFilters({ key, by }),
      (signal) => groupRunCount(by, key, filters, signal),
      request.signal
    );
    if (read.hit) {
      this.memberCount = read.hit.matched;
      this.memberCountTime = read.savedAt;
    }
    void read.refresh.then(
      (count) => {
        if (!request.signal.aborted) {
          this.memberCount = count.matched;
          this.memberCountTime = Date.now();
        }
      },
      () => {
        if (!request.signal.aborted) this.memberCountFailed = true;
      }
    );
  }

  /** Change the view, keeping the snapshot so counts stay comparable. */
  private change(patch: Partial<RunsState>): void {
    clearTimeout(this.searchTimer);
    const leavingAll = this.state.by === 'all' && (patch.by ?? 'all') !== 'all';
    const draft =
      this.renderRoot.querySelector<HTMLInputElement>('.search input')?.value;
    this.state = {
      ...this.state,
      search: draft ?? this.state.search,
      ...patch,
    };
    if (leavingAll) this.state = { ...this.state, asOf: undefined };
    this.dropGroupFilters();
    this.menu.toggle(null, undefined, false);
    this.writeUrl();
    this.start();
  }

  private writeUrl(): void {
    const url = new URL(location.href);
    const params = url.searchParams;
    if (legacyFailures(params)) params.delete('outcome');
    for (const name of [
      'group',
      'exact_status',
      'cause',
      'sort',
      'started_after',
      'started_before',
      'from',
      'to',
      'page',
      'size',
      'at',
      'status',
      'q',
      'flow',
      'flow_id',
      'runner_id',
      'tracker_id',
      'skipped',
      'range',
    ])
      params.delete(name);
    if (this.state.by !== 'flow') params.set('group', this.state.by);
    if (this.state.outcomes.length)
      params.set('status', this.state.outcomes.join(','));
    if (this.state.search.trim()) params.set('q', this.state.search.trim());
    if (this.state.flow) params.set('flow_id', this.state.flow);
    if (this.state.runner) params.set('runner_id', this.state.runner);
    if (this.state.tracker) params.set('tracker_id', this.state.tracker);
    if (!this.state.skipped) params.set('skipped', 'hidden');
    if (this.state.cause) params.set('cause', this.state.cause);
    if (this.state.after) params.set('started_after', this.state.after);
    if (this.state.before) params.set('started_before', this.state.before);
    if (this.state.exact !== 'all')
      params.set('exact_status', this.state.exact);
    if (this.state.sort !== '-started') params.set('sort', this.state.sort);
    if (this.state.range !== '30d' || filtered(this.state))
      params.set('range', this.state.range);
    this.url = url.pathname + url.search;
    remembered.set(this.cache, url.search);
    history.replaceState(
      history.state,
      '',
      url.pathname + url.search + url.hash
    );
  }

  private get reviewing(): boolean {
    return (
      this.state.exact === 'all' &&
      this.state.outcomes.length === 1 &&
      this.state.outcomes[0] === 'failed'
    );
  }

  private reviewFailures(): void {
    if (this.reviewing) this.change({ outcomes: [], cause: '', exact: 'all' });
    else this.change({ by: 'cause', outcomes: ['failed'], exact: 'all' });
  }

  /** Drop the snapshot and read again from now. */
  private refreshAll(): void {
    this.cache.invalidate(...RESOURCES);
    this.fresh = this.missed = false;
    const open = this.open;
    const pages = this.members?.pages ?? 1;
    this.state = {
      ...this.state,
      asOf: undefined,
      anchor: new Date().toISOString(),
    };
    this.start(open, pages, this.groups?.pages, true);
  }

  private onSearch(value: string): void {
    clearTimeout(this.searchTimer);
    this.searchTimer = window.setTimeout(
      () => this.change({ search: value }),
      300
    );
  }

  private async openFilters(): Promise<void> {
    this.filtersOpen = !this.filtersOpen;
    if (this.filtersOpen && (!this.flowChoices.length || this.choicesFailed))
      await this.loadChoices();
  }

  private async loadChoices(more = false): Promise<void> {
    if (this.loadingChoices) return;
    this.loadingChoices = true;
    this.choicesFailed = false;
    const skip = more ? this.flowChoices.length : 0;
    const [flows, runners, trackers] = await Promise.allSettled([
      getFlowSummaries({ includeStats: false, skip, limit: 50 }),
      more ? Promise.resolve(this.runnerChoices) : getRunners(),
      more
        ? Promise.resolve(this.trackerChoices)
        : hasPermission(this.session.permissions, 'view_trackers')
          ? getTrackers()
          : Promise.resolve([]),
    ]);
    if (this.lifetime.signal.aborted) return;
    this.loadingChoices = false;
    this.choicesFailed = [flows, runners, trackers].some(
      (result) => result.status === 'rejected'
    );
    if (flows.status === 'fulfilled') {
      this.flowChoices = [
        ...(more ? this.flowChoices : []),
        ...flows.value.map(({ id, name }) => ({ id, name })),
      ];
      this.moreFlows = flows.value.length === 50;
    }
    if (runners.status === 'fulfilled')
      this.runnerChoices = runners.value.map(({ id, name }) => ({ id, name }));
    if (trackers.status === 'fulfilled' && Array.isArray(trackers.value))
      this.trackerChoices = trackers.value.map(({ id, name }) => ({
        id,
        name: name || id,
      }));
  }

  private async afterWrite(): Promise<void> {
    if (this.cache.disposed || !this.isConnected) return;
    this.cache.invalidate(...RESOURCES);
    this.readCount();
    this.readMemberCount();
    await Promise.all([
      this.groups?.load(this.groups.pages),
      this.members?.load(this.members.pages),
    ]);
  }

  private refuse(run: RunRow, error: unknown, fallback: string): void {
    if (!this.isConnected || this.cache.disposed) return;
    this.refusal = {
      id: run.id,
      message: error instanceof Error ? error.message : fallback,
    };
    void this.updateComplete.then(() =>
      this.anchor('menu:run:' + run.id)?.focus({ preventScroll: true })
    );
  }

  private async stop(run: RunRow): Promise<void> {
    if (!this.canExecute || this.pending.has(run.id)) return;
    if (
      !(await confirmStopExecution(
        { flow_name: run.flow_name },
        this.lifetime.signal
      ))
    )
      return;
    if (
      !this.canExecute ||
      !this.isConnected ||
      this.cache.disposed ||
      this.pending.has(run.id)
    )
      return;
    this.refusal = undefined;
    this.pending.set(run.id, 'Stopping…');
    this.requestUpdate();
    try {
      await sendCommandToExecution(run.id, 'stop');
      await this.afterWrite();
    } catch (error) {
      this.refuse(run, error, 'Could not stop this run.');
    }
    this.pending.delete(run.id);
    this.requestUpdate();
  }

  private async again(run: RunRow): Promise<void> {
    const { signal } = this.lifetime;
    const { id } = run;
    const { members, state, open, cache } = this;
    const allowed = this.retryAllowed;
    if (this.confirming || this.pending.has(id)) return;
    this.confirming = run;
    let started = false;
    try {
      await retryDisplayedRun(
        run,
        {
          id: run.flow_id,
          name: run.flow_name,
          agent_type: run.agent_type,
          ai_model_name: run.model_alias,
        },
        {
          signal,
          current: () =>
            this.isConnected &&
            !cache.disposed &&
            this.cache === cache &&
            allowed() &&
            this.allowed &&
            this.canExecute &&
            !!state.asOf &&
            this.state === state &&
            this.open === open &&
            this.members === members &&
            !!members?.rows.includes(run) &&
            run.can_retry &&
            (started || !this.pending.has(id)),
          starting: () => {
            started = true;
            this.refusal = undefined;
            this.pending.set(id, 'Starting…');
            this.requestUpdate();
          },
          submitted: () => cache.invalidate(...RESOURCES),
          open: (child) => Router.go('/console/runs/' + child),
          fail: (message) => {
            // Return the menu to the row before refuse restores its focus.
            if (started) this.pending.delete(id);
            this.refuse(run, null, message);
          },
        }
      );
    } finally {
      if (this.confirming === run) this.confirming = undefined;
      if (started && !signal.aborted && this.pending.delete(id)) {
        this.requestUpdate();
      }
    }
  }

  private stopGroup(group: RunGroup, trigger: HTMLElement): void {
    const dialog = this.renderRoot.querySelector<WorkSelectionDialog>(
      'work-selection-dialog'
    );
    if (!dialog) return;
    const by = this.state.by;
    if (by === 'all') return;
    const filters = runFilters(this.state);
    const { as_of, ...rest } = filters;
    const reviewed = this.state;
    const options: WorkDialogOptions = {
      isCurrent: () =>
        this.isConnected &&
        !this.cache.disposed &&
        this.canExecute &&
        this.state === reviewed &&
        this.open === group.key,
      kind: 'run',
      action: 'stop',
      title: 'Stop running work',
      verb: 'Stop',
      noun: { one: 'run', many: 'runs' },
      sentence: 'Running work will stop. Published results stay.',
      scopes: [
        {
          id: 'group',
          label: 'Group · ' + group.label,
          count: this.memberCount ?? group.runs,
          request: () => ({
            kind: 'run',
            action: 'stop',
            scope: {
              type: 'query',
              filters: cleanFilters({ ...rest, active_only: true }),
              group: { by, key: group.key },
              as_of,
            },
            exclude_ids: [],
          }),
        },
      ],
      receipts: {
        eligible: 'Eligible',
        applied: 'Stopped',
        already: 'Already finished',
        rejected: 'Rejected',
        failed: 'Failed',
        blocked: 'Not allowed',
      },
      retry: (ids) => ({
        kind: 'run',
        action: 'stop',
        scope: { type: 'ids', ids },
        exclude_ids: [],
      }),
      done: () => void this.afterWrite(),
    };
    dialog.open(options, trigger);
  }

  private runMenu(run: RunRow): MenuItem[] {
    const items: MenuItem[] = [];
    if (run.has_session)
      items.push({
        label: 'Open session',
        href: caseHref(run) + '?tab=transcript',
      });
    if (!this.state.asOf || !this.canExecute || this.pending.has(run.id))
      return items;
    if (run.can_stop)
      items.push({ label: 'Stop', run: () => void this.stop(run) });
    if (!run.can_retry || !this.retryAllowed() || !canRetryExecution(run))
      return items;
    const manual = isManualRepair(run);
    if (!manual && run.outcome === 'failed')
      items.push({
        label: 'Fix and run again',
        href: caseHref(run) + '?step=repair',
      });
    items.push({
      label: manual ? 'Retry run' : 'Run again',
      run: () => void this.again(run),
    });
    return items;
  }

  private runStatus(run: RunRow): unknown {
    const pending = this.pending.get(run.id);
    const label = run.waiting_for_owner
      ? 'Waiting for runner owner'
      : run.status === 'WAITING_FOR_HUMAN'
        ? 'Waiting for approval'
        : executionStatusLabel(run.status);
    return html`<span title=${parkedRowTitle(run) || label}
        >${statusBadge(pending ?? label, pending ? 'neutral' : run.waiting_for_owner || run.status === 'WAITING_FOR_HUMAN' ? 'warning' : outcomeVariant(run.outcome))}</span
      >
      ${run.outcome === 'failed' && run.cause_label ? html`<span class="meta">${run.cause_label}</span>` : nothing}`;
  }

  private runActions(run: RunRow): unknown {
    return html`<div class="row-actions">
        <a
          class="btn text case"
          data-anchor=${'case:' + run.id}
          href=${caseHref(run)}
          @pointerdown=${pressConsoleLink}
          @click=${(event: MouseEvent) => this.rememberLink(event, run)}
          @pointerenter=${() => this.warm(run.id)}
          @focus=${() => this.warm(run.id)}
          >Open case</a
        >
        ${rowMenu('run:' + run.id, run.subject || run.flow_name, this.runMenu(run), this.menu.open === 'run:' + run.id, this.menu.toggle)}
      </div>
      ${
        this.refusal?.id === run.id
          ? html`<div role="alert" class="refusal">
              ${this.refusal.message}
              <button
                type="button"
                class="btn text"
                @click=${() => (this.refusal = undefined)}
              >
                Dismiss
              </button>
            </div>`
          : nothing
      }`;
  }

  private rememberLink(event: MouseEvent, run: RunRow, link = 'case'): void {
    if (
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey ||
      event.button !== 0
    )
      return;
    this.lastAnchor = link + ':' + run.id;
    this.departing = true;
    this.offset = scrollerOf(this).scrollTop;
  }

  private detailFields(run: RunRow): unknown {
    const parent = run.resume_of || run.park_resume_of;
    return html`
      <dl id=${'run-details-' + run.id}>
        <dt>Subject</dt>
        <dd>${run.subject || 'Not recorded'}</dd>
        <dt>Runner</dt>
        <dd>
          ${run.runner && run.runner.kind !== 'unknown' ? renderExecutionRunner(run.runner) : run.runner_name || 'Not recorded'}
        </dd>
        ${this.columns
          .filter((c) => !['status', 'subject', 'flow'].includes(c.id))
          .map(
            (c) =>
              html`<dt>${c.pickerLabel ?? c.header}</dt>
                <dd>${c.cell(run)}</dd>`
          )}
        ${
          run.start_time
            ? html`<dt>Started at</dt>
                <dd>${formatLocalDateTime(run.start_time)}</dd>`
            : nothing
        }
        ${
          run.queued_reason || run.routing_reason
            ? html`<dt>Waiting</dt>
                <dd>
                  ${(run.queued_reason || run.routing_reason)?.replace(/_/g, ' ')}
                </dd>`
            : nothing
        }
        ${
          parkedRowTitle(run)
            ? html`<dt>Approval</dt>
                <dd>${parkedRowTitle(run)}</dd>`
            : nothing
        }
        ${
          parent
            ? html`<dt>Continues</dt>
                <dd>
                  <a href=${'/console/runs/' + encodeURIComponent(parent)}
                    >Open earlier run</a
                  >
                </dd>`
            : nothing
        }
        ${
          this.canViewCost && run.resume_totals
            ? html`<dt>Combined</dt>
                <dd>
                  ${formatCount(run.resume_totals.total_tokens)} tokens ·
                  ${formatSpend(run.resume_totals.estimated_cost)}
                </dd>`
            : nothing
        }
      </dl>
    `;
  }

  private renderRun(run: RunRow, index: number): unknown {
    const total = this.memberCount ?? -1;
    const activate = (event: MouseEvent): void => {
      if (
        event.defaultPrevented ||
        event
          .composedPath()
          .some(
            (node) =>
              node instanceof HTMLElement &&
              node.matches('a,button,details,summary,.menu')
          )
      )
        return;
      if (
        event.metaKey ||
        event.ctrlKey ||
        event.shiftKey ||
        event.altKey ||
        event.button !== 0
      )
        return;
      this.rememberLink(event, run);
      Router.go(caseHref(run));
    };
    const label = 'Details for ' + (run.subject || run.flow_name);
    if (this.compact)
      return html`<div
        class="member"
        role="listitem"
        aria-posinset=${index + 1}
        aria-setsize=${total}
        data-window=${run.id}
        data-anchor=${'run:' + run.id}
        @click=${activate}
      >
        <div class="run-summary">
          <div class="grow">${runSubject(run)}</div>
          <span class="state">${this.runStatus(run)}</span>
        </div>
        <div class="run-meta">
          <a
            data-anchor=${'flow:' + run.id}
            @click=${(event: MouseEvent) => this.rememberLink(event, run, 'flow')}
            href=${caseHref(run)}
            >${run.flow_name}</a
          >
          · ${runTime(run)}
        </div>
        <div class="run-foot">
          <details class="run-details" @toggle=${this.measure}>
            <summary aria-label=${label}>Details</summary>
            ${this.detailFields(run)}
          </details>
          ${this.runActions(run)}
        </div>
      </div>`;
    const expanded = this.expandedRuns.has(run.id);
    // Measure both rows together so the window includes the open details.
    return html`<tbody data-window=${run.id}>
      <tr
        class="member"
        aria-rowindex=${index + 2}
        data-anchor=${'run:' + run.id}
        @click=${activate}
      >
        ${renderListCells(this.table, run)}
        <td>
          <div class="run-tools">
            ${this.runActions(run)}
            <button
              type="button"
              class="btn text detail-toggle"
              aria-label=${label}
              aria-expanded=${expanded}
              aria-controls=${expanded ? 'run-details-' + run.id : nothing}
              data-anchor=${'details:' + run.id}
              @click=${() => {
                if (expanded) this.expandedRuns.delete(run.id);
                else this.expandedRuns.add(run.id);
                this.requestUpdate();
              }}
            >
              Details
            </button>
          </div>
        </td>
      </tr>
      ${disclose(
        expanded,
        () =>
          html`<tr class="run-details" role="presentation">
            <td
              role="presentation"
              colspan=${this.table.visibleColumns.length + 1}
            >
              ${this.detailFields(run)}
            </td>
          </tr>`
      )}
    </tbody>`;
  }

  private memberRows(
    label: string,
    members: CursorChain<RunRow>,
    list: RunRow[] = members.rows
  ): unknown {
    if (!members.ready && members.loading)
      return html`<div class="member placeholder" aria-hidden="true">
        <span class="stroke wide"></span>
      </div>`;
    const pinned = this.lastAnchor?.split(':').pop() ?? null;
    const rows = this.memberWindow.render(
      list,
      (r) => r.id,
      this.compact ? 104 : this.state.by === 'all' ? 45 : 66,
      [pinned],
      (r, index) => this.renderRun(r, index),
      this.compact ? 0 : this.table.visibleColumns.length + 1
    );
    return this.compact
      ? html`<div class="run-rows" role="list" aria-label=${label}>
          ${rows}
        </div>`
      : html`<div class="table-wrap">
          <table
            class="run-rows"
            style=${'min-width:' + (this.table.visibleColumns.reduce((width, column) => width + (this.table.widthOfColumn(column.id) ?? column.minWidth ?? 0), 0) + (this.state.by === 'all' ? 224 : 128)) + 'px'}
            aria-label=${label}
            aria-rowcount=${this.memberCount === undefined ? -1 : this.memberCount + 1}
          >
            <thead>
              <tr>
                ${renderListHeaders(this.table)}
                <th class="actions-heading">Actions</th>
              </tr>
            </thead>
            ${rows}
          </table>
        </div>`;
  }

  /** The rows in the order the page shows them. */
  private get listedRuns(): RunRow[] {
    const rows = this.members?.rows ?? [];
    return this.state.by === 'all'
      ? sortLoadedRuns(rows, this.state.sort, this.columns)
      : rows;
  }

  /** Every run in one list: the answer to "what ran, in order". */
  private renderAll(members: CursorChain<RunRow>): unknown {
    if (!members.ready && members.failed) return nothing;
    if (!members.ready) return placeholderGroups();
    if (!members.rows.length) return this.renderNoRuns();
    const rows = this.listedRuns;
    const loaded = rows.length.toLocaleString();
    return html`<div class="card all-runs" data-testid="all-runs">
      <div class="group-tools">
        <span class="grow" role="status">
          ${
            this.state.sort === '-started'
              ? `Newest first · ${loaded}`
              : `Sorted within the ${loaded} loaded runs`
          }
          ${
            this.count && this.state.sort === '-started'
              ? `of ${plural(this.count.matched, 'run')}`
              : nothing
          }
        </span>
        ${this.compact ? nothing : html`<span class="columns-tool">${renderHeaderColumnPicker(this.table, false)}</span>`}
      </div>
      ${this.compact ? this.sortPicker() : nothing}
      ${this.memberRows('All runs', members, rows)}
      ${
        members.hasMore
          ? html`<div class="more-row">
              <button
                type="button"
                class="btn"
                data-more="members"
                ?disabled=${members.loading}
                @click=${() => void members.more()}
              >
                Show more
              </button>
            </div>`
          : nothing
      }
    </div>`;
  }

  private sortPicker(): unknown {
    return html`<label class="sort"
      >Sort runs
      <select
        @change=${(e: Event) => {
          const sort = (e.target as HTMLSelectElement).value;
          this.table.setSorting([
            { id: sort.replace(/^-/, ''), desc: sort.startsWith('-') },
          ]);
        }}
      >
        ${this.columns.map((c) =>
          [true, false].map((desc) => {
            const sort = (desc ? '-' : '') + c.id;
            return html`<option
              value=${sort}
              ?selected=${this.state.sort === sort}
            >
              ${c.pickerLabel ?? c.header} ·
              ${desc ? 'descending' : 'ascending'}
            </option>`;
          })
        )}
      </select>
    </label>`;
  }

  private groupStat(group: RunGroup): unknown {
    const partial = group.priced_runs != null && group.priced_runs < group.runs;
    const spend =
      !group.priced_runs || group.estimated_cost_usd === null
        ? 'No price'
        : formatSpend(group.estimated_cost_usd) +
          (partial
            ? ` · ${formatCount(group.priced_runs)} of ${formatCount(group.runs)} priced`
            : '');
    return html`<span class="right">
      ${plural(group.runs, 'run')}${
        group.failed
          ? html`<sl-badge class="chip" pill variant="neutral"
              >${formatCount(group.failed)} failed</sl-badge
            >`
          : nothing
      }
      ${
        this.canViewCost && group.priced_runs != null
          ? html`<span
              class="meta"
              title=${partial ? 'No price for some requests' : ''}
              >${spend}</span
            >`
          : nothing
      }
    </span>`;
  }

  private renderGroup(group: RunGroup): unknown {
    const open = this.open === group.key;
    const latest = group.latest;
    const detail = [
      plural(group.affected_flows, 'flow'),
      latest && this.state.by !== 'flow' ? latest.flow_name : '',
      latest?.subject ?? '',
      latest?.start_time ? formatRelativeTime(latest.start_time) : '',
    ].filter(Boolean);
    const members = open ? this.members : undefined;
    const stoppable =
      this.canExecute &&
      ['all', 'PENDING', 'RUNNING'].includes(this.state.exact) &&
      (!this.state.outcomes.length ||
        this.state.outcomes.some((o) => o === 'waiting' || o === 'running')) &&
      (this.state.by !== 'outcome' ||
        ['waiting', 'running'].includes(group.key));
    return html`<div class="block" data-group=${group.key}>
      <div class="group" data-anchor=${'group:' + group.key}>
        <button
          type="button"
          class="toggle"
          aria-expanded=${open}
          ?disabled=${!this.state.asOf}
          @click=${() => this.expand(group.key)}
          @pointerenter=${() => latest && this.warm(latest.id)}
          @focus=${() => latest && this.warm(latest.id)}
        >
          ${chevron(open)}
          <span class="grow">
            <span class="name">${group.label}</span>
            <span
              class="meta"
              title=${latest?.start_time ? formatLocalDateTime(latest.start_time) : ''}
              >${detail.join(' · ')}</span
            >
          </span>
          ${this.groupStat(group)}
        </button>
      </div>
      ${disclose(
        members,
        (members) =>
          html`<div class="members">
            <div class="group-tools">
              <span class="grow" role="status">
                ${this.state.sort === '-started' ? 'Latest first · ' : nothing}
                ${members.ready ? members.rows.length.toLocaleString() : nothing}
                ${members.ready && this.memberCount !== undefined ? html`of ${this.memberCount.toLocaleString()} ${this.memberCount === 1 ? 'run' : 'runs'}` : nothing}
                ${this.memberCountFailed ? html`Count unavailable. ${this.age(this.memberCountTime)} <button class="btn" @click=${() => this.readMemberCount()}>Retry</button>` : nothing}
              </span>
              ${
                stoppable
                  ? html`<button
                      type="button"
                      class="btn stop-group"
                      ?disabled=${!this.state.asOf}
                      data-anchor=${'stop:' + group.key}
                      @click=${(event: Event) => this.stopGroup(group, event.currentTarget as HTMLElement)}
                    >
                      Stop running
                    </button>`
                  : nothing
              }
              ${this.compact ? nothing : html`<span class="columns-tool">${renderHeaderColumnPicker(this.table, false)}</span>`}
            </div>
            ${
              members.failed
                ? html`<div class="notice member-notice" role="alert">
                    Could not load the runs of this group.
                    ${this.age(members.savedAt)}
                    <button
                      type="button"
                      class="btn"
                      @click=${() => void members.retry()}
                    >
                      Retry
                    </button>
                  </div>`
                : nothing
            }
            ${this.compact ? this.sortPicker() : nothing}
            ${this.memberRows('Runs in ' + group.label, members)}
            ${
              members.hasMore
                ? html`<div class="more-row">
                    <button
                      type="button"
                      class="btn"
                      data-more="members"
                      ?disabled=${members.loading}
                      @click=${() => void members.more()}
                    >
                      Show more
                    </button>
                  </div>`
                : nothing
            }
          </div>`
      )}
    </div>`;
  }

  private renderFilters(): unknown {
    const state = this.state;
    const panel = html`<div class="filters" id="run-filters">
      <label
        >Flow
        <select
          aria-label="Flow"
          @change=${(e: Event) => this.change({ flow: (e.target as HTMLSelectElement).value })}
        >
          <option value="" ?selected=${!state.flow}>Any flow</option>
          ${state.flow && !this.flowChoices.some((f) => f.id === state.flow) ? html`<option selected value=${state.flow}>Linked flow</option>` : nothing}
          ${this.flowChoices.map((f) => html`<option value=${f.id} ?selected=${state.flow === f.id}>${f.name}</option>`)}
        </select>
      </label>
      ${this.moreFlows ? html`<div class="filter-actions"><button class="btn" ?disabled=${this.loadingChoices} @click=${() => void this.loadChoices(true)}>More flows</button></div>` : nothing}
      <label
        >Status
        <select
          aria-label="Status"
          @change=${(e: Event) => this.change({ exact: (e.target as HTMLSelectElement).value as FlowExecutionStatus, outcomes: [] })}
        >
          ${FLOW_EXECUTION_STATUSES.map((value) => html`<option value=${value} ?selected=${value === state.exact}>${value === 'all' ? 'Any status' : FLOW_EXECUTION_STATUS_LABELS[value]}</option>`)}
        </select>
      </label>
      <label
        >Outcome
        <select
          @change=${(event: Event) => {
            const value = (event.target as HTMLSelectElement).value;
            this.change({
              outcomes: value ? [value as RunOutcome] : [],
              exact: 'all',
            });
          }}
        >
          <option value="" ?selected=${!state.outcomes.length}>
            Any outcome
          </option>
          ${RUN_OUTCOMES.map(
            (outcome) =>
              html`<option
                value=${outcome}
                ?selected=${state.outcomes.length === 1 && state.outcomes[0] === outcome}
              >
                ${OUTCOME_LABEL[outcome]}
              </option>`
          )}
        </select>
      </label>
      ${
        state.by === 'all'
          ? nothing
          : html`<label
                >Runner
                <select
                  @change=${(event: Event) => this.change({ runner: (event.target as HTMLSelectElement).value })}
                >
                  <option value="" ?selected=${!state.runner}>
                    Any runner
                  </option>
                  ${state.runner && !this.runnerChoices.some((r) => r.id === state.runner) ? html`<option value=${state.runner} selected>Linked runner</option>` : nothing}
                  ${this.runnerChoices.map(
                    (runner) =>
                      html`<option
                        value=${runner.id}
                        ?selected=${state.runner === runner.id}
                      >
                        ${runner.name}
                      </option>`
                  )}
                </select>
              </label>
              <label
                >Tracker
                <select
                  @change=${(event: Event) => this.change({ tracker: (event.target as HTMLSelectElement).value })}
                >
                  <option value="" ?selected=${!state.tracker}>
                    Any tracker
                  </option>
                  ${state.tracker && !this.trackerChoices.some((r) => r.id === state.tracker) ? html`<option value=${state.tracker} selected>Linked tracker</option>` : nothing}
                  ${this.trackerChoices.map(
                    (tracker) =>
                      html`<option
                        value=${tracker.id}
                        ?selected=${state.tracker === tracker.id}
                      >
                        ${tracker.name}
                      </option>`
                  )}
                </select>
              </label>`
      }
      <label
        >Range
        <select
          @change=${(event: Event) =>
            this.change({
              range: (event.target as HTMLSelectElement).value as RunRange,
              after: '',
              before: '',
            })}
        >
          ${state.after || state.before ? html`<option selected disabled>Custom dates</option>` : nothing}
          ${(Object.keys(RANGES) as RunRange[]).map(
            (range) =>
              html`<option
                value=${range}
                ?selected=${!state.after && !state.before && state.range === range}
              >
                ${range}
              </option>`
          )}
        </select>
      </label>
      <label class="inline"
        ><input
          type="checkbox"
          .checked=${runFilters(state).include_skipped}
          ?disabled=${state.exact === 'SKIPPED' || state.outcomes.includes('skipped')}
          @change=${(event: Event) => this.change({ skipped: (event.target as HTMLInputElement).checked })}
        />
        Include skipped runs</label
      >
      ${this.choicesFailed ? html`<p role="alert">Some filter choices could not load. <button class="btn" @click=${() => void this.loadChoices()}>Retry</button></p>` : nothing}
      <div class="filter-actions">
        <button
          type="button"
          class="btn"
          ?disabled=${!filtered(state) && state.range === '30d'}
          @click=${() => this.change({ ...cleared, range: '30d' })}
        >
          Clear filters
        </button>
      </div>
    </div>`;
    if (this.narrow)
      return html`<sl-drawer
        label="Filters"
        placement="bottom"
        ?open=${this.filtersOpen}
        @sl-after-hide=${() => {
          this.filtersOpen = false;
          this.renderRoot
            .querySelector<HTMLElement>('[aria-controls="run-filters"]')
            ?.focus();
        }}
        >${panel}<button
          slot="footer"
          type="button"
          class="btn primary"
          @click=${() => (this.filtersOpen = false)}
        >
          Show runs
        </button></sl-drawer
      >`;
    return disclose(this.filtersOpen, () => panel);
  }

  private renderNoRuns(): unknown {
    return filtered(this.state)
      ? html`<div class="card">
          <div class="empty">
            No matching runs.
            <button
              type="button"
              class="btn"
              @click=${() => this.change({ ...cleared })}
            >
              Show all runs
            </button>
          </div>
        </div>`
      : html`<div class="card">
          <div class="empty">
            ${
              this.state.range !== 'all'
                ? html`No runs ${RANGES[this.state.range].words}.
                    <button
                      class="btn"
                      @click=${() => this.change({ range: 'all' })}
                    >
                      Show all time
                    </button>`
                : html`Runs show what happened when a flow started.
                    <a class="btn" href="/console/flows">Open Flows</a>`
            }
          </div>
        </div>`;
  }

  private renderBody(): unknown {
    if (this.state.by === 'all')
      return this.members ? this.renderAll(this.members) : nothing;
    const groups = this.groups;
    if (!groups) return nothing;
    if (!groups.ready && !groups.failed) return placeholderGroups();
    if (groups.ready && !groups.rows.length) return this.renderNoRuns();
    return html`<div class="card" role="list" aria-label="Run groups">
        ${this.groupWindow.render(
          groups.rows,
          (g) => g.key,
          69,
          [
            this.open,
            this.lastAnchor?.startsWith('group:')
              ? this.lastAnchor.slice(6)
              : null,
          ],
          (group, index) =>
            html`<div
              role="listitem"
              aria-posinset=${index + 1}
              aria-setsize=${(this.state.by === 'all' ? undefined : this.count?.groups[this.state.by]) ?? -1}
              data-window=${group.key}
            >
              ${this.renderGroup(group)}
            </div>`
        )}
      </div>
      ${
        groups.hasMore
          ? html`<div class="more-row bare">
              <button
                type="button"
                class="btn"
                data-more="groups"
                ?disabled=${groups.loading}
                @click=${() => void groups.more()}
              >
                Show more groups
              </button>
            </div>`
          : nothing
      }`;
  }

  private age(savedAt?: number): string {
    return savedAt
      ? 'Last updated ' +
          formatRelativeTime(new Date(savedAt).toISOString()) +
          '.'
      : '';
  }

  private countText(): unknown {
    const count = this.count;
    if (!count) return html`<span class="stroke" data-skeleton-count></span>`;
    const range =
      this.state.after || this.state.before ? 'Custom' : this.state.range;
    if (this.state.by === 'all')
      return `${plural(count.matched, 'run')} · ${range}`;
    return `${formatCount(count.matched)} of ${plural(count.total, 'run')} · ${range}`;
  }

  protected render(): unknown {
    if (!this.allowed || this.cache.disposed)
      return html`<section class="page">
        <div class="page-top">
          <header class="page-head">
            <div><h1 tabindex="-1">Runs</h1></div>
          </header>
        </div>
        <div class="card">
          <div class="empty" role="alert">
            You cannot see runs in this scope. Ask an admin for access.
          </div>
        </div>
      </section>`;
    const state = this.state;
    const groups = this.groups;
    const list = state.by === 'all' ? this.members : groups;
    const sentence =
      state.by === 'all'
        ? 'Every run across your flows, in the order they started.'
        : this.count && !this.count.total
          ? 'See what ran and what needs fixing.'
          : this.count && !state.after && !state.before
            ? `${plural(this.count.total, 'run')} ${RANGES[state.range].words}. Open a group to inspect individual attempts.`
            : state.after || state.before || this.countFailed || groups?.failed
              ? 'See what ran and what needs fixing.'
              : null;
    const activeChips: Array<[string, () => void]> = [];
    if (state.exact !== 'all')
      activeChips.push([
        FLOW_EXECUTION_STATUS_LABELS[state.exact],
        () => this.change({ exact: 'all', outcomes: [] }),
      ]);
    if (state.cause)
      activeChips.push([
        failureCategoryLabel(state.cause),
        () => this.change({ cause: '' }),
      ]);
    if (state.after || state.before)
      activeChips.push([
        [state.after, state.before].filter(Boolean).join(' – '),
        () => this.change({ after: '', before: '' }),
      ]);
    if (state.flow)
      activeChips.push([
        this.flowChoices.find((f) => f.id === state.flow)?.name ?? 'One flow',
        () => this.change({ flow: '' }),
      ]);
    if (state.outcomes.length && state.exact === 'all')
      activeChips.push([
        state.outcomes.map((o) => OUTCOME_LABEL[o]).join(', '),
        () => this.change({ outcomes: [] }),
      ]);
    if (state.runner)
      activeChips.push([
        this.runnerChoices.find((r) => r.id === state.runner)?.name ??
          'One runner',
        () => this.change({ runner: '' }),
      ]);
    if (state.tracker)
      activeChips.push([
        this.trackerChoices.find((t) => t.id === state.tracker)?.name ??
          'One tracker',
        () => this.change({ tracker: '' }),
      ]);
    if (!runFilters(state).include_skipped)
      activeChips.push([
        'Skipped hidden',
        () => this.change({ skipped: true }),
      ]);
    return html`<section
      class="page"
      @focusin=${this.rememberFocus}
      aria-busy=${!!list?.loading && !list.ready}
    >
      <div class="page-top">
        <header class="page-head">
          <div>
            <h1 tabindex="-1">Runs</h1>
            <p class="page-state">
              ${sentence ?? html`<span class="stroke wide"></span>`}
            </p>
          </div>
          <div class="page-actions">
            <button
              type="button"
              class="btn primary"
              @click=${() => this.reviewFailures()}
            >
              ${this.reviewing ? 'Show all runs' : 'Review failures'}
            </button>
          </div>
        </header>
        <div class="page-tabs" role="tablist" aria-label="Run views">
          ${TABS.map(
            ([by, label]) =>
              html`<button
                type="button"
                role="tab"
                aria-selected=${state.by === by}
                tabindex=${state.by === by ? 0 : -1}
                @click=${() => state.by !== by && this.change({ by })}
                @keydown=${(event: KeyboardEvent) => {
                  if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft')
                    return;
                  const at = TABS.findIndex(([value]) => value === state.by);
                  const next =
                    TABS[
                      (at +
                        (event.key === 'ArrowRight' ? 1 : TABS.length - 1)) %
                        TABS.length
                    ][0];
                  this.change({ by: next });
                  void this.updateComplete.then(() =>
                    this.renderRoot
                      .querySelector<HTMLElement>(
                        '[role=tab][aria-selected=true]'
                      )
                      ?.focus()
                  );
                }}
              >
                ${label}
              </button>`
          )}
        </div>
      </div>
      <div class="tools page-bar">
        <label class="search">
          ${searchIcon()}
          <span class="visually-hidden">Find a flow or subject</span>
          <input
            type="search"
            maxlength=${FLOW_EXECUTION_QUERY_MAX}
            placeholder="Find a flow or subject"
            .value=${state.search}
            @input=${(event: Event) => this.onSearch((event.target as HTMLInputElement).value)}
          />
        </label>
        <button
          type="button"
          class="btn"
          aria-expanded=${this.filtersOpen}
          aria-controls="run-filters"
          @click=${() => void this.openFilters()}
        >
          ${filterIcon()} Filters
        </button>
        ${pinControl('runs', { group: state.by, flow_id: state.flow, runner_id: state.runner, tracker_id: state.tracker, status: state.outcomes, exact_status: state.exact === 'all' ? '' : state.exact, cause: state.cause, after: state.after, before: state.before, range: state.range, sort: state.sort, skipped: state.skipped ? '' : 'hidden' })}
        <button
          class="btn icon refresh"
          aria-label="Refresh runs"
          title=${this.live ? 'Refresh runs · Live updates on' : this.wasLive ? 'Refresh runs · Live updates lost' : 'Refresh runs · Live updates off'}
          @click=${() => this.refreshAll()}
        >
          <sl-icon name="arrow-clockwise"></sl-icon>
        </button>
        <span
          class=${this.live || !this.wasLive ? 'visually-hidden' : 'meta'}
          role="status"
        >
          ${this.live ? 'Live updates on' : this.wasLive ? 'Live updates lost' : 'Live updates off'}
        </span>
        <span
          class="count"
          role="status"
          title=${this.count ? this.count.matched.toLocaleString() + ' of ' + this.count.total.toLocaleString() + ' runs' : nothing}
          >${!list?.rows.length && list?.ready && !filtered(state) ? nothing : this.countFailed && !this.count ? 'Count unavailable' : this.countText()}</span
        >
      </div>
      ${this.countFailed ? html`<div class="notice" role="alert">Run count could not refresh. ${this.age(this.countTime)} <button class="btn" @click=${() => this.readCount()}>Retry</button></div>` : nothing}
      ${this.renderFilters()}
      ${
        activeChips.length
          ? html`<div class="chips active-filters">
              ${activeChips.map(
                ([label, remove]) =>
                  html`<button
                    type="button"
                    class="btn chip-button"
                    aria-label=${'Remove filter ' + label}
                    @click=${remove}
                  >
                    ${label} <span aria-hidden="true">×</span>
                  </button>`
              )}
            </div>`
          : nothing
      }
      ${
        this.dropped.length
          ? html`<div class="notice" role="status" data-testid="dropped">
              All runs cannot be filtered by ${this.dropped.join(' or ')}, so
              that filter was taken off. Flow, Outcome and Cause can use it.
            </div>`
          : nothing
      }
      ${
        list?.failed
          ? html`<div class="notice" role="alert">
              ${state.by === 'all' ? 'Runs' : 'Run groups'} could not refresh.
              ${this.age(list.savedAt)}
              <button
                type="button"
                class="btn"
                @click=${() => void list.retry()}
              >
                Retry
              </button>
            </div>`
          : nothing
      }
      ${
        this.fresh || this.missed
          ? html`<div class="notice" role="status">
              ${this.fresh ? 'New runs arrived.' : 'Live updates were away. Runs may have changed.'}
              <button
                type="button"
                class="btn"
                @click=${() => this.refreshAll()}
              >
                ${this.fresh ? 'Show new runs' : 'Refresh'}
              </button>
            </div>`
          : nothing
      }
      <div data-tab-panel>${this.renderBody()}</div>
      <work-selection-dialog></work-selection-dialog>
    </section>`;
  }

  static styles = [
    ...groupedStyles,
    listTableStyles,
    unsafeCSS(executionModelCss),
    unsafeCSS(executionSubjectCss),
    css`
      /* Reserve the count and summary space while their separate read settles. */
      .count {
        min-inline-size: 24ch;
        text-align: end;
      }
      @media (max-width: 767px) {
        .page-state {
          min-height: 40px;
        }
      }
      :host {
        --column-picker-target: var(--hit);
        font-weight: 400;
      }
      .group {
        padding: 0;
      }
      .group .name {
        overflow-wrap: anywhere;
      }
      .toggle .right {
        max-width: 48%;
        white-space: normal;
      }
      .toggle .right .meta {
        white-space: normal;
      }
      .search {
        flex: 1 1 12rem;
        max-width: 29rem;
      }
      .search input {
        min-height: var(--hit);
      }
      .filters label,
      .filters select {
        min-width: 0;
        max-width: 100%;
      }
      .filters label.inline {
        cursor: pointer;
      }
      .sort {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        padding: 0 var(--sl-spacing-medium) var(--sl-spacing-small);
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .sort select {
        min-width: 0;
        flex: 1;
        max-width: 16rem;
        font: inherit;
        min-height: var(--hit);
        color: var(--console-body-color);
        background: var(--console-button-face);
        border: 1px solid var(--console-button-border);
        border-radius: var(--sl-border-radius-medium);
      }
      .group-tools {
        padding-inline: var(--sl-spacing-medium);
        flex-wrap: wrap;
      }
      /* The group's action reads apart from the view tool at the edge. */
      .group-tools .columns-tool {
        display: inline-flex;
        padding-inline-start: var(--sl-spacing-small);
        margin-inline-start: var(--sl-spacing-x-small);
        border-inline-start: 1px solid var(--console-hairline);
      }
      .table-wrap {
        overflow-x: auto;
        container-type: inline-size;
      }
      .member .row-actions {
        white-space: nowrap;
      }
      .run-summary .state .chip::part(base) {
        word-break: normal;
        overflow-wrap: normal;
      }
      .chip-button {
        max-width: 100%;
        overflow-wrap: anywhere;
        white-space: normal;
      }
      @media (pointer: coarse) {
        th.actions-heading {
          width: 9rem;
        }
      }
      table {
        table-layout: fixed;
        border-collapse: collapse;
        width: 100%;
        font-size: var(--console-text-meta);
      }
      td {
        vertical-align: middle;
        overflow-wrap: anywhere;
        border-top: 1px solid var(--console-hairline);
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
      }
      td.numeric {
        text-align: end;
        font-variant-numeric: tabular-nums;
        overflow-wrap: normal;
        white-space: nowrap;
      }
      td .chip {
        margin: 0;
      }
      th {
        text-align: left;
        color: var(--console-meta-color);
      }
      .actions-heading {
        width: 8rem;
      }
      .all-runs .group-tools {
        padding-block: var(--sl-spacing-x-small);
      }
      /* One line a run in the wide list. Names cut here keep the whole text in
         their title, and the runner is in the row's details. */
      .all-runs tr.member td {
        padding-block: 0;
      }
      .all-runs tr.member td > a,
      .all-runs tr.member .subject {
        display: block;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      .all-runs tr.member .runner {
        display: none;
      }
      .all-runs tr.member .execution-subject,
      .all-runs tr.member .execution-subject-link {
        max-width: 100%;
        min-width: 0;
        flex-wrap: nowrap;
      }
      .all-runs tr.member .execution-subject-text {
        min-width: 0;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      .all-runs .actions-heading {
        width: 14rem;
      }
      .all-runs .run-tools {
        display: flex;
        align-items: center;
        justify-content: flex-end;
      }
      .run-tools:has(.refusal) {
        flex-wrap: wrap;
      }
      .sort-button {
        min-height: var(--hit);
        min-width: var(--hit);
        padding-inline: var(--sl-spacing-x-small);
      }
      tr.member {
        display: table-row;
      }
      tr[aria-hidden] td {
        border: none;
        padding: 0;
      }
      .refusal {
        overflow-wrap: anywhere;
        white-space: normal;
      }
      .run-details .execution-runner {
        flex-wrap: wrap;
      }
      .member a {
        color: var(--console-link-color);
        overflow-wrap: anywhere;
        text-decoration: none;
      }
      .member a:hover {
        text-decoration: underline;
      }
      .member:hover {
        background: var(--console-hover-tint);
      }
      .member {
        cursor: pointer;
      }
      .member .row-actions {
        display: flex;
        align-items: center;
        justify-content: flex-end;
        gap: var(--sl-spacing-2x-small);
      }
      .member .menu-list {
        bottom: 100%;
        top: auto;
      }
      .member:not(tr):first-child .menu-list,
      tbody:first-of-type .member .menu-list {
        bottom: auto;
        top: 100%;
      }
      /* One line in an open group: the harness and the alias share the cell
         and the full name stays in the title. */
      .member .execution-model {
        max-width: 100%;
        flex-wrap: nowrap;
        white-space: nowrap;
        overflow: hidden;
      }
      .member .execution-model > span {
        min-width: 0;
        overflow: hidden;
        text-overflow: ellipsis;
      }
      .member .execution-model-harness {
        flex: none;
      }
      .run-details {
        cursor: auto;
        font-size: var(--console-text-meta);
        min-width: 0;
      }
      .run-details summary {
        display: flex;
        align-items: center;
        min-height: var(--hit);
        cursor: pointer;
        color: var(--console-link-color);
        width: fit-content;
      }
      .detail-toggle::before,
      .run-details summary::before {
        content: '›';
        margin-right: var(--sl-spacing-x-small);
      }
      .detail-toggle[aria-expanded='true']::before,
      .run-details[open] summary::before {
        transform: rotate(90deg);
      }
      .run-details dl {
        display: grid;
        grid-template-columns: minmax(0, auto) minmax(0, 1fr);
        gap: var(--sl-spacing-small);
        margin: 0 0 var(--sl-spacing-small);
        overflow-wrap: anywhere;
      }
      .run-details dt {
        color: var(--console-meta-color);
      }
      .run-details dd {
        margin: 0;
      }
      tr.run-details dl {
        grid-template-columns: repeat(3, auto minmax(0, 1fr));
        margin: var(--sl-spacing-small) 0;
        column-gap: var(--sl-spacing-medium);
        /* Extra columns can make the table wider than the visible pane. */
        position: sticky;
        inset-inline-start: var(--sl-spacing-small);
        max-width: calc(100cqi - 2 * var(--sl-spacing-small));
      }
      tr.run-details dd,
      tr.run-details .execution-model > span,
      tr.run-details .execution-runner > * {
        min-width: 0;
        white-space: normal;
      }
      tr.run-details .execution-model {
        flex-wrap: wrap;
      }
      .member:not(tr) {
        display: block;
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
      }
      .run-summary,
      .run-foot {
        display: flex;
        align-items: baseline;
        gap: var(--sl-spacing-small);
        justify-content: space-between;
      }
      .run-summary .state {
        text-align: right;
        max-width: 48%;
        min-width: 6.5rem;
      }
      .run-meta {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        overflow-wrap: anywhere;
      }
      .run-foot:has(details[open], .refusal) {
        flex-wrap: wrap;
      }
      .run-foot .refusal,
      .run-foot details[open] {
        width: 100%;
      }
      .run-foot .row-actions {
        margin-inline-start: auto;
      }
      .run-meta a {
        max-width: 100%;
      }
      .run-details summary {
        min-width: var(--hit);
      }
      .member .grow {
        flex-basis: 0;
      }
      .member sl-badge::part(base) {
        white-space: normal;
        overflow-wrap: normal;
        text-align: start;
      }
      .member sl-badge {
        max-width: 100%;
        margin-inline-start: 0;
      }
      .member .meta,
      .member .precheck-skip-line {
        display: block;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        overflow-wrap: anywhere;
      }
      .member .precheck-skip-summary {
        display: block;
      }
      .member .execution-subject-text {
        white-space: normal;
        overflow-wrap: anywhere;
      }
      sl-drawer {
        --size: min(100%, 100dvh);
      }
      sl-drawer::part(close-button__base) {
        min-width: var(--hit);
        min-height: var(--hit);
      }
      sl-drawer::part(footer) {
        padding-bottom: max(
          var(--sl-spacing-medium),
          env(safe-area-inset-bottom)
        );
      }
      sl-drawer .filters {
        grid-template-columns: minmax(0, 1fr);
      }
      @media (max-width: 767px), (pointer: coarse) {
        .member a,
        tr.run-details a {
          min-height: 44px;
          min-width: 44px;
          display: inline-flex;
          align-items: center;
          max-width: 100%;
        }
        .col-resize {
          display: none;
        }
      }
      @media (max-width: 767px) {
        .page-head {
          align-items: flex-start;
        }
        .search {
          flex-basis: 100%;
          max-width: none;
        }
        .count {
          min-inline-size: 0;
          white-space: normal;
          flex: 1;
        }
        .toggle .name {
          font-weight: 500;
        }
        .group .toggle {
          padding-inline: var(--sl-spacing-small);
        }
        .group-tools,
        .member:not(tr),
        .sort {
          padding-inline: var(--sl-spacing-small);
        }
        .group-tools .grow {
          min-width: 8rem;
        }
        .run-summary .state {
          align-self: center;
        }
      }
      .subject {
        display: block;
        min-width: 0;
      }
      .subject .execution-subject {
        max-width: 100%;
      }
      .active-filters {
        margin-bottom: var(--sl-spacing-small);
      }
      .chip-button {
        border-radius: 999px;
      }
      .more-row.bare {
        border-top: none;
        padding-left: 0;
      }
      .case {
        padding-inline: var(--sl-spacing-x-small);
      }
      .case.pending,
      .case:active {
        background: var(--console-hover-tint);
      }
      sl-drawer::part(panel) {
        background: var(--console-surface-raised, var(--console-surface));
      }
      sl-drawer .filters {
        background: none;
        padding: 0;
      }
    `,
  ];
}

declare global {
  interface HTMLElementTagNameMap {
    'console-runs-page': ConsoleRunsPage;
  }
}
