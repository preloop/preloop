/**
 * Runs, grouped by flow, outcome or cause, for people on the new console.
 *
 * All reads of one view share a filter snapshot (`as_of`): the first groups
 * read returns it and every later read (counts, other tabs, filters, open
 * groups) echoes it, so totals and pages agree while new runs arrive. New
 * runs are announced, never inserted between the rows someone is reading.
 */
import { html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import { statusBadge, type StatusTone } from '../../utils/status-badge';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/drawer/drawer.js';
import { getRunners, getTrackers, retryFlowExecution } from '../../api';
import { sendCommandToExecution } from '../../api';
import {
  confirmRetryExecution,
  confirmStopExecution,
} from '../../actions/flow-execution-actions';
import { consoleRouteLoaders } from '../../components/console-route-loaders';
import {
  type WorkSelectionDialog,
  type WorkDialogOptions,
} from '../../components/work-selection';
import '../../components/work-selection';
import { enterConsolePage, pressConsoleLink } from '../../console-transition';
import { hasPermission } from '../../permissions';
import { Router } from '../../router';
import {
  groupRuns,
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
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import { formatLocalDateTime, formatRelativeTime } from '../../utils/date';
import {
  executionSubjectCss,
  renderSubjectLink,
} from '../../utils/execution-subject';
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
  PlaceMemory,
  readCount,
  rowMenu,
  searchIcon,
  type MenuItem,
} from './grouped-list';

export type RunRange = '24h' | '7d' | '30d' | '90d' | '1y' | 'all';
const RANGES: Record<RunRange, { ms: number; words: string }> = {
  '24h': { ms: 864e5, words: 'in the last 24 hours' },
  '7d': { ms: 7 * 864e5, words: 'in the last 7 days' },
  '30d': { ms: 30 * 864e5, words: 'in the last 30 days' },
  all: { ms: 0, words: 'across all dates' },
  '1y': { ms: 365 * 864e5, words: 'in the last year' },
  '90d': { ms: 90 * 864e5, words: 'in the last 90 days' },
};

export interface RunsState {
  by: RunGroupBy;
  search: string;
  flow: string;
  runner: string;
  tracker: string;
  outcomes: RunOutcome[];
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

const TABS: ReadonlyArray<[RunGroupBy, string]> = [
  ['flow', 'Flow'],
  ['outcome', 'Outcome'],
  ['cause', 'Cause'],
];

const memory = new PlaceMemory<RunsState>();
const RESOURCES = ['runs.groups', 'runs.count', 'runs.group.runs'];

export function defaultRunsState(search = ''): RunsState {
  const params = new URLSearchParams(search);
  const group = params.get('group');
  const status = (params.get('status') ?? '').toLowerCase();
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
    by: group === 'outcome' || group === 'cause' ? group : 'flow',
    search: params.get('q') ?? '',
    runner: params.get('runner_id') ?? '',
    tracker: params.get('tracker_id') ?? '',
    outcomes,
    skipped: params.get('skipped') !== 'hidden',
    flow,
    range:
      range && Object.keys(RANGES).includes(range)
        ? range
        : flow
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
    include_skipped: state.skipped,
    started_after:
      state.range === 'all'
        ? undefined
        : new Date(
            Date.parse(state.anchor) - RANGES[state.range].ms
          ).toISOString(),
    as_of: state.asOf,
  };
}

function filtered(state: RunsState): boolean {
  return Boolean(
    state.flow ||
    state.search.trim() ||
    state.runner ||
    state.tracker ||
    state.outcomes.length ||
    !state.skipped
  );
}

@customElement('console-runs-page')
export class ConsoleRunsPage extends LitElement {
  @property({ attribute: false }) session!: FlowListSession;
  @state() private state: RunsState = defaultRunsState();
  @state() private count?: RunCount;
  @state() private countFailed = false;
  @state() private open: string | null = null;
  @state() private filtersOpen = false;
  @state() private narrow = false;
  @state() private fresh = false;
  @state() private notice = '';
  @state() private runnerChoices: Array<{ id: string; name: string }> = [];
  @state() private trackerChoices: Array<{ id: string; name: string }> = [];
  private readonly pending = new Map<string, string>();
  private readonly menu = new MenuState(this);
  private groups?: CursorChain<RunGroup>;
  private members?: CursorChain<RunRow>;
  private lifetime = new AbortController();
  private cleanup: Array<() => void> = [];
  private searchTimer?: number;
  private media?: MediaQueryList;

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
    this.menu.connect();
    this.media = window.matchMedia('(max-width: 767px)');
    this.narrow = this.media.matches;
    const narrow = (event: MediaQueryListEvent) =>
      (this.narrow = event.matches);
    this.media.addEventListener('change', narrow);
    this.cleanup.push(() => this.media?.removeEventListener('change', narrow));
    if (!this.allowed || this.cache.disposed) return;
    const place = this.session.back ? memory.get(this.cache) : undefined;
    this.state = place ? { ...place.state } : defaultRunsState(location.search);
    this.start(place?.open ?? null, place?.pages ?? 1);
    this.cleanup.push(
      unifiedWebSocketManager.subscribe('flow_executions', () => {
        if (!this.fresh) this.fresh = true;
      }),
      this.cache.onDispose(() => this.requestUpdate())
    );
    void this.updateComplete.then(async () => {
      const page = this.renderRoot.querySelector<HTMLElement>('.page');
      if (page && !this.session.transitioned)
        this.cleanup.push(enterConsolePage(page));
      if (place?.focus) {
        await this.until(() => !!this.anchor(place.focus!));
        const target = this.anchor(place.focus);
        if (target) {
          target.focus({ preventScroll: true });
          target.scrollIntoView?.({ block: 'center' });
          return;
        }
      }
      this.renderRoot.querySelector<HTMLElement>('h1')?.focus({
        preventScroll: true,
      });
    });
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    if (this.allowed && !this.cache.disposed)
      memory.set(this.cache, {
        state: this.state,
        open: this.open,
        pages: this.members?.pages ?? 1,
        focus: focusedAnchor(this.shadowRoot),
        scroll: 0,
      });
    this.menu.disconnect();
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

  private async until(test: () => boolean, tries = 40): Promise<void> {
    for (let i = 0; i < tries && !test(); i++) {
      await new Promise((resolve) => setTimeout(resolve, 25));
      await this.updateComplete;
    }
  }

  private keyFilters(extra: object = {}) {
    return cleanFilters({ ...runFilters(this.state), ...extra });
  }

  /** (Re)read the groups and count for the current state. */
  private start(open: string | null = null, pages = 1): void {
    this.groups?.dispose();
    this.members?.dispose();
    this.members = undefined;
    this.open = null;
    const by = this.state.by;
    const filters = runFilters(this.state);
    this.groups = new CursorChain<RunGroup>(
      this.cache,
      'runs.groups',
      this.keyFilters({ by }),
      (cursor, limit, signal) => runGroups(by, filters, cursor, limit, signal),
      () => this.requestUpdate(),
      (page) => {
        const asOf = (page as { as_of?: string }).as_of;
        if (asOf && asOf !== this.state.asOf) {
          this.state = { ...this.state, asOf };
          this.readCount();
        }
      }
    );
    void this.groups.load();
    if (this.state.asOf) this.readCount();
    if (open) this.expand(open, pages);
  }

  private readCount(): void {
    const filters = runFilters(this.state);
    this.countFailed = false;
    let read: ReturnType<typeof readCount<RunCount>>;
    try {
      read = readCount(
        this.cache,
        'runs.count',
        this.keyFilters(),
        (signal) => runCount(filters, signal),
        this.lifetime.signal
      );
    } catch {
      return;
    }
    if (read.hit) this.count = read.hit;
    const asOf = filters.as_of;
    read.refresh.then(
      (count) => {
        if (this.state.asOf === asOf) this.count = count;
      },
      () => {
        if (this.state.asOf === asOf) this.countFailed = true;
      }
    );
  }

  private expand(key: string, pages = 1): void {
    this.members?.dispose();
    if (this.open === key) {
      this.open = null;
      this.members = undefined;
      return;
    }
    const by = this.state.by;
    const filters = runFilters(this.state);
    this.open = key;
    this.members = new CursorChain<RunRow>(
      this.cache,
      'runs.group.runs',
      this.keyFilters({ by, key }),
      (cursor, limit, signal) =>
        groupRuns(by, key, filters, cursor, limit, signal),
      () => this.requestUpdate()
    );
    void this.members.load(pages);
  }

  /** Change the view, keeping the snapshot so counts stay comparable. */
  private change(patch: Partial<RunsState>): void {
    this.state = { ...this.state, ...patch };
    this.writeUrl();
    this.start();
  }

  private writeUrl(): void {
    const url = new URL(location.href);
    const params = url.searchParams;
    for (const name of [
      'group',
      'status',
      'q',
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
    if (this.state.range !== '30d') params.set('range', this.state.range);
    history.replaceState(
      history.state,
      '',
      url.pathname + url.search + url.hash
    );
  }

  private get reviewing(): boolean {
    return (
      this.state.outcomes.length === 1 && this.state.outcomes[0] === 'failed'
    );
  }

  private reviewFailures(): void {
    if (this.reviewing) this.change({ outcomes: [] });
    else this.change({ by: 'cause', outcomes: ['failed'] });
  }

  /** Drop the snapshot and read again from now. */
  private refreshAll(): void {
    this.cache.invalidate(...RESOURCES);
    this.fresh = false;
    const open = this.open;
    const pages = this.members?.pages ?? 1;
    this.state = {
      ...this.state,
      asOf: undefined,
      anchor: new Date().toISOString(),
    };
    this.start(open, pages);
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
    if (!this.filtersOpen || this.runnerChoices.length) return;
    const [runners, trackers] = await Promise.all([
      getRunners().catch(() => []),
      getTrackers().catch(() => []),
    ]);
    this.runnerChoices = (runners as Array<{ id: string; name: string }>).map(
      ({ id, name }) => ({ id, name })
    );
    this.trackerChoices = (Array.isArray(trackers) ? trackers : []).map(
      (tracker: { id: string; name?: string }) => ({
        id: tracker.id,
        name: tracker.name ?? tracker.id,
      })
    );
  }

  private async stop(run: RunRow): Promise<void> {
    if (!this.canExecute || this.pending.has(run.id)) return;
    if (!(await confirmStopExecution({ flow_name: run.flow_name }))) return;
    this.pending.set(run.id, 'Stopping…');
    this.requestUpdate();
    try {
      await sendCommandToExecution(run.id, 'stop');
      this.cache.invalidate(...RESOURCES);
      void this.members?.load(this.members.pages);
    } catch (error) {
      this.pending.delete(run.id);
      this.notice =
        error instanceof Error ? error.message : 'Could not stop this run.';
    }
    this.requestUpdate();
  }

  private async again(run: RunRow): Promise<void> {
    if (!this.canExecute) return;
    const confirmed = await confirmRetryExecution({
      status: run.status,
      flow_name: run.flow_name,
      failure_category: run.failure_category,
    });
    if (!confirmed) return;
    try {
      const result = await retryFlowExecution(run.id);
      if (result?.id)
        Router.go('/console/runs/' + encodeURIComponent(result.id));
      else this.notice = 'The new run did not report an id. Check this list.';
    } catch (error) {
      this.notice =
        error instanceof Error ? error.message : 'Could not run this again.';
    }
  }

  private stopGroup(group: RunGroup, trigger: HTMLElement): void {
    const dialog = this.renderRoot.querySelector<WorkSelectionDialog>(
      'work-selection-dialog'
    );
    if (!dialog) return;
    const by = this.state.by;
    const filters = runFilters(this.state);
    const { as_of, ...rest } = filters;
    const options: WorkDialogOptions = {
      kind: 'run',
      action: 'stop',
      title: 'Stop running work',
      verb: 'Stop',
      noun: { one: 'run', many: 'runs' },
      sentence: 'Running work will stop. Published results stay.',
      scopes: [
        {
          id: 'group',
          label: 'Running work in ' + group.label,
          count: group.runs,
          request: () => ({
            kind: 'run',
            action: 'stop',
            scope: {
              type: 'query',
              filters: cleanFilters(rest),
              group: { by, key: group.key },
              as_of,
            },
            exclude_ids: [],
          }),
        },
      ],
      receipts: {
        eligible: 'Running',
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
      done: () => {
        this.cache.invalidate(...RESOURCES);
        void this.groups?.load(this.groups.pages);
        void this.members?.load(this.members.pages);
      },
    };
    dialog.open(options, trigger);
  }

  private runMenu(run: RunRow): MenuItem[] {
    if (!this.canExecute) return [];
    const items: MenuItem[] = [];
    if (run.can_stop)
      items.push({ label: 'Stop', run: () => void this.stop(run) });
    if (run.can_retry && run.outcome === 'failed')
      items.push({
        label: 'Fix and run again',
        href: '/console/runs/' + encodeURIComponent(run.id),
      });
    else if (run.can_retry)
      items.push({ label: 'Run again', run: () => void this.again(run) });
    return items;
  }

  private renderRun(run: RunRow): unknown {
    const pending = this.pending.get(run.id);
    const caseHref = '/console/runs/' + encodeURIComponent(run.id);
    const second = [
      this.state.by !== 'flow' ? run.flow_name : '',
      run.outcome === 'failed' && run.cause_label ? run.cause_label : '',
    ].filter(Boolean);
    return html`<div
      class="member"
      role="listitem"
      data-anchor=${'run:' + run.id}
    >
      <span class="grow">
        <span class="subject"
          >${renderSubjectLink(run.subject, run.subject_url)}</span
        >
        ${second.length ? html`<span class="meta">${second.join(' · ')}</span>` : nothing}
      </span>
      <span class="facts">
        <sl-badge
          class="chip"
          pill
          variant=${pending ? 'neutral' : outcomeVariant(run.outcome)}
          >${pending ?? OUTCOME_LABEL[run.outcome]}</sl-badge
        >
        ${
          run.start_time
            ? html`<time
                datetime=${run.start_time}
                title=${formatLocalDateTime(run.start_time)}
                >${formatRelativeTime(run.start_time)}</time
              >`
            : html`<span>Not started</span>`
        }
        <span class="medium-up">${formatSpend(run.estimated_cost_usd)}</span>
        <span class="wide-only">${run.runner_name ?? 'No runner'}</span>
      </span>
      <a
        class="btn text case"
        data-anchor=${'case:' + run.id}
        href=${caseHref}
        @pointerdown=${pressConsoleLink}
        @pointerenter=${() => void consoleRouteLoaders['flow-execution-view']().catch(() => undefined)}
        @focus=${() => void consoleRouteLoaders['flow-execution-view']().catch(() => undefined)}
        >Open case</a
      >
      ${rowMenu('run:' + run.id, run.subject || run.flow_name, this.runMenu(run), this.menu.open === 'run:' + run.id, this.menu.toggle)}
    </div>`;
  }

  private groupStat(group: RunGroup): unknown {
    const partial = group.priced_runs < group.runs;
    const spend =
      group.estimated_cost_usd === null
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
      <span class="meta" title=${partial ? 'No price for some requests' : ''}
        >${spend}</span
      >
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
      (this.state.by !== 'outcome' ||
        ['waiting', 'running'].includes(group.key));
    return html`<div class="block" data-group=${group.key}>
      <div class="group" data-anchor=${'group:' + group.key}>
        <button
          type="button"
          class="toggle"
          aria-expanded=${open}
          @click=${() => this.expand(group.key)}
        >
          ${chevron(open)}
          <span class="grow">
            <span class="name">${group.label}</span>
            <span class="meta">${detail.join(' · ')}</span>
          </span>
          ${this.groupStat(group)}
        </button>
      </div>
      ${
        members
          ? html`<div class="members">
              <div class="group-tools">
                <span class="grow"
                  >Latest first ·
                  ${formatCount(Math.min(members.rows.length, group.runs))} of
                  ${plural(group.runs, 'run')}</span
                >
                ${
                  stoppable
                    ? html`<button
                        type="button"
                        class="btn"
                        data-anchor=${'stop:' + group.key}
                        @click=${(event: Event) => this.stopGroup(group, event.currentTarget as HTMLElement)}
                      >
                        Stop running
                      </button>`
                    : nothing
                }
              </div>
              ${
                members.failed
                  ? html`<div class="notice member-notice" role="alert">
                      Could not load the runs of this group.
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
              <div role="list" aria-label=${'Runs in ' + group.label}>
                ${
                  !members.ready && members.loading
                    ? html`<div class="member placeholder" aria-hidden="true">
                        <span class="stroke wide"></span>
                      </div>`
                    : members.rows.map((run) => this.renderRun(run))
                }
              </div>
              ${
                members.hasMore
                  ? html`<div class="more-row">
                      <button
                        type="button"
                        class="btn"
                        ?disabled=${members.loading}
                        @click=${() => void members.more()}
                      >
                        Show more
                      </button>
                    </div>`
                  : nothing
              }
            </div>`
          : nothing
      }
    </div>`;
  }

  private renderFilters(): unknown {
    const state = this.state;
    const panel = html`<div class="filters" id="run-filters">
      <label
        >Outcome
        <select
          @change=${(event: Event) => {
            const value = (event.target as HTMLSelectElement).value;
            this.change({ outcomes: value ? [value as RunOutcome] : [] });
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
      <label
        >Runner
        <select
          @change=${(event: Event) => this.change({ runner: (event.target as HTMLSelectElement).value })}
        >
          <option value="" ?selected=${!state.runner}>Any runner</option>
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
          <option value="" ?selected=${!state.tracker}>Any tracker</option>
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
      </label>
      <label
        >Range
        <select
          @change=${(event: Event) =>
            this.change({
              range: (event.target as HTMLSelectElement).value as RunRange,
            })}
        >
          ${(Object.keys(RANGES) as RunRange[]).map(
            (range) =>
              html`<option value=${range} ?selected=${state.range === range}>
                ${range}
              </option>`
          )}
        </select>
      </label>
      <label class="inline"
        ><input
          type="checkbox"
          .checked=${state.skipped}
          @change=${(event: Event) => this.change({ skipped: (event.target as HTMLInputElement).checked })}
        />
        Include skipped runs</label
      >
      <div class="filter-actions">
        <button
          type="button"
          class="btn"
          ?disabled=${!filtered(state) && state.range === '30d'}
          @click=${() => this.change({ flow: '', search: '', runner: '', tracker: '', outcomes: [], skipped: true, range: '30d' })}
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
        @sl-after-hide=${() => (this.filtersOpen = false)}
        >${panel}</sl-drawer
      >`;
    return this.filtersOpen ? panel : nothing;
  }

  private renderBody(): unknown {
    const groups = this.groups;
    if (!groups) return nothing;
    if (!groups.ready && !groups.failed) return placeholderGroups();
    if (groups.ready && !groups.rows.length)
      return filtered(this.state)
        ? html`<div class="card">
            <div class="empty">
              No matching runs.
              <button
                type="button"
                class="btn"
                @click=${() => this.change({ search: '', runner: '', tracker: '', outcomes: [], skipped: true })}
              >
                Show all runs
              </button>
            </div>
          </div>`
        : html`<div class="card">
            <div class="empty">
              Runs show what happened when a flow started.
              <a class="btn" href="/console/flows">Open Flows</a>
            </div>
          </div>`;
    return html`<div class="card" role="list" aria-label="Run groups">
        ${groups.rows.map((group) => html`<div role="listitem">${this.renderGroup(group)}</div>`)}
      </div>
      ${
        groups.hasMore
          ? html`<div class="more-row bare">
              <button
                type="button"
                class="btn"
                ?disabled=${groups.loading}
                @click=${() => void groups.more()}
              >
                Show more groups
              </button>
            </div>`
          : nothing
      }`;
  }

  private countText(): unknown {
    const count = this.count;
    if (!count) return html`<span class="stroke" data-skeleton-count></span>`;
    return `${formatCount(count.matched)} of ${plural(count.total, 'run')} · ${this.state.range}`;
  }

  protected render(): unknown {
    if (!this.allowed || this.cache.disposed)
      return html`<section class="page">
        <header class="page-head">
          <div><h1 tabindex="-1">Runs</h1></div>
        </header>
        <div class="card">
          <div class="empty" role="alert">
            You cannot see runs in this scope. Ask an admin for access.
          </div>
        </div>
      </section>`;
    const state = this.state;
    const groups = this.groups;
    const sentence = this.count
      ? `${plural(this.count.total, 'run')} ${RANGES[state.range].words}. Open a group to inspect individual attempts.`
      : null;
    const activeChips: Array<[string, () => void]> = [];
    if (state.flow)
      activeChips.push(['One flow', () => this.change({ flow: '' })]);
    if (state.outcomes.length)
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
    if (!state.skipped)
      activeChips.push([
        'Skipped hidden',
        () => this.change({ skipped: true }),
      ]);
    return html`<section class="page">
      <header class="page-head">
        <div>
          <h1 tabindex="-1">Runs</h1>
          <p class="sentence">
            ${sentence ?? html`<span class="stroke wide"></span>`}
          </p>
        </div>
        <div class="head-actions">
          <button
            type="button"
            class="btn primary"
            @click=${() => this.reviewFailures()}
          >
            ${this.reviewing ? 'Show all runs' : 'Review failures'}
          </button>
        </div>
      </header>
      <div class="tabs" role="tablist" aria-label="Group runs by">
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
                    (at + (event.key === 'ArrowRight' ? 1 : TABS.length - 1)) %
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
      <div class="tools">
        <label class="search">
          ${searchIcon()}
          <span class="visually-hidden">Find a flow or subject</span>
          <input
            type="search"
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
        <span class="count" role="status"
          >${this.countFailed ? 'Count unavailable' : this.countText()}</span
        >
      </div>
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
        groups?.failed
          ? html`<div class="notice" role="alert">
              Run groups could not refresh.
              <button
                type="button"
                class="btn"
                @click=${() => void groups.retry()}
              >
                Retry
              </button>
            </div>`
          : nothing
      }
      ${
        this.fresh
          ? html`<div class="notice" role="status">
              New runs arrived.
              <button
                type="button"
                class="btn"
                @click=${() => this.refreshAll()}
              >
                Show new runs
              </button>
            </div>`
          : nothing
      }
      ${
        this.notice
          ? html`<div class="notice" role="alert">
              ${this.notice}
              <button
                type="button"
                class="btn text"
                @click=${() => (this.notice = '')}
              >
                Dismiss
              </button>
            </div>`
          : nothing
      }
      ${this.renderBody()}
      <work-selection-dialog></work-selection-dialog>
    </section>`;
  }

  static styles = [
    ...groupedStyles,
    unsafeCSS(executionSubjectCss),
    unsafeCSS(`
      /* Reserve the count and summary space while their separate read settles. */
      .count { min-inline-size: 24ch; text-align: end; }
      @media (max-width: 767px) {
        .sentence { min-height: 2lh; }
      }
      @media (min-width: 768px) and (max-width: 1023px) {
        .search { flex-basis: min(29rem, 50%); }
      }
      .subject { display: block; min-width: 0; }
      .subject .execution-subject { max-width: 100%; }
      .active-filters { margin-bottom: var(--sl-spacing-small); }
      .chip-button { border-radius: 999px; }
      .more-row.bare { border-top: none; padding-left: 0; }
      .case { padding-inline: var(--sl-spacing-x-small); }
      .case.pending, .case:active { background: var(--console-hover-tint); }
      sl-drawer::part(panel) { background: var(--console-surface-raised, var(--console-surface)); }
      sl-drawer .filters { background: none; padding: 0; }
    `),
  ];
}

declare global {
  interface HTMLElementTagNameMap {
    'console-runs-page': ConsoleRunsPage;
  }
}
