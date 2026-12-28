import { sortChoices } from '../../components/page-filters';
import '../../components/explained-value';
import '../../components/page-filters';
import '../../components/list-bar-swap';
import { ListSelectionController } from '../../components/list-selection';
import { pageFrameStyles } from '../../styles/page-frame';
import { pinControl } from '../../components/pin-view';
import '../../components/add-ai-model-modal';
import type { FormRequest } from '../../services/console-form';
import {
  LitElement,
  css,
  html,
  nothing,
  render,
  unsafeCSS,
  type PropertyValues,
} from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { keyed } from 'lit/directives/keyed.js';
import {
  DISMISSALS_UNSUPPORTED,
  dismissAttentionItem,
  getAttentionDismissals,
  type AttentionDismissal,
  getAIModel,
  deleteAIModel,
  updateAIModel,
  fetchWithAuth,
  getFeatures,
  ModelInUseError,
} from '../../api';
import { consolePanel } from '../../console-route-aliases';
import {
  currentConsoleSession,
  type ConsoleSession,
  isHistoryTraversal,
} from '../../console-session';
import { confirmDialog } from '../../components/confirm-dialog';
import { focusConsoleHeading } from '../../console-transition';
import {
  CONSOLE_PAGE_SIZE,
  ConsolePager,
  type CursorPage,
  primePage,
} from '../../console-paging';
import { warmOnIntent } from '../../console-intent';
import { pendingCell } from '../../components/pending-cell';
import { consoleRouteLoaders } from '../../components/console-route-loaders';
import {
  ConsoleWindowedList,
  type ConsoleRow,
  type ListAnchor,
} from '../../components/console-windowed-list';
import '../../components/console-windowed-list';
import '../../components/allowance-notice';
import '../../components/view-header';
import { accountAliases } from '../../components/add-model';
import { modelAccess } from '../../components/model-access';
import { hasPermission } from '../../permissions';
import type { AIModel, AIModelUsedByResponse } from '../../types';
import { sharedResourceHref } from './hierarchy/shared-badge';
import { replaceListFilters } from '../../utils/list-filter-url';
import { normalizeTimeRangeKey } from '../../utils/time-range';
import { formatUsd } from '../../utils/money';
import { formatCount } from '../../utils/count-format';
import {
  markerSinceLabel,
  withFailuresSinceMarker,
  modelAttentionState,
  unpricedAttentionState,
  type ModelAttentionState,
  type UnpricedAttentionState,
} from '../../utils/model-attention';
import { formatLocalDateTime } from '../../utils/date';
import { loadViewMode, saveViewMode } from '../../utils/view-mode';
import { ActivityRefresh } from '../../utils/activity-refresh';
import { onLiveReturn } from '../../utils/live-return';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import { consoleDialogStyles } from '../../styles/console-dialog';
import { modelStyles } from '../../styles/model-console';
import consoleStyles from '../../styles/console-styles.css?inline';
import {
  aheadSpend,
  failureMarker,
  invalidateModels,
  modelSource,
  modelsPath,
  priceLabels,
  priceQuery,
  readFailureCounts,
  readModel,
  readPrice,
  returnToCase,
  withoutPrice,
  type ModelCount,
  type ModelPeriod,
  type ModelRow,
  type ModelSpend,
} from './model-data';
import {
  afterRemoval,
  defaultFollowers,
  readBuiltIn,
  readDefaultFollowers,
  removeDefault,
  restoreDefault,
} from './default-model';
import type { ConsoleReadCache } from '../../console-read-cache';
import { COVERED, NOT_SHOWN } from './model-detail-spend';

const anchors = new WeakMap<ConsoleReadCache, ListAnchor>();
const viewKey = 'preloop.models.view_mode';
const filterKeys = [
  'q',
  'provider',
  'health',
  'gateway',
  'credential',
  'unpriced',
  'default_only',
  'connection',
];
const controls = ['last-24h', 'last-7', 'last-30', 'last-90', 'last-365'];
const names = ['24 hours', '7 days', '30 days', '90 days', '1 year'];
const number = (n: number | null): string =>
  n == null ? 'Unknown' : formatCount(n);
/** Account totals change slowly: renew them this often on a busy account. */
const TOTALS_MS = 300_000;
type CostAccess = 'pending' | 'allowed' | 'withheld';
type MarkerBatch = {
  period: ModelPeriod;
  markers: { id: string; key: string; pair: string }[];
};
type Action =
  | 'Set default'
  | 'Remove default'
  | 'Delete'
  | 'Rotate credential'
  | 'Remove credential'
  | 'Edit model';
type Review = {
  action: Action;
  rows: ModelRow[];
  controller: AbortController;
  impact?: AIModelUsedByResponse[];
  /** Built-in models that can follow a removed default. */
  builtIn?: string[];
  error?: string;
};

/** Changes that reach every flow following the account default. */
function changesDefault(action: Action): boolean {
  return action === 'Set default' || action === 'Remove default';
}

/** The control that has focus, through every shadow root. */
function focused(): HTMLElement | undefined {
  let active = document.activeElement;
  while (active?.shadowRoot?.activeElement)
    active = active.shadowRoot.activeElement;
  return active instanceof HTMLElement ? active : undefined;
}

function destructive(action: Action): boolean {
  return action === 'Delete' || action === 'Remove credential';
}

/**
 * A provider's name, told apart from other connections with the same name:
 * by ownership when that differs, otherwise by its place in the list.
 */
export function providerName(row: ModelRow, rows: readonly ModelRow[]): string {
  const same = rows.filter((other) => other.name === row.name);
  if (same.length < 2) return row.name;
  const owners = same.filter((other) => other.ownership === row.ownership);
  if (owners.length === 1) return `${row.name} · ${row.ownership}`;
  const routes = owners.filter((other) => other.route === row.route);
  if (row.route && routes.length === 1) return `${row.name} · ${row.route}`;
  const place = same.findIndex((other) => other.id === row.id) + 1;
  return place > 1 ? `${row.name} · connection ${place}` : row.name;
}

/** "2 stored credentials", "Mixed · 1 stored", "Missing". */
export function signInFact(row: ModelRow): string {
  const stored = `${row.configured} stored ${row.configured === 1 ? 'credential' : 'credentials'}`;
  if (row.credentials === 'Stored') return stored;
  if (row.credentials === 'Repair') return 'Failed · ' + stored;
  return row.configured ? `${row.credentials} · ${stored}` : row.credentials;
}

/** Read the first page of Models ahead of a likely visit. */
export async function warmModels(session: ConsoleSession): Promise<void> {
  if (!hasPermission(session.permissions, 'view_ai_models')) return;
  const filters = { group: 'false' };
  await primePage(
    session.cache,
    { resource: 'models', filters, range: 'last-30', sort: 'name' },
    modelSource(
      filters,
      'last-30',
      'name',
      hasPermission(session.permissions, 'view_cost') ? aheadSpend : undefined
    )
  );
}

@customElement('model-directory')
export class ModelDirectory extends LitElement {
  @property({ attribute: false }) connection = '';
  @property({ attribute: false }) initialFilters: Record<string, string> = {};
  @property() period = '';
  @property({ attribute: false }) parentCost: CostAccess = 'allowed';
  @property({ attribute: false }) parentRefresh = 0;
  /** The provider list re-read itself for live activity. */
  @property({ attribute: false }) parentActivity = 0;
  private refreshRevision = 0;
  private activityRevision = 0;
  private totalsAt = 0;
  private readonly activity = new ActivityRefresh(() => void this.revalidate());
  @state() private providers = false;
  private readonly narrow = matchMedia('(max-width: 767px)');
  @state() private filters: Record<string, string> = {};
  @state() private range = 'last-30';
  @state() private sort = 'name';
  @state() private cards = loadViewMode(viewKey) === 'cards';
  @state() private dense = false;
  @state() private columns = ['provider', 'tokens', 'cost'];
  private readonly selection = new ListSelectionController<ModelRow>(this, {
    idOf: (row) => row.id,
    selectable: (row) => row.ownership === 'Account',
  });
  @state() private adding?: {
    aliases: ReadonlySet<string>;
    source?: ReturnType<typeof modelSource>;
  };
  private startingConnection?: ModelRow;
  @state() private editing?: AIModel;
  @state() private review?: Review;
  @state() private busy = false;
  @state() private message = '';
  /** Undo stands beside the message that offered it, never a later one. */
  @state() private removed?: { row: ModelRow; message: string };
  @state() private prices = false;
  private replacement = '';
  private session = currentConsoleSession();
  private pager?: ConsolePager<ModelRow>;
  /** The last complete rows, on screen until the next selection is read. */
  private held?: { rows: ModelRow[]; count?: ModelCount };
  private markerRead?: AbortController;
  private dismissalRead?: Promise<AttentionDismissal[]>;
  private dismissals: AttentionDismissal[] = [];
  private markerCounts = new Map<string, number>();
  private spend?: ModelSpend;
  @state() private connectionWithheld = false;
  private cleanup: Array<() => void> = [];
  private debounce?: number;
  private launch?: AbortSignal;
  private origin?: HTMLElement;
  private get embedded(): boolean {
    return !!this.connection;
  }
  private can(permission: string): boolean {
    const active = currentConsoleSession();
    return (
      !!active?.enabled &&
      active.cache === this.session?.cache &&
      hasPermission(active.permissions, permission)
    );
  }
  private get list(): ConsoleWindowedList<ModelRow> | null {
    return this.renderRoot.querySelector('console-windowed-list');
  }
  private get byCost(): boolean {
    return this.sort === 'cost' || this.sort === '-cost';
  }
  private get costAccess(): CostAccess {
    if (!this.can('view_cost') || this.connectionWithheld) return 'withheld';
    const pager = this.pager;
    // Both halves recheck access. Neither a cached hit nor a failed refresh
    // confirms the spend on the other half, including earlier cursor pages.
    if (
      !pager?.ready ||
      (pager.loading && !pager.loadingMore) ||
      pager.pageFailed ||
      !pager.countConfirmed
    )
      return 'pending';
    const decisions = [
      (pager.count as ModelCount).cost_withheld,
      ...pager.pages.map((page) =>
        'cost_withheld' in page ? page.cost_withheld : undefined
      ),
    ];
    if (decisions.includes(true)) return 'withheld';
    if (!decisions.every((veto) => veto === false)) return 'pending';
    return this.parentCost;
  }
  /** The amount is on its way: say nothing yet, rather than "not known". */
  private get costWaits(): boolean {
    return (
      this.costAccess === 'pending' &&
      !!this.pager?.loading &&
      !this.pager.countFailed
    );
  }
  private get selects(): boolean {
    return !this.providers && !this.embedded && this.can('delete_ai_models');
  }
  protected willUpdate(): void {
    this.selection.setItems(this.selects ? (this.pager?.rows ?? []) : []);
  }
  protected updated(changes: PropertyValues<this>): void {
    if (!this.embedded) return;
    if (
      changes.has('parentRefresh') &&
      changes.get('parentRefresh') !== undefined
    )
      void this.loadRows();
    if (
      changes.has('parentActivity') &&
      changes.get('parentActivity') !== undefined
    )
      void this.revalidate();
    if (this.parentCost === 'allowed' && this.costAccess === 'withheld')
      this.dispatchEvent(new CustomEvent('cost-withheld'));
  }
  private costLabel(value: ModelRow | ModelCount, summary = false): string {
    const access = this.costAccess;
    if (access === 'withheld') return summary ? 'Cost withheld' : 'Withheld';
    const amount =
      access === 'allowed'
        ? (this.spend?.amounts.get(value) ?? aheadSpend.amounts.get(value))
        : undefined;
    // A zero over covered requests is not what they cost.
    const reason = amount?.cost === 0 ? amount.zero : null;
    const cost = reason
      ? reason === 'covered'
        ? COVERED
        : summary
          ? 'Cost not shown here'
          : NOT_SHOWN
      : typeof amount?.cost === 'number' && Number.isFinite(amount.cost)
        ? formatUsd(amount.cost)
        : null;
    // One request without a price hides the total. What is priced is still
    // known, and is a lower bound.
    const known =
      cost === null &&
      typeof amount?.known === 'number' &&
      Number.isFinite(amount.known) &&
      amount.known > 0
        ? formatUsd(amount.known)
        : null;
    if (!summary) return cost ?? (known === null ? 'Unknown' : known + '+');
    const prior =
      // Nobody checked why an earlier period cost nothing, so say nothing.
      typeof amount?.prior === 'number' &&
      Number.isFinite(amount.prior) &&
      amount.prior !== 0
        ? ' · ' + formatUsd(amount.prior) + ' prior period'
        : '';
    return (
      (cost !== null
        ? reason
          ? cost
          : cost + ' est.'
        : known !== null
          ? known + ' est. or more'
          : 'Unknown cost') + prior
    );
  }
  connectedCallback(): void {
    super.connectedCallback();
    if (!this.can('view_ai_models')) return;
    this.cleanup.push(
      this.session!.cache.onDispose(() => {
        this.resetMarkers();
        this.close();
        this.pager?.disconnect();
        this.requestUpdate();
      })
    );
    const resize = (): void => this.requestUpdate();
    this.narrow.addEventListener('change', resize);
    this.cleanup.push(() => this.narrow.removeEventListener('change', resize));
    this.route();
    void getFeatures()
      .then((r) => (this.prices = r.features?.model_price_overrides === true))
      .catch(() => {});
    if (!this.embedded) {
      this.cleanup.push(onLiveReturn(this.activity.request));
      for (const topic of [
        'gateway_activity',
        'budget_health',
        'runtime_sessions',
        'managed_agents',
      ]) {
        this.cleanup.push(
          unifiedWebSocketManager.subscribe(topic, (message) => {
            this.noteRequest(message);
            this.activity.request();
          })
        );
      }
    }
  }
  protected async firstUpdated(): Promise<void> {
    // A direct visit has no previous route to hand focus to the new heading.
    const header = this.renderRoot.querySelector<LitElement>('view-header');
    if (!header || this.adding || location.hash || isHistoryTraversal()) return;
    await header.updateComplete;
    if (header.isConnected && document.activeElement === document.body) {
      const title = header.shadowRoot?.querySelector('h1');
      if (title) focusConsoleHeading(title);
    }
  }
  disconnectedCallback(): void {
    const anchor = this.list?.anchor();
    if (this.session && anchor && !this.embedded)
      anchors.set(this.session.cache, anchor);
    this.cleanup.splice(0).forEach((f) => f());
    clearTimeout(this.debounce);
    this.activity.reset();
    this.pager?.disconnect();
    this.resetMarkers();
    this.replacement = '';
    this.review?.controller.abort();
    this.review = undefined;
    this.editing = undefined;
    this.adding = undefined;
    super.disconnectedCallback();
  }
  route(): void {
    const query = new URLSearchParams(location.search);
    this.providers =
      !this.embedded && consolePanel(location.pathname, query) === 'providers';
    this.filters = this.embedded
      ? { ...this.initialFilters, connection: this.connection }
      : Object.fromEntries(
          filterKeys.filter((k) => query.get(k)).map((k) => [k, query.get(k)!])
        );
    this.range =
      normalizeTimeRangeKey(this.period || query.get('range')) || 'last-30';
    if (!controls.includes(this.range)) this.range = 'last-30';
    this.sort = this.embedded ? 'name' : query.get('sort') || 'name';
    if (this.byCost && !this.can('view_cost')) {
      this.sort = 'name';
      replaceListFilters({ sort: null });
    }
    if (!this.pager || this.currentRoute !== location.href) this.load();
    if (!this.embedded && query.get('dialog') === 'add') void this.openAdd();
  }
  private currentRoute = '';
  private load(): void {
    this.currentRoute = location.href;
    if (!this.can('view_ai_models')) return;
    if (this.review) this.close();
    this.selection.clear();
    const shown = this.pager;
    if (shown?.ready && !shown.partial && !shown.pageFailed)
      this.held = {
        rows: [...shown.rows],
        count: shown.count as ModelCount | undefined,
      };
    shown?.disconnect();
    this.resetMarkers();
    const cache = this.session!.cache;
    const filters = { ...this.filters, group: String(this.providers) };
    const query = {
      resource: 'models',
      filters,
      range: this.range,
      sort: this.sort,
    };
    this.spend = {
      amounts: new WeakMap(),
      refusedSort: () => this.change('sort', 'name'),
    };
    const pager = new ConsolePager(
      cache,
      query,
      modelSource(
        filters,
        this.range,
        this.sort,
        this.can('view_cost') ? this.spend : undefined
      ),
      () => this.requestUpdate()
    );
    this.pager = pager;
    const back = !this.embedded && isHistoryTraversal();
    void this.loadRows();
    const anchor = back && anchors.get(cache);
    if (anchor) void this.updateComplete.then(() => this.list?.restore(anchor));
  }
  private refresh(): void {
    if (!this.session || this.session.cache.disposed) return;
    invalidateModels(this.session.cache);
    void this.loadRows();
  }
  /** Live activity re-reads the rows, never the read already under way. */
  private async revalidate(): Promise<void> {
    const pager = this.pager;
    const cache = this.session?.cache;
    if (!pager || !cache || cache.disposed || !this.can('view_ai_models'))
      return;
    await this.activity.run(async () => {
      const totals = Date.now() - this.totalsAt >= TOTALS_MS;
      if (totals) this.totalsAt = Date.now();
      cache.expire('model.usage', 'model.activity', 'model.activity.count');
      await pager.revalidate(totals);
      if (pager !== this.pager || !this.markerRead) return;
      this.activityRevision++;
      this.requestUpdate();
      await this.loadMarkers(pager, 0, 'activity', this.markerRead.signal);
    });
  }
  /** Count a finished request on its row until the next read confirms it. */
  private noteRequest(message: unknown): void {
    const { type, timestamp, payload } = (message ?? {}) as {
      type?: string;
      timestamp?: string;
      payload?: Record<string, unknown>;
    };
    if (type !== 'model_gateway_call' || !payload) return;
    const { ai_model_id: id, total_tokens: tokens } = payload;
    if (typeof id !== 'string' || this.providers) return;
    this.pager?.patch(id, (row) => {
      if (row.ownership === 'Shared') return;
      if (row.requests !== null) row.requests++;
      if (row.tokens !== null && typeof tokens === 'number')
        row.tokens += tokens;
      if (typeof timestamp === 'string') row.last_request = timestamp;
    });
  }
  private resetMarkers(): void {
    this.markerRead?.abort();
    this.dismissalRead = undefined;
    this.dismissals = [];
    this.markerCounts.clear();
  }
  private marker(row: ModelRow): {
    key: string;
    pair: string;
    state: ModelAttentionState;
  } | null {
    const state = this.failureState(row);
    const marker = state && failureMarker(row.id, this.range, state);
    return marker && { ...marker, state: state! };
  }
  private failureState(row: ModelRow): ModelAttentionState | null {
    if (!row.alias_failures?.length || row.ownership === 'Shared') return null;
    return modelAttentionState(
      {
        failedRequests: row.failures,
        aliasFailures: row.alias_failures.map((group) => ({
          failureAlias: group.alias,
          lastFailureAt: group.last_failure_at,
          failedRequests: group.failed_requests,
          failedRequestsSince: group.failed_requests_since,
        })),
      },
      this.dismissals
    );
  }
  private unpricedState(row: ModelRow): UnpricedAttentionState | null {
    if (!row.unpriced || row.ownership === 'Shared') return null;
    return unpricedAttentionState(
      {
        modelAlias: row.alias,
        providerName: row.provider_id,
        unpricedRequests: row.unpriced,
      },
      this.dismissals
    );
  }
  /** Same statement, same record as the model's own page and the Inbox. */
  private async dismiss(
    state: { itemId: string; fingerprint: string },
    reason: 'expected' | 'snoozed' | 'fixed'
  ): Promise<void> {
    if (this.busy) return;
    this.busy = true;
    this.message = '';
    try {
      await dismissAttentionItem(state.itemId, {
        fingerprint: state.fingerprint,
        reason,
        snooze_days: reason === 'snoozed' ? 7 : undefined,
      });
      this.message = 'Alert dismissed. It returns if this changes.';
    } catch {
      this.message = 'Could not dismiss that alert. Try again.';
    } finally {
      this.busy = false;
    }
    this.refresh();
  }
  private dismissChoices(row: ModelRow): unknown {
    if (!this.can('manage_agents')) return nothing;
    // Nothing failed since the answer: there is nothing left to answer.
    const known = this.failureState(row);
    const failure =
      known && row.health === 'Acknowledged'
        ? withFailuresSinceMarker(known, 0)
        : known;
    const unpriced = this.unpricedState(row);
    const choice = (
      state: { itemId: string; fingerprint: string },
      reason: 'expected' | 'snoozed' | 'fixed',
      label: string
    ) =>
      html`<sl-button
        size="small"
        ?disabled=${this.busy}
        @click=${() => this.dismiss(state, reason)}
        >${label}</sl-button
      >`;
    const line = (label: string, choices: unknown) =>
      html`<div
        role="group"
        aria-label=${label}
        style="display:flex;flex-wrap:wrap;gap:var(--sl-spacing-small);align-items:center;margin-top:var(--sl-spacing-small)"
      >
        <span>${label}</span>${choices}
      </div>`;
    return html`${
      failure?.dismissable
        ? line(
            'Dismiss the failure alert:',
            html`${choice(failure, 'expected', 'Expected')}
            ${choice(failure, 'snoozed', 'Snooze 7 days')}
            ${choice(failure, 'fixed', 'Fixed')}`
          )
        : failure?.marked && failure.markerLabel
          ? html`<div>${failure.markerLabel}. New failures bring it back.</div>`
          : nothing
    }${
      unpriced?.dismissable
        ? line(
            'Dismiss the missing price alert:',
            html`${choice(unpriced, 'expected', 'Expected for this model')}
            ${choice(unpriced, 'snoozed', 'Snooze 7 days')}`
          )
        : unpriced?.markerLabel
          ? html`<div>${unpriced.markerLabel}.</div>`
          : nothing
    }`;
  }
  /** Reuse one dismissal read on continuation pages. Never re-count earlier rows. */
  private loadRows(more = false): Promise<void> {
    if (more) return this.readRows(true);
    this.totalsAt = Date.now();
    return this.activity.run(() => this.readRows(false));
  }
  private async readRows(more: boolean): Promise<void> {
    const pager = this.pager;
    if (!pager || (more && (pager.loading || !pager.hasMore))) return;
    const first = more ? pager.pages.length : 0;
    if (!more) {
      this.refreshRevision++;
      this.connectionWithheld = false;
      this.markerRead?.abort();
      this.markerRead = new AbortController();
      this.dismissalRead = undefined;
    }
    if (!this.markerRead) return;
    const { signal } = this.markerRead;
    await (more ? pager.loadMore() : pager.refresh());
    await this.loadMarkers(pager, first, more ? 'more' : 'load', signal);
  }
  /** Activity reuses the dismissals and splits this visit has already read. */
  private async loadMarkers(
    pager: ConsolePager<ModelRow>,
    first: number,
    reason: 'load' | 'more' | 'activity',
    signal: AbortSignal
  ): Promise<void> {
    if (signal.aborted || this.providers || !this.can('view_ai_models')) return;
    const pages = pager.pages.slice(first) as (CursorPage<ModelRow> &
      ModelPeriod)[];
    if (
      pager.pageFailed ||
      !pages.some((p) =>
        p.items.some(
          (r) =>
            r.ownership !== 'Shared' && (r.alias_failures?.length || r.unpriced)
        )
      )
    ) {
      if (reason === 'load') {
        this.dismissals = [];
        this.markerCounts.clear();
      }
      this.requestUpdate();
      return;
    }
    this.dismissalRead ??= getAttentionDismissals(signal)
      .then((items) =>
        items === DISMISSALS_UNSUPPORTED
          ? []
          : items.filter((d) => /^model(-unpriced)?:/.test(d.item_id))
      )
      .catch(() => []);
    const dismissals = await this.dismissalRead;
    if (signal.aborted) return;
    this.dismissals = dismissals;
    const previous = this.markerCounts;
    if (reason === 'load') this.markerCounts = new Map();
    // Pages can have different history cutoffs. Combine only equal windows,
    // and bound repeated query parameters to one page of model IDs.
    const pending = new Map<string, MarkerBatch>();
    for (const page of pages) {
      const period = JSON.stringify([page.period_start, page.period_end]);
      const batch = pending.get(period) ?? { period: page, markers: [] };
      pending.set(period, batch);
      for (const row of page.items) {
        const marker = this.marker(row);
        if (!marker) continue;
        const { key, pair, state } = marker;
        const count = state.failuresSinceMarker ?? previous.get(key);
        if (count !== undefined) this.markerCounts.set(key, count);
        if (
          state.failuresSinceMarker === null &&
          (reason !== 'activity' || !this.markerCounts.has(key))
        )
          batch.markers.push({ id: row.id, key, pair });
      }
    }
    this.requestUpdate();
    for (const { period, markers } of pending.values()) {
      while (markers.length) {
        const chunk = markers.splice(0, CONSOLE_PAGE_SIZE);
        const counts = await readFailureCounts(
          period,
          chunk.map((m) => m.pair),
          signal,
          () => (this.connectionWithheld = true)
        );
        if (signal.aborted) return;
        for (const { id, key } of chunk) {
          if (typeof counts[id] === 'number')
            this.markerCounts.set(key, counts[id]);
          else this.markerCounts.delete(key);
        }
        this.requestUpdate();
      }
    }
  }
  private change(key: string, value: string): void {
    if (key === 'range') this.range = value;
    else if (key === 'sort') this.sort = value;
    else {
      this.filters = { ...this.filters, [key]: value };
      if (!value) delete this.filters[key];
    }
    if (!this.embedded) replaceListFilters({ [key]: value });
    clearTimeout(this.debounce);
    if (key === 'q') this.debounce = window.setTimeout(() => this.load(), 200);
    else this.load();
  }
  private clear(): void {
    replaceListFilters(Object.fromEntries(filterKeys.map((k) => [k, null])));
    this.filters = {};
    this.load();
  }
  private href(row: ModelRow, extra: Record<string, string> = {}): string {
    if (row.ownership === 'Shared')
      return sharedResourceHref('ai_model', row.id);
    const back = location.pathname + location.search + location.hash;
    return (
      '/console/models/' +
      encodeURIComponent(row.id) +
      '?' +
      new URLSearchParams({ range: this.range, back, ...extra })
    );
  }
  private warm(row: ModelRow): () => void {
    return warmOnIntent({
      cache: this.session!.cache,
      allowed: () => this.can('view_ai_models') && row.ownership !== 'Shared',
      load: consoleRouteLoaders['ai-model-detail-view'],
      query: priceQuery(row.id),
      summary: (signal) => readPrice(row.id, signal),
    });
  }
  async openAdd(request?: FormRequest): Promise<void> {
    if (request && (request.id !== 'model.add' || request.signal.aborted))
      return;
    if (!this.can('create_ai_models')) {
      this.message =
        'You cannot add a model here. An account admin can review your access.';
      return;
    }
    this.launch = request?.signal;
    request?.signal.addEventListener(
      'abort',
      () => {
        if (this.launch === request.signal) this.close();
      },
      { once: true }
    );
    // A provider group, filtered result or partial page can omit the binding
    // that owns the default alias. Freeze the available routes at Add.
    const pager = this.pager;
    const complete =
      !this.providers &&
      !Object.keys(this.filters).length &&
      pager?.ready &&
      pager.countConfirmed &&
      pager.rows.length === pager.count?.total &&
      !pager.loading &&
      !pager.pageFailed &&
      !pager.hasMore;
    this.adding ??= {
      aliases: accountAliases(pager?.rows ?? []),
      source: complete
        ? undefined
        : modelSource({ gateway: 'enabled' }, this.range, 'name'),
    };
    await this.updateComplete;
    await this.renderRoot.querySelector<LitElement>('add-model')
      ?.updateComplete;
  }
  private close(): void {
    this.startingConnection = undefined;
    this.adding = undefined;
    this.editing = undefined;
    this.review?.controller.abort();
    this.review = undefined;
    this.replacement = '';
    this.launch = undefined;
    if (
      !this.embedded &&
      new URLSearchParams(location.search).get('dialog') === 'add'
    )
      replaceListFilters({ dialog: null });
    // Opened from Add or Find there is no trigger on this page: return to
    // the page's own Add a model, never to the document body.
    const target = this.origin?.isConnected
      ? this.origin
      : this.renderRoot.querySelector<HTMLElement>(
          'view-header sl-button[variant="primary"]'
        );
    this.origin = undefined;
    target?.focus({ preventScroll: true });
  }
  private async prepare(action: Action, rows: ModelRow[]): Promise<void> {
    if (
      this.busy ||
      !this.can(action === 'Delete' ? 'delete_ai_models' : 'edit_ai_models') ||
      !rows.length ||
      rows.some((r) => r.ownership !== 'Account')
    )
      return;
    this.replacement = '';
    this.review?.controller.abort();
    const review: Review = { action, rows, controller: new AbortController() };
    this.review = review;
    this.message = '';
    if (!destructive(action)) {
      // Shoelace needs a closed first render to move and trap focus.
      await this.updateComplete;
      if (this.review !== review) return;
      void this.renderRoot.querySelector('sl-dialog')?.show();
    }
    try {
      const impact: AIModelUsedByResponse[] = [];
      for (let i = 0; i < rows.length; i += 5) {
        if (this.review !== review) return;
        impact.push(
          ...(await Promise.all(
            rows
              .slice(i, i + 5)
              .map((r) =>
                changesDefault(action)
                  ? readDefaultFollowers(r.id, review.controller.signal)
                  : readModel<AIModelUsedByResponse>(
                      '/' + encodeURIComponent(r.id) + '/used-by',
                      review.controller.signal
                    )
              )
          ))
        );
      }
      const builtIn =
        action === 'Remove default'
          ? await readBuiltIn(rows[0].kind)
          : undefined;
      if (this.review !== review) return;
      const ready = { ...review, impact, builtIn };
      this.review = ready;
      if (destructive(action)) {
        const confirmed = await this.confirmRemoval(ready);
        if (this.review !== ready) return;
        if (confirmed) await this.apply();
        else this.close();
      }
    } catch {
      if (this.review?.controller === review.controller)
        this.review = {
          ...review,
          error: 'Could not check the affected models. Try again.',
        };
    }
  }
  private confirmRemoval(review: Review): Promise<boolean> {
    const remove = review.action === 'Remove credential';
    const label = remove
      ? 'Remove credential'
      : review.rows.length === 1
        ? 'Delete model'
        : 'Delete models';
    const content = document.createElement('div');
    content.style.overflowWrap = 'anywhere';
    render(this.renderImpact(review), content);
    return confirmDialog({
      title: label + '?',
      message: remove
        ? 'This model keeps its settings but loses its sign-in. Calls that need this credential will stop. Other models keep their sign-in.'
        : 'Disabled flows will lose their model. Deletion cannot be undone.',
      content,
      confirmLabel: label,
      variant: 'danger',
      consoleForm: true,
      returnFocusOnCancel: this.origin,
      signal: review.controller.signal,
    });
  }
  private async apply(): Promise<void> {
    const review = this.review;
    if (!review?.impact || this.busy) return;
    const { action, rows } = review;
    if (!this.can(action === 'Delete' ? 'delete_ai_models' : 'edit_ai_models'))
      return;
    const row = rows[0];
    const replacement = this.replacement.trim();
    if (action === 'Rotate credential' && !replacement) {
      this.review = { ...review, error: 'Enter a replacement key.' };
      return;
    }
    this.busy = true;
    let removed = 0;
    try {
      if (action === 'Edit model') {
        const model = await getAIModel(row.id);
        if (this.review === review) {
          this.review = undefined;
          this.editing = model;
        }
        return;
      }
      if (action === 'Delete') {
        for (const target of rows) {
          if (this.review !== review || !this.can('delete_ai_models')) return;
          await deleteAIModel(target.id);
          removed++;
          if (this.selection.isSelected(target.id))
            this.selection.toggle(target.id);
        }
        this.message =
          removed === 1 ? 'Model deleted.' : removed + ' models deleted.';
        // The bulk bar left with the selection, and its button with it.
        if (!this.selection.count) this.origin = undefined;
      } else if (action === 'Set default') {
        await updateAIModel(row.id, { is_default: true }, true);
        if (!(await getAIModel(row.id)).is_default) throw new Error();
        const affected = await readDefaultFollowers(
          row.id,
          review.controller.signal
        );
        if (this.review !== review) return;
        this.message =
          row.name +
          ' is the default. ' +
          affected.flows.length +
          ' visible flows follow it.';
      } else if (action === 'Remove default') {
        const { message, undo } = await removeDefault(row);
        if (this.review !== review) return;
        this.message = message;
        this.removed = undo ? { row, message } : undefined;
      } else {
        const before =
          action === 'Rotate credential' ? await getAIModel(row.id) : undefined;
        if (this.review !== review) return;
        if (action === 'Remove credential') {
          const response = await fetchWithAuth(
            modelsPath + '/' + encodeURIComponent(row.id) + '/credentials',
            { method: 'DELETE' }
          );
          if (!response.ok) throw new Error();
        } else await updateAIModel(row.id, { api_key: replacement }, true);
        if (this.review !== review) return;
        const saved = await getAIModel(row.id);
        if (this.review !== review) return;
        if (
          action === 'Remove credential'
            ? saved.has_api_key !== false || !!saved.credentials_secret_id
            : !saved.has_api_key ||
              !saved.credentials_secret_id ||
              saved.credentials_secret_id === before?.credentials_secret_id
        )
          throw new Error();
        this.message =
          action === 'Remove credential'
            ? 'Credential removed from ' + row.name + '.'
            : 'Replacement saved for ' +
              row.name +
              '. Connection not yet verified.';
      }
      if (this.review === review) this.close();
    } catch (error) {
      if (this.review === review)
        this.review = {
          ...review,
          rows: rows.slice(removed),
          impact: review.impact.slice(removed),
          error:
            (removed ? removed + ' deleted. ' : '') +
            (error instanceof ModelInUseError
              ? 'An enabled flow still uses this model. Change its model before deleting.'
              : 'Could not confirm the change. Check the current state and try again.'),
        };
    } finally {
      this.busy = false;
      if (action !== 'Edit model') this.changed();
    }
  }
  private changed(): void {
    this.refresh();
    if (this.embedded)
      this.dispatchEvent(
        new CustomEvent('model-directory-change', {
          bubbles: true,
          composed: true,
        })
      );
  }
  private async undoRemoval(row: ModelRow): Promise<void> {
    if (this.busy || !this.can('edit_ai_models')) return;
    this.busy = true;
    try {
      this.message = await restoreDefault(row);
    } catch {
      this.message = `Could not confirm that ${row.name} is the default again. Check the current state and try again.`;
    } finally {
      this.busy = false;
    }
    if (!this.isConnected) return;
    this.changed();
    // Undo is gone from the message. Keep the keyboard where it was.
    await this.updateComplete;
    this.renderRoot.querySelector<HTMLElement>('.message')?.focus();
  }
  private renderImpact({ action, rows, impact }: Review): unknown {
    const credential =
      action === 'Remove credential' || action === 'Rotate credential';
    return html`${rows.map(
      (row, i) =>
        html`<p>
            <strong>${row.name}</strong> · ${row.alias || row.identifier}
          </p>
          ${
            impact
              ? html`<p>
                  ${changesDefault(action) ? defaultFollowers(row.kind, impact[i]) : html`Visible flows and agents · ${[...impact[i].flows, ...impact[i].agents].map((f) => f.name).join(', ') || 'None listed'}${impact[i].truncated ? ' · More may be affected' : ''}`}
                </p>`
              : nothing
          }`
    )}
    ${
      impact && rows.length === 1
        ? html` ${
            credential
              ? html`<p>Model ID · ${rows[0].id}</p>
                  ${impact[0].shared_credential_models?.length ? html`<p>Other models that keep this sign-in · ${impact[0].shared_credential_models.map((m) => m.name).join(', ')}</p>` : nothing}`
              : nothing
          }
          ${action === 'Remove default' ? nothing : modelAccess(rows[0].alias || rows[0].identifier, !!rows[0].alias && !destructive(action))}`
        : nothing
    }`;
  }
  private renderReview(review: Review): unknown {
    const { action, rows, impact } = review;
    if (destructive(action)) {
      if (review.error)
        return html`<p role="alert">
          ${review.error}
          <sl-button size="small" @click=${() => this.prepare(action, rows)}
            >Try again</sl-button
          >
          <sl-button size="small" @click=${() => this.close()}
            >Cancel</sl-button
          >
        </p>`;
      return !impact || this.busy
        ? html`<p role="status">
            ${this.busy ? 'Saving…' : 'Checking affected models…'}
          </p>`
        : nothing;
    }
    return html`<sl-dialog
      class="console-form"
      label=${action}
      @sl-request-close=${(e: Event) => {
        if (this.busy) e.preventDefault();
        else this.close();
      }}
    >
      ${this.renderImpact(review)}
      ${!impact && !review.error ? html`<p class="sketch" aria-label="Checking consumers"></p>` : nothing}
      ${
        action === 'Rotate credential'
          ? html`<p>
                Only this model will use the replacement sign-in. Other models
                keep their own sign-in.
              </p>
              <sl-input
                autofocus
                label="Replacement API key"
                type="password"
                autocomplete="new-password"
                @sl-input=${(e: Event) => (this.replacement = (e.target as HTMLInputElement).value)}
              ></sl-input>`
          : nothing
      }
      ${action === 'Set default' ? html`<p>Flows that follow the account default will use ${rows[0].name} on their next run. Pinned flows keep their model.</p>` : nothing}
      ${action === 'Remove default' && review.builtIn ? html`<p>${afterRemoval(rows[0].kind, review.builtIn)}</p>` : nothing}
      ${review.error ? html`<p role="alert">${review.error}</p>` : nothing}
      <sl-button
        slot="footer"
        ?disabled=${this.busy}
        @click=${() => this.close()}
        >Cancel</sl-button
      >
      <sl-button
        slot="footer"
        variant="primary"
        ?disabled=${this.busy || (!impact && !review.error)}
        @click=${() => (impact ? this.apply() : this.prepare(action, rows))}
        >${this.busy ? 'Checking…' : !impact && review.error ? 'Try again' : action}</sl-button
      >
    </sl-dialog>`;
  }
  /** Other rows keep the checkbox's room, so every name starts in one line. */
  private selector(row: ModelRow): unknown {
    if (!this.selects) return undefined;
    const size =
      'display:inline-flex;flex:none;align-items:center;width:2rem;min-height:var(--hit)';
    if (row.ownership !== 'Account') return html`<span style=${size}></span>`;
    // The whole square takes the pointer; the checkbox stops its own clicks.
    return html`<span
      style=${size + ';cursor:pointer'}
      @click=${(event: MouseEvent) => {
        if (!this.busy) this.selection.toggle(row.id, event.shiftKey);
      }}
      ><list-select-checkbox
        item-id=${row.id}
        label=${'Select ' + row.name}
        ?checked=${this.selection.isSelected(row.id)}
        ?disabled=${this.busy}
        @selection-toggle=${this.selection.handleToggleEvent}
      ></list-select-checkbox
    ></span>`;
  }
  private bulkBar(): unknown {
    return html`<list-bulk-bar
      slot="bulk"
      docked
      label="Model bulk actions"
      select-all-label=${`Select loaded (${this.selection.order.length})`}
      .count=${this.selection.count}
      .total=${this.selection.order.length}
      .actions=${[
        {
          id: 'delete',
          label: `Review deletion (${this.selection.count})`,
          variant: 'danger',
        },
      ]}
      @bulk-action=${() => {
        this.origin = focused();
        void this.prepare('Delete', this.selection.selectedItems);
      }}
      @selection-select-all=${() => this.selection.toggleAll(true)}
      @selection-clear=${() => this.selection.clear()}
    ></list-bulk-bar>`;
  }
  private actions(row: ModelRow): unknown {
    const own = row.ownership === 'Account';
    const edit = own && this.can('edit_ai_models');
    const remove = edit && row.configured > 0;
    const rotate = remove && row.rotatable;
    const canDelete = own && this.can('delete_ai_models');
    const repair = row.credentials === 'Repair';
    const button = (action: Action) =>
      html`<sl-button
        size="small"
        variant=${destructive(action) ? 'danger' : 'default'}
        outline
        ?loading=${this.review?.action === action && this.review.rows.includes(row) && !this.review.impact && !this.review.error}
        @click=${(e: Event) => {
          this.origin = e.currentTarget as HTMLElement;
          void this.prepare(action, [row]);
        }}
        >${action === 'Delete' ? 'Delete model' : action}</sl-button
      >`;
    const alerts =
      row.failures || row.unpriced || repair
        ? html`<a href=${this.href(row, { tab: 'usage' })}>Review alerts</a>`
        : nothing;
    return html` ${
        repair
          ? html`<div>
              <strong>Sign-in failed.</strong>
              ${
                !edit
                  ? 'Ask an account admin to check this model’s sign-in.'
                  : rotate
                    ? 'Rotate the credential to replace the API key for this model only.'
                    : 'Check the sign-in settings in Edit model.'
              }
            </div>`
          : nothing
      }
      <div>
        ${row.alias || row.identifier} · ${row.ownership} ·
        ${row.kind === 'tts' ? 'Text to speech' : row.kind === 'stt' ? 'Speech to text' : 'Inference'}
        · ${row.alias ? 'Gateway enabled' : 'Gateway off'}
        ${repair ? nothing : ' · Sign-in ' + row.credentials.toLowerCase()}
      </div>
      ${
        row.requests != null
          ? html`<div>
                ${row.failures ? html`<strong>${row.failures.toLocaleString()} of ${row.requests.toLocaleString()} ${row.requests === 1 ? 'request' : 'requests'} failed in the selected period</strong>` : html`${number(row.requests)} ${row.requests === 1 ? 'request' : 'requests'} · 0 failed`}
                · ${number(row.unpriced)} unpriced · ${number(row.sessions)}
                active ${row.sessions === 1 ? 'session' : 'sessions'}
              </div>
              ${
                row.last_request || row.last_failure
                  ? html`<div
                      style="color:var(--console-meta-color);font-size:var(--console-text-meta)"
                    >
                      ${row.last_request ? 'Last request ' + formatLocalDateTime(row.last_request) : ''}
                      ${row.last_request && row.last_failure ? ' · ' : ''}
                      ${row.last_failure ? 'Last failure ' + formatLocalDateTime(row.last_failure) : ''}
                    </div>`
                  : nothing
              }`
          : nothing
      }
      <div
        style="display:flex;flex-wrap:wrap;gap:var(--sl-spacing-small);align-items:center;margin-top:var(--sl-spacing-small)"
      >
        ${alerts} ${repair && rotate ? button('Rotate credential') : nothing}
        <a href=${this.href(row)}>Open model</a>
        ${edit && this.prices ? html`<a href=${this.href(row, { pricing: 'edit' })}>Edit price</a>` : nothing}
        ${edit ? button('Edit model') : nothing}
        ${edit ? button(row.default ? 'Remove default' : 'Set default') : nothing}
        ${
          row.reusable && this.can('create_ai_models')
            ? html`<sl-button
                size="small"
                @click=${(e: Event) => {
                  this.origin = e.currentTarget as HTMLElement;
                  this.startingConnection = row;
                  void this.openAdd();
                }}
                >Refresh catalog</sl-button
              >`
            : nothing
        }
        ${!repair && rotate ? button('Rotate credential') : nothing}
      </div>
      ${this.dismissChoices(row)}
      ${
        remove || canDelete
          ? html`<details
              style="margin-top:var(--sl-spacing-large);border-top:1px solid var(--console-hairline)"
            >
              <summary style="cursor:pointer;line-height:var(--hit)">
                Removal options
              </summary>
              ${
                remove
                  ? html`<div style="margin-block:var(--sl-spacing-small)">
                      <div>Keep the model and disconnect its sign-in.</div>
                      ${button('Remove credential')}
                    </div>`
                  : nothing
              }
              ${
                canDelete
                  ? html`<div style="margin-block:var(--sl-spacing-small)">
                      <div>Permanently delete the model from this account.</div>
                      ${button('Delete')}
                    </div>`
                  : nothing
              }
            </details>`
          : nothing
      }`;
  }
  private wrappingFact(value: string): unknown {
    return html`<span style="white-space:normal;overflow-wrap:anywhere"
      >${value}</span
    >`;
  }
  private row(row: ModelRow, rows: readonly ModelRow[] = []): ConsoleRow {
    const marker = this.marker(row);
    const count = marker && this.markerCounts.get(marker.key);
    const known = this.failureState(row);
    const failure = known && withFailuresSinceMarker(known, count);
    // The names are here and the period's figures are still being read.
    const pending = !!this.pager?.partial && row.ownership !== 'Shared';
    const waiting = this.pager?.pageFailed ? '–' : pendingCell();
    const status = pending
      ? ''
      : row.health === 'Failing'
        ? failure?.marked
          ? 'Acknowledged'
          : 'Failing'
        : row.health !== 'Acknowledged' &&
            (this.providers ? row.unpriced > 0 : withoutPrice(row))
          ? 'Unpriced'
          : row.health;
    const chip =
      status === 'Healthy'
        ? html`<sl-badge class="chip" pill variant="success">Healthy</sl-badge>`
        : status === 'Failing'
          ? html`<sl-badge class="chip" pill variant="danger"
              >Failing</sl-badge
            >`
          : status === 'Unpriced'
            ? html`<sl-badge class="chip" pill variant="warning"
                >Unpriced</sl-badge
              >`
            : status
              ? html`<sl-badge class="chip" pill variant="neutral"
                  >${status}</sl-badge
                >`
              : waiting;
    if (this.providers) {
      const params = new URLSearchParams({
        ...this.filters,
        connection: row.connection,
        range: this.range,
      });
      const signIn = signInFact(row);
      const source = priceLabels[row.price] ?? 'Unknown';
      return {
        id: row.id,
        name: providerName(row, rows),
        href: '/console/models?' + params,
        facts: [
          chip,
          formatCount(row.models),
          this.wrappingFact(signIn),
          this.wrappingFact(source),
        ],
        detailFacts: false,
        actions: html`<div style="display:var(--provider-details,block)">
            <div>Sign-in · ${signIn}</div>
            <div>Price source · ${source}</div>
          </div>
          <p>
            ${row.route ? row.route + ' · ' : ''}${row.ownership} ·
            ${row.failures} failing · ${row.unpriced} unpriced.
            ${row.quote ? 'Catalog prices can be refreshed.' : ''} Each model
            has its own sign-in settings.
          </p>
          ${row.verified ? 'Last successful request ' + formatLocalDateTime(row.verified) : ''}
          ${row.last_failure ? 'Last failure ' + formatLocalDateTime(row.last_failure) : ''}
          <model-directory
            nested
            @model-directory-change=${() => this.refresh()}
            @cost-withheld=${() => (this.connectionWithheld = true)}
            .parentCost=${this.costAccess}
            .parentRefresh=${this.refreshRevision}
            .parentActivity=${this.activityRevision}
            .connection=${row.connection}
            .period=${this.range}
            .initialFilters=${this.filters}
          ></model-directory>`,
      };
    }
    const facts: Record<string, string> = {
      provider: row.provider,
      tokens: number(row.tokens),
      cost: this.costLabel(row),
    };
    const actions = this.actions(row);
    const name =
      row.name + (row.ownership !== 'Account' ? ' · ' + row.ownership : '');
    // The link's own name states the default, so the chip is not read twice.
    const label = row.default ? name + ' · Default' : undefined;
    const mark = row.default
      ? html`<sl-badge class="chip" variant="success" pill aria-hidden="true"
          >Default</sl-badge
        >`
      : undefined;
    const select = this.selector(row);
    const warm = this.warm(row);
    const href = this.href(row);
    const price = priceLabels[row.price] || 'Unknown';
    const since =
      marker && count
        ? html`<span data-testid="since-marker" style="display:block">
            ${number(count)} failed
            ${markerSinceLabel(marker.state.dismissal?.reason)}
          </span>`
        : failure?.marked
          ? html`<span data-testid="dismissed" style="display:block"
              >${failure.markerLabel}</span
            >`
          : nothing;
    return {
      id: row.id,
      name,
      label,
      select,
      mark,
      href,
      warm,
      annotation: since,
      facts: [
        chip,
        this.wrappingFact(price),
        ...this.columns.map((key) =>
          (key !== 'provider' && pending) || (key === 'cost' && this.costWaits)
            ? waiting
            : key === 'cost'
              ? this.costFact(row)
              : this.wrappingFact(facts[key])
        ),
      ],
      detailFacts: false,
      actions: html`<div style="display:var(--model-details,block)">
          ${this.columns.map((key) => html`<div>${key[0].toUpperCase() + key.slice(1)} · ${(key !== 'provider' && pending) || (key === 'cost' && this.costWaits) ? waiting : facts[key]}</div>`)}
        </div>
        ${actions}`,
      content:
        this.cards && !this.embedded
          ? html`<div
              style="padding:var(--sl-spacing-medium);line-height:1.75;overflow-wrap:anywhere"
            >
              <span style="display:inline-flex;vertical-align:middle"
                >${select}</span
              ><a
                style="display:inline-flex;align-items:center;min-height:var(--hit)"
                href=${href}
                aria-label=${label ?? nothing}
                @pointerenter=${warm}
                @focus=${warm}
                >${name}</a
              >
              ${mark} ${chip} ${since}
              <div>
                ${price} · ${row.provider} ·
                ${pending ? waiting : html`${number(row.tokens)} tokens · ${this.costWaits ? waiting : this.costLabel(row, true)}`}
              </div>
              <details class="details">
                <summary style="cursor:pointer;line-height:var(--hit)">
                  Details and actions
                </summary>
                ${actions}
              </details>
            </div>`
          : undefined,
    };
  }
  private picker(
    key: string,
    label: string,
    values: string[],
    labels = values
  ): unknown {
    const value = key === 'range' ? this.range : this.filters[key] || '';
    return html`<select
      aria-label=${label}
      @change=${(e: Event) => this.change(key, (e.target as HTMLSelectElement).value)}
    >
      ${key !== 'range' ? html`<option value="" ?selected=${!value}>${label}</option>` : nothing}
      ${values.map((v, i) => html`<option value=${v} ?selected=${v === value}>${labels[i]}</option>`)}
    </select>`;
  }
  private additionalFilters(count?: ModelCount): unknown {
    return html`
      ${this.providers ? this.picker('credential', 'All sign-ins', ['Stored', 'Missing', 'Repair', 'Ambient', 'Managed']) : this.picker('provider', 'All providers', count?.providers || [])}
      ${this.picker('range', 'Usage period', controls, names)}
      ${
        // Models count this in the figures below, where the count filters.
        this.providers
          ? html`<button
              aria-pressed=${String(!!this.filters.unpriced)}
              @click=${() => this.change('unpriced', this.filters.unpriced ? '' : 'true')}
            >
              Without a price${count ? ' · ' + count.unpriced : ''}
            </button>`
          : nothing
      }
    `;
  }
  private options(): unknown {
    return html`<details
      class="wide"
      @keydown=${(e: KeyboardEvent) => {
        if (e.key === 'Escape')
          (e.currentTarget as HTMLDetailsElement).open = false;
      }}
    >
      <summary>More</summary>
      <div class="tools">
        ${
          !this.providers
            ? html`
                ${this.picker('gateway', 'All gateways', ['enabled', 'disabled'], ['Enabled', 'Disabled'])}
                <button
                  aria-pressed=${String(!!this.filters.default_only)}
                  @click=${() => this.change('default_only', this.filters.default_only ? '' : 'true')}
                >
                  Default
                </button>
                <button
                  @click=${() => {
                    this.cards = !this.cards;
                    saveViewMode(viewKey, this.cards ? 'cards' : 'list');
                  }}
                >
                  ${this.cards ? 'List view' : 'Cards view'}
                </button>
                <button @click=${() => (this.dense = !this.dense)}>
                  ${this.dense ? 'Comfortable rows' : 'Compact rows'}
                </button>
                <fieldset class="columns" ?disabled=${this.cards}>
                  <legend>Columns</legend>
                  ${(
                    [
                      ['provider', 'Provider'],
                      ['tokens', 'Tokens'],
                      ['cost', 'Cost'],
                    ] as const
                  ).map(
                    ([c, label]) =>
                      html`<label
                        ><input
                          type="checkbox"
                          .checked=${this.columns.includes(c)}
                          @change=${() => {
                            this.columns = this.columns.includes(c)
                              ? this.columns.filter((v) => v !== c)
                              : [...this.columns, c];
                          }}
                        />${label}</label
                      >`
                  )}
                </fieldset>
              `
            : html`<a href="/console/settings/account/subscriptions"
                >Subscriptions</a
              >`
        }
        <button @click=${() => this.refresh()}>Refresh</button>
      </div>
    </details>`;
  }
  /** The account's models at a glance. The two that need work filter to it. */
  private figures(count: ModelCount): unknown {
    const filter = (key: string, value: string, n: number, words: string) =>
      n || this.filters[key]
        ? html`<button
            aria-pressed=${String(this.filters[key] === value)}
            @click=${() => this.change(key, this.filters[key] === value ? '' : value)}
          >
            <b>${n.toLocaleString()}</b> ${words}
          </button>`
        : html`<span><b>0</b> ${words}</span>`;
    return html`<div class="figures" role="group" aria-label="Model figures">
      <span><b>${count.total.toLocaleString()}</b> configured</span>
      ${filter('health', 'Failing', count.health.Failing || 0, 'failing')}
      ${
        count.health.Acknowledged || this.filters.health === 'Acknowledged'
          ? filter(
              'health',
              'Acknowledged',
              count.health.Acknowledged || 0,
              'acknowledged'
            )
          : nothing
      }
      ${filter('unpriced', 'true', count.unpriced, 'without a price')}
      ${
        count.unpriced_use
          ? html`<a href="/console/spend/pricing?show=missing" data-unpriced-use
              ><b>${count.unpriced_use.toLocaleString()}</b> had requests
              without a price</a
            >`
          : nothing
      }
      <span><b>${number(count.requests)}</b> requests</span>
      <span
        ><b
          >${this.costWaits ? pendingCell() : this.costLabel(count, true)}</b
        ></span
      >
    </div>`;
  }
  /** The figures' words and room while they are counted, so nothing moves. */
  private pendingFigures(): unknown {
    if (this.providers || !this.pager || this.pager.countFailed) return nothing;
    return html`<div class="figures" aria-hidden="true">
      ${['configured', 'failing', 'without a price', 'requests', ''].map(
        (words) => html`<span>${pendingCell()} ${words}</span>`
      )}
    </div>`;
  }
  /** The cost of a row. An amount that is not the whole cost says why. */
  private costFact(row: ModelRow): unknown {
    const label = this.costLabel(row);
    if (label === 'Unknown')
      return html`<explained-value
        value="–"
        reason="No cost is known. No request had a price, or the usage is not yours to see."
      ></explained-value>`;
    if (label.endsWith('+'))
      return html`<explained-value
        value=${label}
        reason="Some requests had no price, so the cost is at least this much."
      ></explained-value>`;
    if (label === COVERED)
      return html`<explained-value
        style="white-space:normal"
        value=${label}
        reason="A subscription paid for this use, so it has no cost of its own."
      ></explained-value>`;
    if (label === NOT_SHOWN)
      return html`<a
        href=${'/console/spend?' + new URLSearchParams({ range: this.range, ...(row.alias ? { model: row.alias } : {}) })}
        title="Too many requests to check here whether a subscription paid for them. Open Spend."
        >${label}</a
      >`;
    if (withoutPrice(row) && label === formatUsd(0))
      return html`<explained-value
        value=${label}
        reason="No price is set. The requests were recorded at $0."
      ></explained-value>`;
    return this.wrappingFact(label);
  }
  private toolbar(count?: ModelCount): unknown {
    const set = [
      'health',
      'provider',
      'credential',
      'gateway',
      'default_only',
      // Models show this one as a figure outside the filters.
      ...(this.providers ? ['unpriced'] : []),
    ];
    return html`<div class="bar filters page-bar">
        <input
          type="search"
          maxlength="256"
          placeholder=${this.providers ? 'Search providers' : 'Search models'}
          aria-label=${this.providers ? 'Search providers' : 'Search models'}
          .value=${this.filters.q || ''}
          @input=${(e: Event) => this.change('q', (e.target as HTMLInputElement).value)}
        />
        <page-filters
          .active=${set.filter((key) => this.filters[key]).length}
          .sorts=${sortChoices(this.listColumns())}
          .sort=${this.sort}
          @sort-change=${(e: CustomEvent<string>) => this.change('sort', e.detail)}
        >
          ${this.picker('health', 'All states', ['Healthy', 'Failing', 'Acknowledged', 'Pending', 'Unknown'])}
          ${this.additionalFilters(count)}
          ${this.embedded ? nothing : pinControl(this.providers ? 'providers' : 'models', { ...this.filters, q: undefined, range: this.range, sort: this.sort })}
          ${this.options()}
        </page-filters>
        <span class="count" role="status" ?data-skeleton-count=${!count}
          >${count ? count.matched.toLocaleString() + ' of ' + count.total.toLocaleString() + ' ' + (this.providers ? 'providers' : 'models') : ''}</span
        >
      </div>
      ${this.selects ? html`<list-bar-swap ?selecting=${this.selection.count > 0}>${this.summaryBar(count)}${this.bulkBar()}</list-bar-swap>` : this.summaryBar(count)}`;
  }
  private summaryBar(count?: ModelCount): unknown {
    return html`<div class="bar secondary page-bar">
      ${Object.keys(this.filters).length ? html`<button @click=${this.clear}>Clear filters</button>` : nothing}
      ${
        !count
          ? this.pendingFigures()
          : this.providers
            ? html`<span class="count"
                >${count.health.Failing || 0} failing ·
                ${number(count.requests)} requests ·
                ${this.costWaits ? pendingCell() : this.costLabel(count, true)}</span
              >`
            : this.figures(count)
      }
    </div>`;
  }
  private listColumns(): {
    label: string;
    sort: string | undefined;
    numeric: boolean;
  }[] {
    const labels = this.providers
      ? ['Provider', 'Health', 'Models', 'Sign-in', 'Price source']
      : [
          'Model',
          'Health',
          'Price',
          ...this.columns.map((v) => v[0].toUpperCase() + v.slice(1)),
        ];
    const sorts = this.providers
      ? ['name', 'health', 'models', 'credentials', 'price']
      : ['name', 'health', 'price', ...this.columns];
    return labels.map((label, i) => ({
      label,
      sort:
        sorts[i] === 'cost' && this.costAccess !== 'allowed'
          ? undefined
          : sorts[i],
      numeric: ['Cost', 'Tokens', 'Models'].includes(label),
    }));
  }
  render(): unknown {
    if (!this.can('view_ai_models') || !this.pager)
      return html`<p>
        You cannot view models here. <a href="/console">Go Home</a>
      </p>`;
    const pager = this.pager;
    if (pager.ready || pager.pageFailed) this.held = undefined;
    const held = this.held;
    const count = (pager.count ?? held?.count) as ModelCount | undefined;
    const showCost = this.costAccess === 'allowed';
    const hideOrder = this.byCost && !showCost;
    const label = this.providers ? 'Providers' : 'Models';
    const back = !this.embedded && returnToCase();
    const empty = pager.ready && !pager.rows.length && count?.total === 0;
    const partial =
      !this.providers &&
      !pager.partial &&
      pager.rows.some(
        (row) => row.ownership !== 'Shared' && row.requests === null
      );
    const saved = () => {
      this.editing = undefined;
      this.dispatchEvent(
        new CustomEvent('model-directory-change', {
          bubbles: true,
          composed: true,
        })
      );
      this.refresh();
    };
    return html`${
      this.embedded
        ? nothing
        : html`<view-header
            .headerText=${label}
            .crumbs=${back ? [{ label: 'Case', href: back }] : []}
            .description=${this.providers ? 'Which connections work, without showing stored keys.' : 'Which models have a price and a working connection.'}
          >
            ${
              this.can('create_ai_models')
                ? html`<sl-button
                    size="small"
                    variant="primary"
                    slot="main-column"
                    @click=${(e: Event) => {
                      this.origin = e.currentTarget as HTMLElement;
                      void this.openAdd();
                    }}
                    >Add a model</sl-button
                  >`
                : nothing
            }
            <nav slot="tabs" class="page-tabs" aria-label="Page tabs">
              <a
                aria-current=${this.providers ? nothing : 'page'}
                href=${'/console/models?range=' + this.range}
                >Models</a
              >
              <a
                aria-current=${this.providers ? 'page' : nothing}
                href=${'/console/models/providers?range=' + this.range}
                >Providers</a
              >
            </nav></view-header
          >`
    }
    ${this.embedded ? nothing : html`<allowance-notice></allowance-notice>`}
    ${!this.embedded && !empty ? this.toolbar(count) : nothing}
    ${
      this.message
        ? html`<p role="status" class="message" tabindex="-1">
            ${this.message}
            ${this.removed?.message === this.message ? html`<sl-button size="small" ?disabled=${this.busy} @click=${() => this.undoRemoval(this.removed!.row)}>Undo</sl-button>` : nothing}
          </p>`
        : nothing
    }
    ${
      pager.pageFailed || pager.countFailed || partial
        ? html`<p role="alert">
            Could not load
            ${partial ? 'usage' : pager.pageFailed ? label.toLowerCase() : 'counts'}.
            ${pager.staleSince ? 'Showing results from ' + formatLocalDateTime(new Date(pager.staleSince).toISOString()) + '.' : ''}
            <sl-button size="small" @click=${() => this.load()}
              >Retry</sl-button
            >
          </p>`
        : nothing
    }
    ${
      empty
        ? html`<p>
            ${this.can('create_ai_models') ? (this.providers ? 'Add a model to connect its provider.' : 'Add a model to route and price model calls.') : 'You cannot add a model here. An account admin can review your access.'}
          </p>`
        : pager.ready && !pager.rows.length
          ? html`<p>
              No matching ${label.toLowerCase()}.
              ${!this.embedded ? html`<button @click=${this.clear}>Clear filters</button>` : nothing}
            </p>`
          : keyed(
              pager,
              html`<console-windowed-list
                records
                class=${held ? 'held' : ''}
                aria-busy=${String(!!held)}
                ?compact=${this.dense}
                .columns=${!this.providers && this.cards && !this.embedded ? [] : this.listColumns()}
                .label=${label}
                .rows=${hideOrder ? [] : (held?.rows ?? pager.rows)}
                .present=${(r: ModelRow) => this.row(r, held?.rows ?? pager.rows)}
                .loading=${((!pager.ready && !held) || hideOrder) && !pager.pageFailed && !pager.countFailed}
                .fetching=${pager.loading}
                .more=${pager.hasMore}
                .sort=${this.sort}
                .count=${count}
                @sort-change=${(e: CustomEvent<string>) => this.change('sort', e.detail)}
                @load-more=${() => this.loadRows(true)}
              ></console-windowed-list>`
            )
    }
    ${
      this.adding
        ? html`<add-model
            open
            .startingConnection=${this.startingConnection}
            .takenGatewayAliases=${this.adding.aliases}
            .aliasSource=${this.adding.source}
            @close-modal=${() => this.close()}
            @model-created=${saved}
          ></add-model>`
        : nothing
    }
    ${this.editing ? html`<add-ai-model-modal open model-only .model=${this.editing} @close-modal=${() => this.close()} @model-updated=${saved}></add-ai-model-modal>` : nothing}
    ${this.review ? this.renderReview(this.review) : nothing}`;
  }
  static styles = [
    unsafeCSS(consoleStyles),
    consoleDialogStyles,
    modelStyles,
    css`
      fieldset.columns {
        display: inline-flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
        border: 0;
        margin: 0;
        padding: 0;
      }
      fieldset.columns legend {
        float: left;
        padding: 0;
        margin-inline-end: var(--sl-spacing-x-small);
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      fieldset.columns[disabled] {
        opacity: 0.6;
      }
      :host {
        container-type: inline-size;
      }
      /* Rows of the earlier selection, until the new one is read. */
      .held {
        opacity: 0.55;
      }
      console-windowed-list {
        --model-details: block;
        --provider-details: block;
        --sl-input-height-small: var(--hit);
        --console-list-height: calc(100dvh - 21rem);
      }
      /* The list renders details in its own shadow root. Match its column
         collapse and keep the sign-in and source pair in compact panes. */
      @media (min-width: 1200px) {
        @container (width > 620px) {
          console-windowed-list {
            --model-details: none;
          }
        }
        @container (min-width: 60rem) {
          console-windowed-list {
            --provider-details: none;
          }
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        .console-form::part(close-button__base) {
          min-height: 44px;
          min-width: 44px;
        }
      }
      :host([nested]) console-windowed-list {
        --console-list-height: 40dvh;
      }
      .filters select {
        width: 8rem;
      }
      .filters > .count {
        min-width: 9rem;
        text-align: right;
        min-height: 20px;
      }
      .bar.secondary {
        min-height: 1rem;
        margin-block: var(--sl-spacing-small);
      }
      .figures {
        min-height: var(--page-control);
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-2x-small) var(--sl-spacing-large);
        color: var(--console-meta-color);
      }
      /* "failing" becomes a button when there is something to open. */
      @media (max-width: 767px), (pointer: coarse) {
        .figures[aria-hidden] > :nth-child(2) {
          min-height: 44px;
          align-content: center;
        }
      }
      .figures b {
        color: var(--console-body-color, var(--sl-color-neutral-900));
        font-variant-numeric: tabular-nums;
      }
      /* The swap stacks both bars in one cell, so it owns the gap below. */
      list-bar-swap {
        margin-bottom: var(--sl-spacing-small);
      }
      list-bar-swap .bar.secondary {
        margin-block: 0;
      }
      .message:focus {
        outline: none;
      }
      .tools input[type='checkbox'] {
        width: auto;
        height: auto;
      }
      .tools label {
        gap: var(--sl-spacing-2x-small);
      }
      .bar select {
        max-width: 14rem;
      }
      .bar [aria-pressed='true'] {
        background: var(--sl-color-primary-50);
        color: var(--sl-color-primary-700);
        border-color: var(--console-action);
      }
      .bar summary,
      .tools label {
        min-height: var(--target);
        display: flex;
        align-items: center;
        cursor: pointer;
      }
      .bar summary::after {
        content: '⌄';
        margin-left: var(--sl-spacing-small);
      }
      .bar details[open] {
        flex-basis: 100%;
      }
      @media (max-width: 767px) {
        /* The figures already take this height. Keep the action in words. */
        list-bulk-bar {
          --bulk-bar-wrap: wrap;
          --bulk-actions-basis: 12rem;
        }
        .bar {
          margin-block: var(--sl-spacing-small);
        }
        .filters > input {
          flex: 1 1 8rem;
        }
        .filters > .count {
          order: 2;
          min-width: 0;
          margin-inline-start: 0;
        }
        console-windowed-list {
          --console-narrow-sort: none;
        }
        /* Three lines, as when the counts are read. */
        .figures {
          min-height: 86px;
        }
        .bar.secondary {
          min-height: 40px;
          align-items: flex-start;
        }
        .bar .count {
          margin-left: 0;
        }
        console-windowed-list {
          --console-list-height: 55dvh;
        }
      }
    `,
    pageFrameStyles,
  ];
}
