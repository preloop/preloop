import { disclose } from '../../console-motion';
import { pinControl } from '../../components/pin-view';
/**
 * Runners, grouped by pool or owner, for people on the new console.
 *
 * The page extends the legacy Runners view so every runner control, owner
 * check and notice of today's page keeps working unchanged (scheduling,
 * untagged jobs, sessions, consent and standing allowances, slots, token
 * rotation, delete and force delete, inventory, discovery, devices). What is
 * new is the layout (closed groups with counts from the count call, members
 * paged 50 at a time on open), retirement, bulk changes through the shared
 * selection dialog, and an impact preview before every change that can leave
 * work without a runner: retire, pause, consent, slots and the default pool.
 */
import { css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/drawer/drawer.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import {
  getAccountOrganization,
  getUserProfile,
  listRunnerFlowGrants,
  type RunnerFlowGrant,
  type RunnerRecord,
} from '../../api';
import '../../components/runner-impact-dialog';
import type {
  ImpactRequest,
  RunnerImpactDialog,
} from '../../components/runner-impact-dialog';
import '../../components/view-header';
import '../../components/work-selection';
import {
  renderSelectionBar,
  WorkSelection,
  type WorkDialogOptions,
  type WorkSelectionDialog,
} from '../../components/work-selection';
import '../../components/runner-compliance';
import '../../components/capability-extension';
import '../../components/new-runner-session-dialog';
import { enterConsolePage } from '../../console-transition';
import { fleetHref } from '../../device-fleet-api';
import { hasPermission } from '../../permissions';
import {
  changeRunnerConcurrency,
  changeRunnerConsent,
  changeRunnerScheduling,
  defaultPoolImpact,
  groupRunners,
  retireRunner,
  runnerCount,
  runnerGroups,
  runnerImpact,
  type DefaultPoolImpact,
  type RunnerFilters,
  type RunnerGroup,
  type RunnerGroupBy,
  type RunnerImpact,
  type RunnerItem,
  type WorkAction,
} from '../../run-groups-api';
import { consoleHref } from '../../console-route-aliases';
import { Router } from '../../router';
import { formatLocalDateTime, formatRelativeTime } from '../../utils/date';
import type { FlowExecutionConsent } from '../../utils/owner-consent';
import {
  runnerPresence,
  presenceTooltip,
  AUTO_RUNNER_POOL,
} from '../../utils/runner-pool';
import type { FlowListSession } from './flows-route';
import {
  chevron,
  cleanFilters,
  CursorChain,
  filterIcon,
  focusedAnchor,
  formatCount,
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
import { RunnersView, runnerHostLabel, runnerOwnerLabel } from './runners-view';

export type RunnerStateFilter =
  '' | 'online' | 'offline' | 'paused' | 'retired';
export type RunnerAvailability = '' | 'available' | 'busy' | 'unknown';

export interface RunnersState {
  by: RunnerGroupBy;
  search: string;
  state: RunnerStateFilter;
  availability: RunnerAvailability;
  retired: boolean;
}

interface RunnerCountRead {
  matched: number;
  total: number;
  pools: number;
}

const TABS: ReadonlyArray<[RunnerGroupBy, string]> = [
  ['pool', 'Pool'],
  ['owner', 'Owner'],
];
const RESOURCES = ['runners.groups', 'runners.count', 'runners.group.runners'];
const memory = new PlaceMemory<RunnersState>();
const NOUN = { one: 'runner', many: 'runners' };

export function defaultRunnersState(search = ''): RunnersState {
  const params = new URLSearchParams(search);
  const state = params.get('state') as RunnerStateFilter | null;
  const availability = params.get('availability') as RunnerAvailability | null;
  return {
    by: params.get('group') === 'owner' ? 'owner' : 'pool',
    search: params.get('q') ?? '',
    state:
      state && ['online', 'offline', 'paused', 'retired'].includes(state)
        ? state
        : '',
    availability:
      availability && ['available', 'busy', 'unknown'].includes(availability)
        ? availability
        : '',
    retired: params.get('retired') === 'shown',
  };
}

export function runnerFilters(state: RunnersState): RunnerFilters {
  return {
    search: state.search.trim() || undefined,
    state: state.state || undefined,
    availability: state.availability || undefined,
    include_retired: state.retired || undefined,
  };
}

function filtered(state: RunnersState): boolean {
  return Boolean(
    state.search.trim() || state.state || state.availability || state.retired
  );
}

const STATE_LABEL: Record<string, string> = {
  online: 'Online',
  busy: 'Busy',
  idle: 'Idle',
  offline: 'Offline',
  paused: 'Paused',
  retired: 'Retired',
};

@customElement('console-runners-page')
export class ConsoleRunnersPage extends RunnersView {
  @property({ attribute: false }) session!: FlowListSession;
  /** `?runner=<id>` from the route, passed through by the legacy element. */
  @property({ attribute: false }) linkedRunner = '';
  @state() private view: RunnersState = defaultRunnersState();
  @state() private count?: RunnerCountRead;
  @state() private countFailed = false;
  @state() private open: string | null = null;
  @state() private detailOpen: string | null = null;
  @state() private filtersOpen = false;
  @state() private poolOpen = false;
  @state() private addOpen = false;
  @state() private narrow = false;
  @state() private fresh = false;
  @state() private notice = '';
  @state() private routed = new Map<string, RunnerImpact | 'failed'>();
  @state() private add = {
    name: '',
    pool: '',
    concurrency: '2',
    consent: 'ask_me' as FlowExecutionConsent,
  };
  private addTrigger: HTMLElement | null = null;
  private readonly selection = new WorkSelection();
  private readonly menu = new MenuState(this);
  private groups?: CursorChain<RunnerGroup>;
  private members?: CursorChain<RunnerItem>;
  private counting?: Promise<void>;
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
  get viewState(): Readonly<RunnersState> {
    return this.view;
  }

  // -- Lifecycle ----------------------------------------------------------

  /** The legacy element decides on the shell; this page is always grouped. */
  protected override async begin(): Promise<void> {
    this.lifetime = new AbortController();
    this.menu.connect();
    this.media = window.matchMedia('(max-width: 767px)');
    this.narrow = this.media.matches;
    const narrow = (event: MediaQueryListEvent) =>
      (this.narrow = event.matches);
    this.media.addEventListener('change', narrow);
    this.cleanup.push(() => this.media?.removeEventListener('change', narrow));
    if (!this.allowed || this.cache.disposed) {
      this.loading = false;
      return;
    }
    const place = this.session.back ? memory.get(this.cache) : undefined;
    this.view = place
      ? { ...place.state }
      : defaultRunnersState(location.search);
    this.linkedRunnerId = this.linkedRunner;
    this.start(place?.open ?? null, place?.pages ?? 1);
    void this.load();
    this.connectLive();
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
    });
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    if (this.allowed && !this.cache.disposed)
      memory.set(this.cache, {
        state: this.view,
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

  /** Account, profile and allowances; runners come from the grouped reads. */
  protected override async load(): Promise<void> {
    this.error = null;
    try {
      const reader = getUserProfile().catch(() => null);
      const [account, profile, grants] = await Promise.all([
        getAccountOrganization().catch(() => null),
        reader,
        reader.then((user) =>
          hasPermission(user?.permissions, 'execute_flows')
            ? listRunnerFlowGrants().catch(() => [] as RunnerFlowGrant[])
            : []
        ),
      ]);
      this.flowGrants = Array.isArray(grants) ? grants : [];
      this.currentUserId = profile?.id ?? null;
      this.permissions = profile?.permissions;
      this.defaultRunnerPool = account?.default_runner_pool ?? null;
      this.hostedMinutesLeft = account?.hosted_minutes_remaining ?? null;
    } finally {
      this.loading = false;
    }
  }

  /** Update open rows in place; announce runners that are not on screen. */
  protected override handleRunnerEvent(message: {
    type?: string;
    payload?: Partial<RunnerRecord>;
  }): void {
    const id = message.payload?.id;
    if (!id) return;
    const known = this.runners.some((row) => row.id === id);
    if (message.type === 'runner_deleted' || known) {
      super.handleRunnerEvent(message);
      if (message.type === 'runner_deleted') this.refreshCounts();
      return;
    }
    if (message.type === 'runner_updated') this.fresh = true;
  }

  /** This page shows groups, the open group and a count, not `runners`. */
  protected override async catchUp(): Promise<void> {
    if (!this.allowed || this.cache.disposed) return;
    const { groups, members } = this;
    const offered = this.fresh;
    this.fresh = false;
    await Promise.all([
      groups?.revalidate(),
      members?.revalidate(),
      this.counting?.then(() => this.readCount()),
    ]);
    if (offered && groups?.failed) this.fresh = true;
  }

  // -- Reads --------------------------------------------------------------

  private anchor(name: string): HTMLElement | null {
    const at = CSS.escape(name);
    return this.renderRoot.querySelector<HTMLElement>(
      `button[data-anchor="${at}"], [data-anchor="${at}"] button, [data-anchor="${at}"] a`
    );
  }

  private async until(test: () => boolean, tries = 40): Promise<void> {
    for (let i = 0; i < tries && !test(); i++) {
      await new Promise((resolve) => setTimeout(resolve, 25));
      await this.updateComplete;
    }
  }

  private keyFilters(extra: object = {}) {
    return cleanFilters({ ...runnerFilters(this.view), ...extra });
  }

  private start(open: string | null = null, pages = 1): void {
    this.groups?.dispose();
    this.members?.dispose();
    this.members = undefined;
    this.open = null;
    const by = this.view.by;
    const filters = runnerFilters(this.view);
    this.groups = new CursorChain<RunnerGroup>(
      this.cache,
      'runners.groups',
      this.keyFilters({ by }),
      (cursor, limit, signal) =>
        runnerGroups(by, filters, cursor, limit, signal),
      () => this.requestUpdate()
    );
    void this.groups.load();
    this.readCount();
    if (open) this.expand(open, pages);
  }

  private readCount(): void {
    if (this.cache.disposed) return;
    const filters = runnerFilters(this.view);
    const key = JSON.stringify(filters);
    this.countFailed = false;
    let read: ReturnType<typeof readCount<RunnerCountRead>>;
    try {
      read = readCount(
        this.cache,
        'runners.count',
        this.keyFilters(),
        (signal) => runnerCount(filters, signal),
        this.lifetime.signal
      );
    } catch {
      return;
    }
    if (read.hit) this.count = read.hit;
    this.counting = read.refresh.then(
      (count) => {
        if (JSON.stringify(runnerFilters(this.view)) === key)
          this.count = count;
      },
      () => {
        if (JSON.stringify(runnerFilters(this.view)) === key)
          this.countFailed = true;
      }
    );
  }

  private refreshCounts(): void {
    this.cache.invalidate(...RESOURCES);
    void this.groups?.load(this.groups.pages || 1);
    void this.members?.load(this.members.pages || 1);
    this.readCount();
  }

  private expand(key: string, pages = 1): void {
    this.members?.dispose();
    if (this.open === key) {
      this.open = null;
      this.members = undefined;
      return;
    }
    const by = this.view.by;
    const filters = runnerFilters(this.view);
    this.open = key;
    this.members = new CursorChain<RunnerItem>(
      this.cache,
      'runners.group.runners',
      this.keyFilters({ by, key }),
      (cursor, limit, signal) =>
        groupRunners(by, key, filters, cursor, limit, signal, true),
      () => {
        this.adoptRecords();
        this.requestUpdate();
      }
    );
    void this.members.load(pages);
  }

  /**
   * Keep the open group's full records in `runners`, where every legacy
   * control reads and writes them.
   */
  private adoptRecords(): void {
    const rows = this.members?.rows ?? [];
    if (!rows.length) return;
    const fresh = new Map<string, RunnerRecord>();
    for (const row of rows) if (row.record) fresh.set(row.id, row.record);
    const kept = this.runners.filter((row) => !fresh.has(row.id));
    const merged = [...kept, ...fresh.values()];
    if (
      merged.length !== this.runners.length ||
      merged.some((row, index) => row !== this.runners[index])
    )
      this.runners = merged;
  }

  private record(id: string): RunnerRecord | undefined {
    return this.runners.find((row) => row.id === id);
  }

  private change(patch: Partial<RunnersState>): void {
    const before = JSON.stringify(runnerFilters(this.view)) + this.view.by;
    this.view = { ...this.view, ...patch };
    const after = JSON.stringify(runnerFilters(this.view)) + this.view.by;
    if (before !== after && !this.selection.empty) {
      this.selection.clear();
      this.notice = 'Filters changed. Select again.';
    }
    this.writeUrl();
    this.start();
  }

  private writeUrl(): void {
    const url = new URL(location.href);
    const params = url.searchParams;
    for (const name of ['group', 'q', 'state', 'availability', 'retired'])
      params.delete(name);
    if (this.view.by !== 'pool') params.set('group', this.view.by);
    if (this.view.search.trim()) params.set('q', this.view.search.trim());
    if (this.view.state) params.set('state', this.view.state);
    if (this.view.availability)
      params.set('availability', this.view.availability);
    if (this.view.retired) params.set('retired', 'shown');
    history.replaceState(
      history.state,
      '',
      url.pathname + url.search + url.hash
    );
  }

  private onSearch(value: string): void {
    clearTimeout(this.searchTimer);
    this.searchTimer = window.setTimeout(
      () => this.change({ search: value }),
      300
    );
  }

  private refreshAll(): void {
    this.fresh = false;
    this.cache.invalidate(...RESOURCES);
    this.start(this.open, this.members?.pages ?? 1);
  }

  // -- Impact gates ---------------------------------------------------------

  private get impactDialog(): RunnerImpactDialog | null {
    return this.renderRoot.querySelector('runner-impact-dialog');
  }

  private openImpact<T extends RunnerImpact | DefaultPoolImpact>(
    request: ImpactRequest<T>,
    trigger?: HTMLElement | null
  ): void {
    this.impactDialog?.open(request, trigger);
  }

  private replaceRecord(updated: RunnerRecord): void {
    this.runners = this.runners.map((row) =>
      row.id === updated.id ? { ...row, ...updated } : row
    );
  }

  /** Pause opens the impact first; resume and untagged jobs apply at once. */
  protected override async setScheduling(
    row: RunnerRecord,
    settings: { paused?: boolean; accept_untagged?: boolean }
  ): Promise<void> {
    if (settings.paused !== true) return super.setScheduling(row, settings);
    this.openImpact<RunnerImpact>({
      title: 'Pause ' + row.name,
      verb: 'Pause runner',
      sentence:
        'Existing jobs finish. This runner takes no new jobs until you resume it.',
      read: (signal) => runnerImpact(row.id, 'pause', {}, signal),
      apply: async (impact) => {
        this.replaceRecord(
          await changeRunnerScheduling(
            row.id,
            { paused: true },
            impact.revision
          )
        );
      },
      receipt: (impact) =>
        impact.running
          ? `Paused. ${plural(impact.running, 'run')} in progress will finish.`
          : 'Paused. This runner takes no new jobs.',
      done: () => this.refreshCounts(),
    });
  }

  /** A consent change names what may run under it before it applies. */
  protected override async setConsent(
    row: RunnerRecord,
    value: FlowExecutionConsent
  ): Promise<void> {
    this.consentError = null;
    this.openImpact<RunnerImpact>({
      title: 'Change consent for ' + row.name,
      verb: 'Change consent',
      sentence:
        'This runner can accept work from the listed flows under this consent.',
      read: (signal) =>
        runnerImpact(row.id, 'consent', { consent: value }, signal),
      apply: async (impact) => {
        this.replaceRecord(
          await changeRunnerConsent(row.id, value, impact.revision)
        );
      },
      receipt: () => 'Consent changed.',
    });
    // Until confirmed the control shows the stored value again.
    this.requestUpdate();
  }

  /** Slots show the effective limit (the runner process may lower it). */
  protected override async saveConcurrency(
    row: RunnerRecord,
    raw: string
  ): Promise<void> {
    const requested = Number.parseInt(raw, 10);
    if (
      !Number.isFinite(requested) ||
      requested < 1 ||
      requested > RunnersView.maxConcurrency
    ) {
      this.concurrencyError = 'Use a valid pool and supported limit.';
      return;
    }
    this.concurrencyError = null;
    this.openImpact<RunnerImpact>({
      title: 'Change slots for ' + row.name,
      verb: `Use ${requested} slots`,
      sentence: 'Show the effective limit before it applies.',
      read: (signal) =>
        runnerImpact(row.id, 'concurrency', { concurrency: requested }, signal),
      apply: async (impact) => {
        this.replaceRecord(
          await changeRunnerConcurrency(row.id, requested, impact.revision)
        );
        this.editingConcurrencyFor = null;
      },
      receipt: (impact) =>
        `This runner may hold ${impact.capacity?.proposed_effective ?? requested} runs at once.`,
    });
  }

  private retire(row: RunnerRecord, trigger?: HTMLElement | null): void {
    this.openImpact<RunnerImpact>(
      {
        title: 'Retire ' + row.name,
        verb: 'Retire runner',
        danger: true,
        sentence:
          'Running work finishes first. This runner will no longer accept new jobs.',
        read: (signal) => runnerImpact(row.id, 'retire', {}, signal),
        apply: async (impact) => {
          const updated = await retireRunner(row.id, impact.revision);
          if (updated?.id) this.replaceRecord(updated);
          return updated;
        },
        receipt: (impact) =>
          impact.running
            ? 'Still draining. Check active jobs. History stays.'
            : 'Retired. History stays.',
        done: () => this.refreshCounts(),
      },
      trigger
    );
  }

  /** The default pool names the flows inheriting it before it changes. */
  protected override async handleDefaultPoolChange(
    event: CustomEvent<{ value: string | null }>
  ): Promise<void> {
    const raw = (event.detail?.value || '').trim();
    const next = !raw || raw === AUTO_RUNNER_POOL ? null : raw;
    this.openImpact<DefaultPoolImpact>({
      title: 'Default pool',
      verb: 'Change default pool',
      sentence: 'Flows without their own runner will use the new default.',
      read: (signal) => defaultPoolImpact(next, signal),
      apply: async () => {
        await super.handleDefaultPoolChange(event);
        if (this.defaultError) throw new Error(this.defaultError);
      },
      receipt: (impact) =>
        `${plural(impact.flows.length + impact.hidden_flows, 'flow')} now use ${impact.proposed_label}.`,
    });
    this.requestUpdate();
  }

  // -- Selection ------------------------------------------------------------

  private selectionRequest(action: WorkAction) {
    const selection = this.selection;
    const filters = cleanFilters(runnerFilters(this.view));
    if (selection.mode === 'ids')
      return {
        kind: 'runner' as const,
        action,
        scope: { type: 'ids' as const, ids: [...selection.ids.keys()] },
        exclude_ids: [],
      };
    return {
      kind: 'runner' as const,
      action,
      scope: {
        type: 'query' as const,
        filters,
        group:
          selection.mode === 'group' && selection.group
            ? { by: selection.group.by, key: selection.group.key }
            : null,
      },
      exclude_ids: [...selection.excluded.keys()],
    };
  }

  private bulk(action: WorkAction, trigger: HTMLElement): void {
    const dialog = this.renderRoot.querySelector<WorkSelectionDialog>(
      'work-selection-dialog'
    );
    if (!dialog) return;
    const words: Record<string, [string, string, string]> = {
      retire: [
        'Retire runners',
        'Retire',
        'Running work finishes first. These runners will no longer accept new jobs.',
      ],
      pause: ['Pause runners', 'Pause', 'Existing jobs finish.'],
      resume: ['Resume runners', 'Resume', 'Accept new jobs.'],
    };
    const [title, verb, sentence] = words[action];
    const selection = this.selection;
    const cache = this.cache;
    const by = this.view.by;
    const currentRows = selection.track();
    const filtersKey = JSON.stringify(runnerFilters(this.view));
    const options: WorkDialogOptions = {
      stale: selection.filtersKey !== filtersKey,
      isCurrent: () =>
        this.isConnected &&
        !cache.disposed &&
        this.session.cache === cache &&
        this.allowed &&
        this.canExecute &&
        currentRows() &&
        this.view.by === by &&
        JSON.stringify(runnerFilters(this.view)) === filtersKey,
      kind: 'runner',
      action,
      title,
      verb,
      noun: NOUN,
      sentence,
      scopes: [
        {
          id:
            selection.mode === 'all'
              ? 'all'
              : selection.mode === 'group'
                ? 'group'
                : 'ids',
          label: selection.describe(NOUN),
          count: selection.size,
          names:
            selection.mode === 'ids' ? [...selection.ids.values()] : undefined,
          request: () => this.selectionRequest(action),
        },
      ],
      excluded: [...selection.excluded.values()],
      receipts: {
        eligible: 'Eligible',
        applied:
          action === 'retire'
            ? 'Retired'
            : action === 'pause'
              ? 'Paused'
              : 'Resumed',
        already: 'Already in this state',
        blocked: 'Not allowed',
        rejected: 'Rejected',
        failed: 'Failed',
        changed: 'Changed since the review',
      },
      retry: (ids) => ({
        kind: 'runner',
        action,
        scope: { type: 'ids', ids },
        exclude_ids: [],
      }),
      done: () => {
        this.selection.clear();
        this.refreshCounts();
      },
    };
    dialog.open(options, trigger);
  }

  // -- Rendering ------------------------------------------------------------

  private isOwner(row: { registered_by_user_id?: string | null }): boolean {
    return (
      this.currentUserId != null &&
      row.registered_by_user_id === this.currentUserId
    );
  }

  private runnerMenu(row: RunnerRecord): MenuItem[] {
    const busy = this.isBusy(row.id);
    const retired = !!(row as { retired_at?: string | null }).retired_at;
    const items: MenuItem[] = [];
    if (!this.canExecute) return items;
    if (!retired) {
      items.push(
        {
          label: row.paused ? 'Resume' : 'Pause',
          disabled: busy,
          run: () => void this.setScheduling(row, { paused: !row.paused }),
        },
        {
          label: `Untagged jobs: ${row.accept_untagged ? 'on' : 'off'}`,
          disabled: busy,
          run: () =>
            void this.setScheduling(row, {
              accept_untagged: !row.accept_untagged,
            }),
        }
      );
      if (!row.ephemeral)
        items.push({
          label: 'New session',
          disabled: busy || row.paused || !this.isPresent(row.status),
          run: () => (this.sessionRunnerId = row.id),
        });
      items.push({
        label: 'Change slots',
        run: () => {
          this.detailOpen = row.id;
          this.editingConcurrencyFor = row.id;
        },
      });
    }
    items.push({
      label: 'Rotate token',
      disabled: busy,
      run: () => void this.handleRotate(row),
    });
    if (!retired && this.isOwner(row))
      items.push({
        label: 'Retire',
        separated: true,
        run: () => this.retire(row, this.anchor('menu:runner:' + row.id)),
      });
    items.push({
      label: 'Delete',
      danger: true,
      separated: !(!retired && this.isOwner(row)),
      disabled: busy,
      run: () => void this.handleDelete(row),
    });
    return items;
  }

  private stateOf(row: RunnerRecord): string {
    if ((row as { retired_at?: string | null }).retired_at) return 'retired';
    if (row.paused) return 'paused';
    return runnerPresence(row);
  }

  private readRouted(row: RunnerRecord): void {
    if (this.routed.has(row.id)) return;
    const next = new Map(this.routed);
    runnerImpact(row.id, 'retire', {}, this.lifetime.signal).then(
      (impact) => {
        this.routed = new Map(this.routed).set(row.id, impact);
      },
      () => {
        this.routed = new Map(this.routed).set(row.id, 'failed');
      }
    );
    this.routed = next;
  }

  private toggleDetail(row: RunnerRecord): void {
    this.detailOpen = this.detailOpen === row.id ? null : row.id;
    if (this.detailOpen) this.readRouted(row);
  }

  private renderRouted(row: RunnerRecord): unknown {
    const impact = this.routed.get(row.id);
    if (impact === undefined)
      return html`<span
        class="stroke"
        aria-label="Reading affected flows"
      ></span>`;
    if (impact === 'failed')
      return html`<span class="meta">Affected flows unavailable.</span>
        <button
          type="button"
          class="btn text"
          @click=${() => {
            const next = new Map(this.routed);
            next.delete(row.id);
            this.routed = next;
            this.readRouted(row);
          }}
        >
          Retry
        </button>`;
    if (!impact.flows.length && !impact.hidden_flows)
      return html`<span class="meta"
        >No enabled flow names this runner's pool.</span
      >`;
    return html`<ul class="routed">
      ${impact.flows.map(
        (flow) =>
          html`<li>
            <a href=${'/console/flows/' + encodeURIComponent(flow.id)}
              >${flow.name}</a
            >
            <span class="meta"
              >${
                flow.other_eligible_runners
                  ? plural(flow.other_eligible_runners, 'other runner')
                  : 'Only this runner'
              }</span
            >
          </li>`
      )}
      ${
        impact.hidden_flows
          ? html`<li class="meta">
              ${plural(impact.hidden_flows, 'more flow')} outside your access
            </li>`
          : nothing
      }
    </ul>`;
  }

  private renderNotice(row: RunnerRecord): unknown {
    const notice = this.actionNotice;
    if (!notice || notice.runnerId !== row.id) return nothing;
    return html`<div class="notice member-notice" role="status">
      <span class="action-notice-text">${notice.text}</span>
      ${
        notice.conflict
          ? html`<button
              type="button"
              class="btn force-delete"
              ?disabled=${this.isBusy(row.id)}
              @click=${() => void this.handleDelete(row, true)}
            >
              Force delete
            </button>`
          : nothing
      }
    </div>`;
  }

  private renderDetail(row: RunnerRecord): unknown {
    const running = this.runningIdsOf(row);
    return html`<div class="detail" id=${'runner-detail-' + row.id}>
      <dl>
        <dt>Capacity</dt>
        <dd>${this.renderSlots(row)}</dd>
        <dt>Last contact</dt>
        <dd>
          ${
            row.last_heartbeat
              ? html`<time
                  datetime=${row.last_heartbeat}
                  title=${formatLocalDateTime(row.last_heartbeat)}
                  >${formatRelativeTime(row.last_heartbeat)}</time
                >`
              : html`<span class="meta">Never · availability unknown</span>`
          }
          ${this.renderDiscoveryStatus(row)}
          ${
            row.capabilities?.discovery_failure
              ? html`<div class="meta">
                  Discovery failed: ${row.capabilities.discovery_failure.reason}
                </div>`
              : nothing
          }
        </dd>
        <dt>Consent</dt>
        <dd>${this.renderConsent(row)}</dd>
        <dt>Running</dt>
        <dd>
          ${
            running.length
              ? html`<div class="executions">
                  ${running.map(
                    (id) =>
                      html`<a
                        href=${consoleHref(`/console/flows/executions/${id}`)}
                        >${id.slice(0, 8)}…</a
                      >`
                  )}
                </div>`
              : html`<span class="meta">Idle</span>`
          }
        </dd>
        <dt>Labels</dt>
        <dd>
          ${
            (row.labels || []).length
              ? (row.labels || []).join(', ')
              : html`<span class="meta">None</span>`
          }
        </dd>
        <dt>Inventory</dt>
        <dd>${this.renderHarnesses(row)}</dd>
        <dt>Affected flows</dt>
        <dd>${this.renderRouted(row)}</dd>
        ${
          this.fleetEnabled
            ? html`<dt>Device</dt>
                <dd>
                  ${
                    row.ephemeral
                      ? 'Ephemeral'
                      : html`<a
                          href=${fleetHref(
                            row.workstation_fingerprint
                              ? `fp:${row.workstation_fingerprint}`
                              : `runner:${row.id}`
                          )}
                          >Device</a
                        >`
                  }
                </dd>`
            : nothing
        }
      </dl>
    </div>`;
  }

  private renderMember(item: RunnerItem, group: RunnerGroup): unknown {
    const row = this.record(item.id);
    if (!row)
      return html`<div class="member" role="listitem">
        <span class="grow"><span class="name">${item.name}</span></span>
      </div>`;
    const state = this.stateOf(row);
    const owner = this.isOwner(row);
    const retired = state === 'retired';
    const open = this.detailOpen === row.id;
    const running = Math.max(0, Number(row.running_count ?? 0) || 0);
    const selected = this.selection.has(row.id, group.key);
    const linked = row.id === this.linkedRunnerId;
    return html`<div
        class=${'member runner' + (linked ? ' linked' : '')}
        role="listitem"
        data-runner-id=${row.id}
        data-anchor=${'runner:' + row.id}
        aria-current=${linked ? 'true' : 'false'}
      >
        ${
          this.canExecute
            ? html`<label class="check">
                <input
                  type="checkbox"
                  .checked=${selected}
                  ?disabled=${!owner || retired || !this.selection.canToggle(group.key)}
                  aria-label=${'Select ' + row.name}
                  title=${owner ? '' : 'Only its owner can change it.'}
                  @change=${() => {
                    this.selection.toggle(
                      row.id,
                      row.name,
                      group.key,
                      JSON.stringify(runnerFilters(this.view))
                    );
                    this.requestUpdate();
                  }}
                />
              </label>`
            : nothing
        }
        <button
          type="button"
          class="toggle runner-toggle"
          aria-expanded=${open}
          aria-controls=${'runner-detail-' + row.id}
          data-anchor=${'detail:' + row.id}
          @click=${() => this.toggleDetail(row)}
          @pointerenter=${() => this.readRouted(row)}
        >
          <span class="grow">
            <span class="name">${row.name}</span>
            <span class="meta"
              >${runnerOwnerLabel(row)} · ${runnerHostLabel(row)}</span
            >
          </span>
        </button>
        <span class="facts">
          ${
            state === 'online'
              ? html`<sl-badge
                  class="chip presence"
                  pill
                  variant="success"
                  title=${presenceTooltip(row)}
                  >${STATE_LABEL[state]}</sl-badge
                >`
              : html`<sl-badge
                  class="chip presence"
                  pill
                  variant="neutral"
                  title=${presenceTooltip(row)}
                  >${STATE_LABEL[state] ?? this.statusLabel(state)}</sl-badge
                >`
          }
          ${
            row.ephemeral && this.isPresent(row.status)
              ? html`<sl-badge class="chip" pill variant="neutral"
                  >Ephemeral</sl-badge
                >`
              : nothing
          }
          <span class="slots-fact" title="Running / slots"
            >${running} / ${this.capacityOf(row)}</span
          >
          <span class="medium-up meta"
            >${
              row.last_heartbeat
                ? formatRelativeTime(row.last_heartbeat)
                : 'No heartbeat'
            }</span
          >
        </span>
        ${rowMenu(
          'runner:' + row.id,
          row.name,
          this.runnerMenu(row),
          this.menu.open === 'runner:' + row.id,
          this.menu.toggle
        )}
      </div>
      ${this.renderNotice(row)} ${disclose(open, () => this.renderDetail(row))}`;
  }

  private groupFacts(group: RunnerGroup): string {
    const parts: string[] = [];
    if (this.view.by === 'pool') {
      parts.push(plural(group.flows ?? 0, 'flow'));
      parts.push(plural(group.owners ?? 0, 'owner'));
    } else if (group.detail) parts.push(group.detail);
    return parts.join(' · ');
  }

  private groupState(group: RunnerGroup): string {
    const parts = [`${formatCount(group.available)} available`];
    if (group.busy) parts.push(`${formatCount(group.busy)} busy`);
    if (group.paused) parts.push(`${formatCount(group.paused)} paused`);
    const unknown = group.runners - group.online - group.retired;
    if (unknown > 0) parts.push(`${formatCount(unknown)} offline`);
    if (group.retired) parts.push(`${formatCount(group.retired)} retired`);
    return parts.join(' · ');
  }

  private renderGroup(group: RunnerGroup): unknown {
    const open = this.open === group.key;
    const members = open ? this.members : undefined;
    const filtersKey = JSON.stringify(runnerFilters(this.view));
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
            <span class="meta">${this.groupFacts(group)}</span>
          </span>
          <span class="right">
            ${plural(group.runners, 'runner')}
            <span class="meta state-full">${this.groupState(group)}</span>
            <span class="meta state-short"
              >${formatCount(group.available)} available</span
            >
          </span>
        </button>
      </div>
      ${disclose(
        members,
        (members) =>
          html`<div class="members">
            <div class="group-tools">
              <span class="grow"
                >${formatCount(Math.min(members.rows.length, group.runners))} of
                ${plural(group.runners, 'runner')}</span
              >
              ${
                this.canExecute
                  ? html`<button
                      type="button"
                      class="btn"
                      data-anchor=${'select:' + group.key}
                      @click=${() => {
                        if (this.selection.isGroupSelected(group.key))
                          this.selection.clear();
                        else
                          this.selection.selectGroup(
                            {
                              by: this.view.by,
                              key: group.key,
                              label: group.label,
                              count: group.runners,
                            },
                            filtersKey
                          );
                        this.requestUpdate();
                      }}
                    >
                      ${
                        this.selection.isGroupSelected(group.key)
                          ? 'Clear group'
                          : `Select ${formatCount(group.runners)}`
                      }
                    </button>`
                  : nothing
              }
            </div>
            ${
              members.failed
                ? html`<div class="notice member-notice" role="alert">
                    Could not load the runners of this group.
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
            <div role="list" aria-label=${'Runners in ' + group.label}>
              ${
                !members.ready && members.loading
                  ? html`<div class="member placeholder" aria-hidden="true">
                      <span class="stroke wide"></span>
                    </div>`
                  : members.rows.map((item) => this.renderMember(item, group))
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
      )}
    </div>`;
  }

  private renderHosted(): unknown {
    const minutes = this.hostedBalance;
    if (minutes === null) return nothing;
    const left = Math.max(0, Math.round(minutes));
    return html`<div class="block hosted-row" data-runner-id="hosted">
      <div class="group">
        <span class="toggle static">
          <span class="chevron-space" aria-hidden="true"></span>
          <span class="grow">
            <span class="name">Preloop hosted</span>
            <span class="meta"
              >Managed by Preloop · ${left} hosted minutes left this
              period</span
            >
          </span>
          <span class="right">
            ${
              left > 0
                ? html`<sl-badge class="chip" pill variant="success"
                    >Available</sl-badge
                  >`
                : html`<sl-badge class="chip" pill variant="warning"
                    >Out of minutes</sl-badge
                  >`
            }
            <span class="meta">Managed</span>
          </span>
        </span>
      </div>
    </div>`;
  }

  private renderFilters(): unknown {
    const view = this.view;
    const panel = html`<div class="filters" id="runner-filters">
      <label
        >State
        <select
          @change=${(event: Event) =>
            this.change({
              state: (event.target as HTMLSelectElement)
                .value as RunnerStateFilter,
            })}
        >
          <option value="" ?selected=${!view.state}>Any state</option>
          ${(['online', 'offline', 'paused', 'retired'] as const).map(
            (value) =>
              html`<option value=${value} ?selected=${view.state === value}>
                ${STATE_LABEL[value]}
              </option>`
          )}
        </select>
      </label>
      <label
        >Availability
        <select
          @change=${(event: Event) =>
            this.change({
              availability: (event.target as HTMLSelectElement)
                .value as RunnerAvailability,
            })}
        >
          <option value="" ?selected=${!view.availability}>
            Any availability
          </option>
          <option
            value="available"
            ?selected=${view.availability === 'available'}
          >
            Available
          </option>
          <option value="busy" ?selected=${view.availability === 'busy'}>
            Busy
          </option>
          <option value="unknown" ?selected=${view.availability === 'unknown'}>
            No recent heartbeat
          </option>
        </select>
      </label>
      <label class="inline"
        ><input
          type="checkbox"
          .checked=${view.retired}
          @change=${(event: Event) =>
            this.change({
              retired: (event.target as HTMLInputElement).checked,
            })}
        />
        Show retired runners</label
      >
      <div class="filter-actions">
        <button
          type="button"
          class="btn"
          ?disabled=${!filtered(view)}
          @click=${() => this.change({ search: '', state: '', availability: '', retired: false })}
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
    return disclose(this.filtersOpen, () => panel);
  }

  private addCommand(): string {
    const parts = ['preloop runner fg'];
    const name = this.add.name.trim();
    if (name) parts.push(`--name '${name.replace(/'/g, "'\\''")}'`);
    const pool = this.add.pool.trim() || 'local';
    parts.push(`--labels ${pool.replace(/[^\w.,-]/g, '')}`);
    const slots = Number.parseInt(this.add.concurrency, 10);
    if (
      Number.isFinite(slots) &&
      slots >= 1 &&
      slots <= RunnersView.maxConcurrency
    )
      parts.push(`--concurrency ${slots}`);
    parts.push(`--flow-execution-consent ${this.add.consent}`);
    return parts.join(' ');
  }

  private renderAdd(): unknown {
    const slots = Number.parseInt(this.add.concurrency, 10);
    const invalid =
      !Number.isFinite(slots) ||
      slots < 1 ||
      slots > RunnersView.maxConcurrency ||
      /[^\w.,-]/.test(this.add.pool.trim());
    const consent: Array<[FlowExecutionConsent, string, string]> = [
      ['always', 'Always', 'Flows run without asking.'],
      ['ask_me', 'Ask me', 'Each new flow waits for your approval.'],
      ['never', 'Never', 'No flow runs here; sessions only.'],
    ];
    return html`<sl-dialog
      label="Add runner"
      class="add-runner"
      ?open=${this.addOpen}
      @sl-after-hide=${(event: Event) => {
        if (event.target !== event.currentTarget) return;
        this.addOpen = false;
        const trigger = this.addTrigger;
        this.addTrigger = null;
        if (trigger?.isConnected) trigger.focus();
      }}
    >
      <ol class="steps">
        <li>
          <h3>Name, pool and slots</h3>
          <p class="meta">Capacity is capped by the host.</p>
          <label
            >Name
            <input
              type="text"
              .value=${this.add.name}
              placeholder="Host name"
              @input=${(e: Event) =>
                (this.add = {
                  ...this.add,
                  name: (e.target as HTMLInputElement).value,
                })}
          /></label>
          <label
            >Pool
            <input
              type="text"
              .value=${this.add.pool}
              placeholder=${this.defaultRunnerPool ?? 'local'}
              @input=${(e: Event) =>
                (this.add = {
                  ...this.add,
                  pool: (e.target as HTMLInputElement).value,
                })}
          /></label>
          <label
            >Slots
            <input
              type="number"
              min="1"
              max=${RunnersView.maxConcurrency}
              .value=${this.add.concurrency}
              @input=${(e: Event) =>
                (this.add = {
                  ...this.add,
                  concurrency: (e.target as HTMLInputElement).value,
                })}
          /></label>
          ${invalid ? html`<p class="error" role="alert">Use a valid pool and supported limit.</p>` : nothing}
        </li>
        <li>
          <h3>Consent</h3>
          <fieldset>
            <legend class="visually-hidden">Choose who can run work.</legend>
            ${consent.map(
              ([value, label, help]) =>
                html`<label class="choice"
                  ><input
                    type="radio"
                    name="add-consent"
                    .checked=${this.add.consent === value}
                    @change=${() => (this.add = { ...this.add, consent: value })}
                  /><span
                    ><strong>${label}</strong>
                    <span class="meta">${help}</span></span
                  ></label
                >`
            )}
          </fieldset>
        </li>
        <li>
          <h3>Start it on the host</h3>
          <p class="meta">Only this pool can assign work to it.</p>
          <div class="command">
            <code>${this.addCommand()}</code>
            <sl-copy-button
              value=${this.addCommand()}
              ?disabled=${invalid}
            ></sl-copy-button>
          </div>
          <p class="meta">
            The runner appears here after its first heartbeat. No contact yet?
            Check the installation.
            <a
              href="https://docs.preloop.ai/guide/runners"
              target="_blank"
              rel="noopener noreferrer"
              >Runner docs</a
            >
          </p>
        </li>
      </ol>
      <div class="footer" slot="footer">
        <button type="button" class="btn" @click=${() => this.refreshAll()}>
          Check for it
        </button>
        <button
          type="button"
          class="btn primary"
          @click=${() => (this.addOpen = false)}
        >
          Done
        </button>
      </div>
    </sl-dialog>`;
  }

  private renderPoolDialog(): unknown {
    return html`<sl-dialog
      label="Default pool"
      class="default-pool-dialog"
      ?open=${this.poolOpen}
      @sl-after-hide=${(event: Event) => {
        if (event.target !== event.currentTarget) return;
        this.poolOpen = false;
        this.anchor('default-pool')?.focus();
      }}
    >
      <p class="meta">
        Applies when a flow has no runner of its own. Name flows inheriting this
        choice before it changes.
      </p>
      ${this.loading ? html`<span class="stroke wide"></span>` : this.renderDefaultPoolControl()}
    </sl-dialog>`;
  }

  private renderBody(): unknown {
    const groups = this.groups;
    if (!groups) return nothing;
    if (!groups.ready && !groups.failed) return placeholderGroups(7);
    if (groups.ready && !groups.rows.length)
      return filtered(this.view)
        ? html`<div class="card">
            ${this.renderHosted()}
            <div class="empty">
              No matching runners.
              <button
                type="button"
                class="btn"
                @click=${() => this.change({ search: '', state: '', availability: '', retired: false })}
              >
                Show all runners
              </button>
            </div>
          </div>`
        : html`<div class="card">
            ${this.renderHosted()}
            <div class="empty">
              Runners supply a place for flows to run.
              <button
                type="button"
                class="btn primary"
                @click=${(event: Event) => this.openAdd(event.currentTarget as HTMLElement)}
              >
                Add runner
              </button>
            </div>
          </div>`;
    return html`<div class="card" role="list" aria-label="Runner groups">
        ${this.renderHosted()}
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

  /** Open the Add runner sheet; the header lives on the routed element. */
  openAdd(trigger?: HTMLElement | null): void {
    this.addTrigger = trigger ?? null;
    this.addOpen = true;
  }

  private countText(): unknown {
    const count = this.count;
    if (!count) return html`<span class="stroke"></span>`;
    const matched = filtered(this.view)
      ? `${formatCount(count.matched)} of ${plural(count.total, 'runner')}`
      : plural(count.total, 'runner');
    return `${matched} · ${plural(count.pools, 'pool')}`;
  }

  private renderSelection(): unknown {
    if (!this.canExecute || this.selection.empty) return nothing;
    const matched = this.count?.matched;
    return renderSelectionBar({
      selection: this.selection,
      matched,
      noun: NOUN,
      actions: [
        { label: 'Pause', enabled: true, run: (t) => this.bulk('pause', t) },
        { label: 'Resume', enabled: true, run: (t) => this.bulk('resume', t) },
        { label: 'Retire', enabled: true, run: (t) => this.bulk('retire', t) },
      ],
      selectAll: () => {
        this.selection.selectAll(
          matched ?? 0,
          JSON.stringify(runnerFilters(this.view))
        );
        this.requestUpdate();
      },
      clear: () => {
        this.selection.clear();
        this.requestUpdate();
      },
    });
  }

  render() {
    if (!this.allowed || this.cache.disposed)
      return html`<section class="page">
        <div class="card">
          <div class="empty" role="alert">
            You cannot see this pool. Management also requires ownership. Ask an
            admin for access.
          </div>
        </div>
      </section>`;
    const view = this.view;
    const chips: Array<[string, () => void]> = [];
    if (view.state)
      chips.push([STATE_LABEL[view.state], () => this.change({ state: '' })]);
    if (view.availability)
      chips.push([
        view.availability === 'unknown'
          ? 'No recent heartbeat'
          : (STATE_LABEL[view.availability] ?? 'Available'),
        () => this.change({ availability: '' }),
      ]);
    if (view.retired)
      chips.push(['Retired shown', () => this.change({ retired: false })]);
    const groups = this.groups;
    return html`<section class="page">
      <div class="tools">
        <label class="search">
          ${searchIcon()}
          <span class="visually-hidden">Find a runner or owner</span>
          <input
            type="search"
            placeholder="Find a runner or owner"
            .value=${view.search}
            @input=${(event: Event) => this.onSearch((event.target as HTMLInputElement).value)}
          />
        </label>
        <div class="segmented" role="tablist" aria-label="Group runners by">
          ${TABS.map(
            ([by, label]) =>
              html`<button
                type="button"
                role="tab"
                class="btn"
                aria-selected=${view.by === by}
                tabindex=${view.by === by ? 0 : -1}
                @click=${() => view.by !== by && this.change({ by })}
                @keydown=${(event: KeyboardEvent) => {
                  if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft')
                    return;
                  const next = view.by === 'pool' ? 'owner' : 'pool';
                  this.change({ by: next });
                  void this.updateComplete.then(() =>
                    this.renderRoot
                      .querySelector<HTMLElement>(
                        '.segmented [aria-selected=true]'
                      )
                      ?.focus()
                  );
                }}
              >
                ${label}
              </button>`
          )}
        </div>
        <button
          type="button"
          class="btn"
          aria-expanded=${this.filtersOpen}
          aria-controls="runner-filters"
          @click=${() => (this.filtersOpen = !this.filtersOpen)}
        >
          ${filterIcon()} Filters
        </button>
        <button
          type="button"
          class="btn"
          data-anchor="default-pool"
          @click=${() => (this.poolOpen = true)}
        >
          Default pool
        </button>
        ${pinControl('runners', { group: view.by, state: view.state, availability: view.availability, retired: view.retired ? 'shown' : '' })}
        <span class="count" role="status"
          >${this.countFailed ? 'Count unavailable' : this.countText()}</span
        >
      </div>
      ${this.renderFilters()}
      ${
        chips.length
          ? html`<div class="chips active-filters">
              ${chips.map(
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
      ${this.renderSelection()}
      ${
        groups?.failed
          ? html`<div class="notice" role="alert">
              Runner inventory unavailable.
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
              Runner inventory changed.
              <button
                type="button"
                class="btn"
                @click=${() => this.refreshAll()}
              >
                Refresh
              </button>
            </div>`
          : nothing
      }
      ${disclose(
        this.notice || this.error,
        (message) =>
          html`<div class="notice" role="alert">
            ${message}
            <button
              type="button"
              class="btn text"
              @click=${() => {
                this.notice = '';
                this.error = null;
              }}
            >
              Dismiss
            </button>
          </div>`
      )}
      <div data-tab-panel>${this.renderBody()}</div>
      <runner-compliance
        ?hidden=${!groups?.ready && !groups?.failed}
      ></runner-compliance>
      <capability-extension
        name="runner-pools"
        .context=${{ pools: this.poolNames().join(',') }}
      ></capability-extension>
      <capability-extension
        name="runner-sharing"
        .context=${{
          runnerId: new URLSearchParams(window.location.search).get('sharing'),
          runners: this.runners
            .filter((row) => Boolean(row.registered_by_user_id))
            .map((row) => ({
              id: row.id,
              name: row.name,
              owner_user_id: row.registered_by_user_id,
            })),
        }}
      ></capability-extension>
      <new-runner-session-dialog
        runner-id=${this.sessionRunnerId}
        ?open=${Boolean(this.sessionRunnerId)}
        @runner-session-dialog-hide=${() => (this.sessionRunnerId = '')}
        @runner-session-started=${(e: CustomEvent<{ session_id: string }>) => {
          Router.go(
            consoleHref(
              `/console/runtime-sessions?sessionId=${encodeURIComponent(e.detail.session_id)}`
            )
          );
        }}
      ></new-runner-session-dialog>
      ${this.renderAdd()} ${this.renderPoolDialog()}
      <runner-impact-dialog></runner-impact-dialog>
      <work-selection-dialog></work-selection-dialog>
    </section>`;
  }

  updated(): void {
    if (!this.linkedRunnerId || this.linkedRunnerShown) return;
    const row = this.renderRoot.querySelector(
      `[data-runner-id="${CSS.escape(this.linkedRunnerId)}"]`
    );
    if (!row) return;
    this.linkedRunnerShown = true;
    row.scrollIntoView?.({ block: 'center' });
  }

  static styles = [
    ...RunnersView.styles,
    ...groupedStyles,
    unsafeCSS(`
      .head-actions { display: flex; gap: var(--sl-spacing-small); flex-wrap: wrap; }
      .head-actions a.btn { text-decoration: none; }
      /* Drawn once the list above has its height, so it never jumps. */
      runner-compliance[hidden] { display: none; }
      .segmented { display: inline-flex; }
      .segmented .btn { border-radius: 0; }
      .segmented .btn:first-child { border-radius: var(--sl-border-radius-medium) 0 0 var(--sl-border-radius-medium); }
      .segmented .btn:last-child { border-radius: 0 var(--sl-border-radius-medium) var(--sl-border-radius-medium) 0; margin-left: -1px; }
      .segmented .btn[aria-selected='true'] { background: var(--console-selected, var(--console-button-border)); font-weight: 600; }
      .active-filters { margin-bottom: var(--sl-spacing-small); }
      .chip-button { border-radius: 999px; }
      .more-row.bare { border-top: none; padding-left: 0; }
      .member.runner { flex-wrap: nowrap; }
      .member.runner .runner-toggle {
        flex: 1; min-width: 0; display: flex; align-items: center; text-align: left;
        background: none; border: none; color: inherit; font: inherit; padding: 0; cursor: pointer;
        min-height: var(--hit, 32px);
      }
      .member.runner .name { font-weight: 500; }
      .member.runner .meta { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
      .member.linked { box-shadow: inset 3px 0 var(--console-action); }

      .slots-fact { font-variant-numeric: tabular-nums; }
      .hosted-row .toggle.static { cursor: default; }
      .chevron-space { width: 16px; flex: none; }
      .detail { padding: var(--sl-spacing-small) var(--sl-spacing-large) var(--sl-spacing-medium) 3.25rem; border-top: 1px solid var(--console-hairline); }
      .detail dl { margin: 0; display: grid; grid-template-columns: max-content 1fr; gap: var(--sl-spacing-x-small) var(--sl-spacing-large); }
      .detail dt { color: var(--console-meta-color); font-size: var(--console-text-meta); padding-top: 2px; }
      .detail dd { margin: 0; min-width: 0; }
      .routed { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 2px; }
      .routed li { display: flex; gap: var(--sl-spacing-small); align-items: baseline; flex-wrap: wrap; }
      .executions { display: flex; flex-wrap: wrap; gap: var(--sl-spacing-x-small); }
      runner-compliance { display: block; margin-top: var(--sl-spacing-large); }
      .steps { margin: 0; padding-left: 1.25rem; display: flex; flex-direction: column; gap: var(--sl-spacing-medium); }
      .steps h3 { margin: 0 0 var(--sl-spacing-2x-small); font-size: var(--console-text-body); }
      .steps label { display: flex; flex-direction: column; gap: 2px; margin-top: var(--sl-spacing-x-small); font-size: var(--console-text-meta); }
      .steps label.choice { flex-direction: row; align-items: flex-start; gap: var(--sl-spacing-small); }
      .steps input[type='text'], .steps input[type='number'] {
        min-height: var(--hit, 32px); padding: 0 var(--sl-spacing-small); border-radius: var(--sl-border-radius-medium);
        border: 1px solid var(--console-button-border); background: var(--console-button-face); color: inherit; font: inherit;
      }
      fieldset { border: none; margin: 0; padding: 0; }
      .command { display: flex; align-items: center; gap: var(--sl-spacing-x-small); padding: var(--sl-spacing-x-small) var(--sl-spacing-small); border: 1px solid var(--console-hairline); border-radius: var(--sl-border-radius-medium); }
      .command code { flex: 1; min-width: 0; white-space: pre-wrap; overflow-wrap: anywhere; font-size: var(--console-text-meta); }
      .error { color: var(--console-body-color); font-weight: 500; }
      sl-dialog::part(panel), sl-drawer::part(panel) { background: var(--console-surface-raised, var(--console-surface)); }
      sl-drawer .filters { background: none; padding: 0; }
      .footer { display: flex; justify-content: flex-end; gap: var(--sl-spacing-small); }
      @media (max-width: 1023px) {
        .member.runner .facts .medium-up { display: none; }
      }
      .state-short { display: none; }
      @media (max-width: 767px) {
        .state-full { display: none; }
        .state-short { display: block; }
        .member.runner {
          display: grid;
          grid-template-columns: auto minmax(0, 1fr) auto;
          grid-template-areas: 'check name menu' '. facts facts';
          align-items: center;
        }
        .member.runner .check { grid-area: check; }
        .member.runner .runner-toggle { grid-area: name; }
        .member.runner .menu { grid-area: menu; }
        .member.runner .facts { grid-area: facts; }
        .tools { flex-wrap: wrap; }
        .tools .search { flex-basis: 100%; }
        .detail { padding-left: var(--sl-spacing-medium); }
        .detail dl { grid-template-columns: 1fr; }
        .detail dt { padding-top: var(--sl-spacing-x-small); }
      }
    `),
  ];
}

declare global {
  interface HTMLElementTagNameMap {
    'console-runners-page': ConsoleRunnersPage;
  }
}
