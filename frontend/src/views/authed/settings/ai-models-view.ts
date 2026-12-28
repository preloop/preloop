import { ActivityRefresh } from '../../../utils/activity-refresh';
import {
  focusFormTitle,
  type FormRequest,
} from '../../../services/console-form';
import {
  currentConsoleSession,
  consoleSessionReady,
  consoleSessionResolving,
} from '../../../console-session';
import { ModelDirectory } from '../model-providers';
import { reviewDefaultRemoval } from '../default-model';
import '../model-providers';
import {
  isNewConsole,
  subscribeConsolePreferences,
} from '../../../utils/console-preferences';
import { replaceListFilters } from '../../../utils/list-filter-url';
import { consoleHref } from '../../../console-route-aliases';
import {
  modelFailureShareText,
  modelHealthLabel,
  modelHealthVariant,
  type ModelHealthLabel,
  type ModelHealthVariant,
} from '../../../utils/model-health';
import { ConsoleStatus } from '../../../controllers/console-status';
import { tableScrollStyles } from '../../../styles/table-scroll';
import {
  canReadModelSpend,
  knownModelSpend,
  modelSpendRefused,
  renderModelSpend,
  withoutModelSpend,
} from '../../../utils/model-spend';
import '@shoelace-style/shoelace/dist/components/tooltip/tooltip.js';
import { EditPermissions } from '../../../controllers/edit-permissions';
import { LitElement, html, css, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { when } from 'lit/directives/when.js';
import { repeat } from 'lit/directives/repeat.js';
import {
  ApiError,
  onApiCachesInvalidated,
  getAIModels,
  getAIModelsFailureCounts,
  getAIModelsOverview,
  getAttentionDismissals,
  dismissAttentionItem,
  restoreAttentionItem,
  updateAIModel,
  deleteAIModel,
  ModelInUseError,
  DISMISSALS_UNSUPPORTED,
  type AttentionDismissal,
} from '../../../api';
import type { AIModel, AIModelOverviewItem } from '../../../types';
import {
  getConsoleSnapshotScope,
  LEGACY_MODEL_USAGE_KEY,
  MODEL_CATALOGUE_KEY,
  MODEL_USAGE_KEY,
  readConsoleSnapshot,
  readMigratedSnapshot,
  removeConsoleSnapshot,
  removeModelSnapshots,
  writeConsoleSnapshot,
  type ConsoleSnapshotScope,
} from '../../../utils/console-snapshot';

import {
  disabledSentence,
  refusalSentence,
} from '../../../utils/model-consumers';

import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import '../../../components/add-ai-model-modal';
import {
  sharedFrom,
  sharedFromBadge,
  sharedResourceHref,
} from '../hierarchy/shared-badge';
import { unpricedBadge } from '../../../components/unpriced-badge';
import '../../../components/list-toolbar';
import {
  ListTable,
  dataTableStyles,
  listTableStyles,
  type ListColumn,
} from '../../../table';
import '../../../table/data-table';
import '../../../table/table-pagination';
import '../../../components/resource-actions';
import '../../../components/token-figures';
import type { ResourceAction } from '../../../components/resource-actions';
import '../../../components/list-selection';
import {
  ListSelectionController,
  confirmBulkAction,
  type BulkAction,
} from '../../../components/list-selection';
import { unifiedWebSocketManager } from '../../../services/unified-websocket-manager';
import { formatAbsoluteTime, formatRelativeTime } from '../../../utils/date';
import {
  markerSinceLabel,
  modelAttentionState,
  unpricedAttentionState,
  withFailuresSinceMarker,
  type ModelAttentionState,
  type UnpricedAttentionState,
  type UnpricedDismissReason,
} from '../../../utils/model-attention';
import { gatewayAliasForModel } from '../../../utils/model-allowlist';
import { UNPRICED_MODEL_FIX_HINT } from '../../../utils/attention';
import {
  effectiveViewMode,
  loadViewMode,
  saveViewMode,
  subscribeNarrowViewport,
  type ListViewMode,
  type NarrowViewportSubscription,
} from '../../../utils/view-mode';
import consoleStyles from '../../../styles/console-styles.css?inline';
import { consoleDialogStyles } from '../../../styles/console-dialog';
import '../../../components/allowance-notice';
import '../../../components/view-header';

function modelCatalogueSnapshot(models: AIModel[]): AIModel[] {
  return models.slice(0, 50).map((model) => {
    const gateway = model.meta_data?.gateway as
      { model_alias?: string } | undefined;
    const shared = sharedFrom(model);
    const agent = model.meta_data?.managed_agent_display_name;
    return {
      id: model.id,
      name: model.name,
      provider_name: model.provider_name,
      model_identifier: model.model_identifier,
      model_kind: model.model_kind,
      is_default: model.is_default,
      is_built_in: model.is_built_in,
      is_shared: model.is_shared,
      shared_from: shared ? { account_name: shared.account_name } : undefined,
      read_only: model.read_only,
      unpriced: model.unpriced,
      alias: model.alias,
      created_at: model.created_at,
      updated_at: model.updated_at,
      meta_data: {
        gateway: {
          enabled: isGatewayEnabled(model),
          model_alias:
            typeof gateway?.model_alias === 'string'
              ? gateway.model_alias
              : undefined,
        },
        managed_agent_display_name:
          typeof agent === 'string' ? agent : undefined,
      },
    };
  });
}

/** A realtime sign-in this soon after a load started repeats that load. */
const RECONNECT_RELOAD_GRACE_MS = 3000;

const VIEW_MODE_KEY = 'preloop.models.view_mode';

/** Delete is the only thing that makes sense over a set of models. */
const MODEL_BULK_ACTIONS: BulkAction[] = [
  { id: 'delete', label: 'Delete', icon: 'trash', variant: 'danger' },
];

export function isGatewayEnabled(model: AIModel): boolean {
  const gateway = model.meta_data?.gateway;
  if (!gateway || typeof gateway !== 'object') {
    return false;
  }
  return (gateway as { enabled?: boolean }).enabled === true;
}

export function filterModels(
  models: AIModel[],
  search: string,
  provider: string,
  status: string
): AIModel[] {
  const query = search.trim().toLowerCase();
  return models.filter((model) => {
    if (provider && model.provider_name !== provider) {
      return false;
    }
    if (status === 'enabled' && !isGatewayEnabled(model)) {
      return false;
    }
    if (status === 'disabled' && isGatewayEnabled(model)) {
      return false;
    }
    if (!query) {
      return true;
    }
    const haystack = [model.name, model.provider_name].join(' ').toLowerCase();
    return haystack.includes(query);
  });
}

@customElement('ai-models-view')
export class AIModelsView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  private readonly editPermissions = new EditPermissions(this);
  private static readonly FLEET_WINDOW_DAYS = 30;

  /** Multi-select for the model table and the card grid. */
  readonly selection = new ListSelectionController<AIModel>(this, {
    idOf: (model) => model.id,
  });

  /**
   * List mode on the shared table: the column picker can hide what a
   * reader does not need, and every model list looks the same. Filtering and
   * search stay with the toolbar above, which also drives the cards.
   */
  readonly modelTable = new ListTable<AIModel>(this, {
    listId: 'ai-models',
    getRowId: (model) => model.id,
    // Paged: a model row is about 110 px, so the whole catalog made the page
    // 4.6 viewports on prod (#1585). The reader's page size is kept.
    pageSize: 10,
    pageSizes: [10, 25, 50],
    persist: ['columnVisibility', 'columnSizing', 'density', 'pageSize'],
    columns: this.modelColumns(),
  });

  private readonly INFO_ALERT_DISMISSED_KEY =
    'preloop-models-info-alert-dismissed';

  @state()
  private _isInfoAlertOpen = false;

  @state()
  private models: AIModel[] = [];

  @state()
  private isLoading = true;

  // The catalogue can render before usage arrives. Only the first load
  // needs a status row. Realtime reads must not move the list.
  @state() private initialLoad = true;
  @state() private catalogueFromSnapshot = false;
  @state() private usageFromSnapshot = false;
  @state() private spendWithheld = true;
  @state() private usageReady = false;
  @state() private usageUnavailable = false;
  private fetchGeneration = 0;
  private snapshotScope: Promise<ConsoleSnapshotScope | null> =
    Promise.resolve(null);
  private unsubscribeSnapshotReset: (() => void) | null = null;

  @state()
  private error: string | null = null;

  @state() private additionalModelsWarning: string | null = null;
  // A denial or disconnect can retire the notice while the dialog is still open.
  private acceptAdditionNotice = false;

  @state()
  private isModalOpen = false;

  @state()
  private editingModel: AIModel | null = null;

  @state()
  private isDeleteConfirmOpen = false;

  @state()
  private modelToDelete: AIModel | null = null;

  /** The server's refusal of the delete; confirming again forces. */
  @state()
  private deleteRefusal: ModelInUseError | null = null;

  @state()
  private modelOverview = new Map<string, AIModelOverviewItem>();

  // The overview omits counts since acknowledgement. Keep the last batch
  // separate so a realtime overview cannot erase it while the next batch loads.
  @state()
  private markerCounts = new Map<string, number>();

  /**
   * Failures this account has already acknowledged, as the Overview and
   * /console/attention read them. Without these the page kept flagging models
   * an operator had marked fixed, for as long as the window remembered the
   * failure.
   */
  @state()
  private dismissals: AttentionDismissal[] = [];

  /** False against a server without the endpoint: no controls, no errors. */
  @state()
  private dismissalsSupported = false;

  /** The row whose dismiss menu is mid-flight. */
  @state()
  private dismissBusyModelId: string | null = null;

  @state()
  private dismissError: string | null = null;

  /** Only compare windows while both have complete, visible spend. */
  @state()
  private priorFleetSpend: number | null = null;

  /**
   * The prior window the loaded number belongs to, as a date key. The window
   * moves once a day, so a realtime refresh has nothing new to ask for.
   */
  private priorFleetSpendWindow: string | null = null;

  @state()
  private search = '';

  @state()
  private providerFilter = '';

  @state()
  private statusFilter = '';

  @state()
  private currentView: ListViewMode = loadViewMode(VIEW_MODE_KEY);

  @state()
  private narrowViewport = false;

  private unsubscribeRealtime?: () => void;
  private activity = new ActivityRefresh(() => {
    if (
      this.isConnected &&
      !this.directory &&
      localStorage.getItem('accessToken')
    )
      void this.fetchModels({ preserveLoadingState: true });
  });
  /** When the last load started, for the realtime sign-in check. */
  private lastLoadStartedAt = 0;
  private refreshInFlight = false;
  private narrowViewportSubscription: NarrowViewportSubscription | null = null;

  static styles = [
    tableScrollStyles,
    [
      consoleDialogStyles,
      unsafeCSS(consoleStyles),
      listTableStyles,
      dataTableStyles,
      css`
        table {
          width: 100%;
          border-collapse: collapse;
        }
        .page {
          display: flex;
          flex-direction: column;
          gap: var(--sl-spacing-large);
        }
        .toolbar-wrap {
          width: 100%;
        }
        .summary-grid {
          display: grid;
          grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
          gap: var(--sl-spacing-medium);
        }
        .summary-card::part(base),
        .table-card::part(base) {
          height: 100%;
        }
        .metric-label {
          color: var(--sl-color-neutral-600);
          font-size: var(--sl-font-size-small);
        }
        .metric-value {
          color: var(--sl-color-neutral-900);
          font-size: 1.6rem;
          font-weight: 700;
          line-height: 1.1;
          margin-top: var(--sl-spacing-2x-small);
        }
        .metric-subtext {
          color: var(--sl-color-neutral-600);
          font-size: var(--sl-font-size-small);
          margin-top: var(--sl-spacing-small);
        }
        .styled-table th,
        .styled-table td {
          padding: var(--sl-spacing-medium);
          text-align: left;
          border-bottom: 1px solid var(--console-hairline);
        }
        .styled-table th {
          background-color: transparent;
          font-weight: var(--sl-font-weight-semibold);
        }
        .styled-table td {
          vertical-align: top;
        }
        .styled-table tr:last-child td {
          border-bottom: none;
        }
        .empty-state a {
          color: var(--sl-color-primary-600);
          text-decoration: none;
          cursor: pointer;
        }
        .empty-state-wrapper {
          display: flex;
          justify-content: center;
          width: 100%;
          margin-top: var(--sl-spacing-large);
        }
        .empty-card {
          width: 100%;
          max-width: 580px;
        }
        .empty-card::part(base) {
          border: 1px solid
            color-mix(in srgb, var(--sl-color-primary-600) 35%, transparent);
          box-shadow: var(--sl-shadow-large);
          border-radius: var(--sl-border-radius-large);
          overflow: hidden;
        }
        .empty-card-body {
          display: flex;
          flex-direction: column;
          align-items: center;
          text-align: center;
          padding: var(--sl-spacing-large);
        }
        .empty-icon-circle {
          width: 72px;
          height: 72px;
          border-radius: 50%;
          background: color-mix(
            in srgb,
            var(--sl-color-primary-600) 15%,
            transparent
          );
          color: var(--sl-color-primary-600);
          display: flex;
          align-items: center;
          justify-content: center;
          margin-bottom: var(--sl-spacing-medium);
        }
        .empty-icon-circle sl-icon {
          font-size: 2.5rem;
        }
        .empty-card-title {
          margin: 0 0 var(--sl-spacing-2x-small);
          font-size: 1.25rem;
          font-weight: 700;
          color: var(--sl-color-neutral-900);
        }
        .empty-card-desc {
          margin: 0 0 var(--sl-spacing-large);
          max-width: 440px;
          font-size: 0.95rem;
          line-height: 1.55;
          color: var(--sl-color-neutral-600);
        }
        .empty-cta-btn {
          width: 100%;
          max-width: 280px;
        }
        .model-link {
          color: var(--sl-color-primary-700);
          text-decoration: none;
          font-weight: var(--sl-font-weight-semibold);
        }
        .model-link:hover {
          text-decoration: underline;
        }
        .empty-state a:hover {
          text-decoration: underline;
        }
        .info-header {
          margin-bottom: var(--sl-spacing-large);
        }
        .model-meta {
          color: var(--sl-color-neutral-600);
          font-size: var(--sl-font-size-small);
          margin-top: var(--sl-spacing-2x-small);
          overflow-wrap: anywhere;
        }
        /* The second line of the name cell: what the gateway answers to, in
         mono so it reads as an identifier and not as prose. */
        .model-identifier {
          color: var(--console-meta-color);
          font-family: var(--sl-font-mono);
          font-size: var(--sl-font-size-small);
          overflow-wrap: anywhere;
        }
        /* The kebab column is measured from the button it holds: one medium
         sl-button is 48px at the default tokens, so 72px leaves room for the
         padding without clipping (the same rule the agents table uses). */
        .styled-table th.actions-cell,
        .styled-table td.actions-cell {
          width: 72px;
          text-align: right;
          padding-left: var(--sl-spacing-x-small);
          padding-right: var(--sl-spacing-x-small);
          overflow: visible;
        }
        .row-actions {
          display: flex;
          justify-content: flex-end;
        }
        .badge-row {
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-2x-small);
        }
        .cell-stack {
          display: flex;
          flex-direction: column;
          gap: var(--sl-spacing-2x-small);
        }
        .cell-primary {
          color: var(--sl-color-neutral-900);
          font-weight: var(--sl-font-weight-semibold);
        }
        .cell-secondary {
          color: var(--sl-color-neutral-600);
          font-size: var(--sl-font-size-small);
        }
        .filter-empty {
          color: var(--console-meta-color);
          font-size: var(--console-text-body);
          padding: var(--sl-spacing-large) 0;
        }
        .models-grid {
          display: grid;
          grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
          gap: var(--sl-spacing-large);
        }
        .model-card-body {
          display: flex;
          flex-direction: column;
          gap: var(--sl-spacing-small);
        }
        .model-card-header {
          display: flex;
          align-items: flex-start;
          justify-content: space-between;
          gap: var(--sl-spacing-small);
        }
        .model-card-actions {
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-x-small);
          justify-content: flex-end;
        }
        sl-select::part(form-control-label) {
          position: absolute;
          width: 1px;
          height: 1px;
          padding: 0;
          margin: -1px;
          overflow: hidden;
          clip: rect(0 0 0 0);
          white-space: nowrap;
          border: 0;
        }
      `,
    ],
  ];

  private unsubscribeFrame?: () => void;
  @state() private directory = false;
  private get directoryHost(): ModelDirectory | null {
    return this.renderRoot.querySelector('model-directory');
  }
  onAfterEnter(): void {
    if (this.directory) {
      this.directoryHost?.route();
      return;
    }
    if (isNewConsole())
      this.search = new URLSearchParams(location.search).get('q') ?? '';
  }

  async connectedCallback() {
    super.connectedCallback();
    this.unsubscribeFrame = subscribeConsolePreferences(() => {
      queueMicrotask(() => {
        if (!this.isConnected) return;
        const active = isNewConsole() && !!currentConsoleSession()?.enabled;
        if (active === this.directory) return;
        this.directory = active;
        if (active) {
          this.stopClassic();
          this.resetIdentity();
        } else this.startClassic();
      });
    });
    if (consoleSessionResolving()) await consoleSessionReady();
    if (!this.isConnected) return;
    this.directory = isNewConsole() && !!currentConsoleSession()?.enabled;
    if (!this.directory) this.startClassic();
  }
  private startClassic(): void {
    const isDismissed = localStorage.getItem(this.INFO_ALERT_DISMISSED_KEY);
    this._isInfoAlertOpen = isDismissed !== 'true';
    this.narrowViewportSubscription = subscribeNarrowViewport((narrow) => {
      this.narrowViewport = narrow;
    });
    this.narrowViewport = this.narrowViewportSubscription.matches;
    this.unsubscribeSnapshotReset = onApiCachesInvalidated(() => {
      this.activity.reset();
      this.clearSpend();
      const generation = ++this.fetchGeneration;
      if (!localStorage.getItem('accessToken')) {
        this.resetIdentity();
        this.refreshInFlight = false;
        return;
      }

      // Invalidation also fires after routine token rotation. Resolve the
      // new profile after the API finishes clearing its cached identity.
      this.refreshInFlight = true;
      const previous = this.snapshotScope;
      queueMicrotask(async () => {
        const [before, after] = await Promise.all([
          previous,
          getConsoleSnapshotScope(),
        ]);
        if (!this.isConnected || this.fetchGeneration !== generation) return;
        if (!after || after.owner !== before?.owner) this.resetIdentity();
        this.refreshInFlight = false;
        void this.fetchModels();
      });
    });
    void this.fetchModels();
    this.connectRealtime();
  }

  private clearSpend(): void {
    this.spendWithheld = true;
    this.priorFleetSpend = null;
    this.priorFleetSpendWindow = null;
    this.modelOverview = new Map(
      [...this.modelOverview].map(([id, row]) => [id, withoutModelSpend(row)])
    );
  }

  private resetIdentity(): void {
    this.additionalModelsWarning = null;
    this.snapshotScope = Promise.resolve(null);
    this.models = [];
    this.modelOverview = new Map();
    this.markerCounts = new Map();
    this.isLoading = true;
    this.initialLoad = true;
    this.error = null;
    this.usageUnavailable = false;
    this.catalogueFromSnapshot = false;
    this.usageFromSnapshot = false;
    this.usageReady = false;
    this.priorFleetSpend = null;
    this.priorFleetSpendWindow = null;
    this.dismissals = [];
    this.dismissalsSupported = false;
    this.closeModal();
    this.isDeleteConfirmOpen = false;
    this.modelToDelete = null;
    this.deleteRefusal = null;
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.unsubscribeFrame?.();
    this.stopClassic();
  }
  private stopClassic(): void {
    this.defaultReview?.abort();
    this.acceptAdditionNotice = false;
    this.additionalModelsWarning = null;
    this.unsubscribeSnapshotReset?.();
    this.clearSpend();
    ++this.fetchGeneration;
    this.refreshInFlight = false;
    this.narrowViewportSubscription?.disconnect();
    this.narrowViewportSubscription = null;
    this.unsubscribeRealtime?.();
    this.activity.reset();
  }

  private connectRealtime(): void {
    const scheduleRefresh = this.activity.request;
    const unsubscribers = [
      unifiedWebSocketManager.subscribe('gateway_activity', scheduleRefresh),
      unifiedWebSocketManager.subscribe('budget_health', scheduleRefresh),
      unifiedWebSocketManager.subscribe('runtime_sessions', scheduleRefresh),
      unifiedWebSocketManager.subscribe('managed_agents', scheduleRefresh),
      // A reconnect may have missed events, so it reloads. The socket's
      // first sign-in arrives while the page's own first load is reading
      // the same state, and reloading then asked for everything twice.
      unifiedWebSocketManager.subscribe(
        'system',
        () => {
          if (Date.now() - this.lastLoadStartedAt < RECONNECT_RELOAD_GRACE_MS)
            return;
          scheduleRefresh();
        },
        (message) => message?.type === 'authenticated'
      ),
    ];
    this.unsubscribeRealtime = () => {
      for (const unsubscribe of unsubscribers) {
        unsubscribe();
      }
    };
    void unifiedWebSocketManager.connect();
  }

  async fetchModels(options: { preserveLoadingState?: boolean } = {}) {
    if (this.refreshInFlight) {
      return;
    }
    const finish = this.activity.begin();
    this.refreshInFlight = true;
    const generation = ++this.fetchGeneration;
    const isCurrent = () =>
      this.isConnected && generation === this.fetchGeneration;
    this.lastLoadStartedAt = Date.now();

    const permission = canReadModelSpend().then((allowed) => {
      if (!allowed && isCurrent()) this.clearSpend();
      return allowed;
    });
    const scope = getConsoleSnapshotScope(['view_ai_models']);
    this.snapshotScope = scope;
    const priorWindow = this.getOverviewParams(1).startDate.slice(0, 10);
    const wantPrior =
      !options.preserveLoadingState &&
      this.priorFleetSpendWindow !== priorWindow;
    let catalogueAnswered = false;
    let usageAnswered = false;
    let accessDenied = false;
    const deny = () => {
      accessDenied = true;
      this.acceptAdditionNotice = false;
      this.additionalModelsWarning = null;
      this.models = [];
      this.modelOverview = new Map();
      this.markerCounts = new Map();
      this.catalogueFromSnapshot = false;
      this.usageFromSnapshot = false;
      this.usageReady = false;
      this.priorFleetSpend = null;
      this.priorFleetSpendWindow = null;
      this.error = 'Could not load models. Access is unavailable.';
      void scope.then(removeModelSnapshots);
    };
    void scope.then((identity) => {
      if (!isCurrent() || accessDenied) return;
      if (this.initialLoad && !catalogueAnswered && this.models.length === 0) {
        const models = readConsoleSnapshot<AIModel[]>(
          identity,
          MODEL_CATALOGUE_KEY
        );
        if (Array.isArray(models) && models.length) {
          this.models = models;
          this.catalogueFromSnapshot = true;
          this.isLoading = false;
        }
      }
      if (!usageAnswered && !this.usageReady) {
        const usage = readMigratedSnapshot<AIModelOverviewItem[]>(
          identity,
          MODEL_USAGE_KEY,
          LEGACY_MODEL_USAGE_KEY,
          (rows) =>
            Array.isArray(rows) && rows.every((row) => row?.ai_model_id)
              ? rows.map(withoutModelSpend)
              : null
        );
        if (usage) {
          this.modelOverview = new Map(
            usage.map((row) => [row.ai_model_id, row])
          );
          this.usageFromSnapshot = true;
          this.usageReady = true;
        }
      }
    });
    const catalogue = getAIModels({ includeExecutorEligibility: false })
      .then((models) => {
        catalogueAnswered = true;
        if (!isCurrent() || accessDenied) return;
        this.models = models;
        this.catalogueFromSnapshot = false;
        this.isLoading = false;
        this.error = null;
        void scope.then((identity) => {
          if (isCurrent() && !accessDenied)
            writeConsoleSnapshot(
              identity,
              MODEL_CATALOGUE_KEY,
              modelCatalogueSnapshot(models)
            );
        });
      })
      .catch((error: unknown) => {
        if (!isCurrent()) return;
        if (error instanceof ApiError && [401, 403].includes(error.status))
          deny();
        else
          this.error =
            error instanceof Error
              ? error.message
              : 'Failed to fetch AI models';
        this.isLoading = false;
      });
    const overviewParams = this.getOverviewParams();
    const overview = getAIModelsOverview({
      ...overviewParams,
      includePriorPeriod: wantPrior,
    })
      .then(async (result) => {
        usageAnswered = true;
        if (!isCurrent() || accessDenied) return;
        const refused = modelSpendRefused(result, result.models);
        if (refused) this.clearSpend();
        const allowed = !refused && (await permission);
        if (!isCurrent() || accessDenied) return;
        this.spendWithheld = !allowed;
        const counters = result.models.map(withoutModelSpend);
        this.modelOverview = new Map(
          result.models.map((row, index) => [
            row.ai_model_id,
            allowed
              ? { ...row, estimated_cost: knownModelSpend(row) }
              : counters[index],
          ])
        );
        this.usageReady = true;
        this.usageFromSnapshot = false;
        this.usageUnavailable = false;
        if (
          allowed &&
          wantPrior &&
          typeof result.prior_period_estimated_cost === 'number' &&
          Number.isFinite(result.prior_period_estimated_cost)
        ) {
          this.priorFleetSpendWindow = priorWindow;
          this.priorFleetSpend = result.prior_period_estimated_cost;
        } else if (
          !allowed ||
          wantPrior ||
          this.priorFleetSpendWindow !== priorWindow
        ) {
          this.priorFleetSpendWindow = null;
          this.priorFleetSpend = null;
        }
        void scope.then((identity) => {
          if (!isCurrent() || accessDenied) return;
          removeConsoleSnapshot(identity, LEGACY_MODEL_USAGE_KEY);
          writeConsoleSnapshot(identity, MODEL_USAGE_KEY, counters);
        });
      })
      .catch((error: unknown) => {
        if (!isCurrent()) return;
        if (error instanceof ApiError && [401, 403].includes(error.status))
          deny();
        else this.usageUnavailable = true;
      });
    const dismissals = getAttentionDismissals()
      .catch(() => DISMISSALS_UNSUPPORTED)
      .then((result) => {
        if (!isCurrent() || accessDenied) return;
        this.dismissalsSupported = result !== DISMISSALS_UNSUPPORTED;
        this.dismissals = result === DISMISSALS_UNSUPPORTED ? [] : result;
      });

    await Promise.all([catalogue, overview, dismissals]);
    if (isCurrent() && !accessDenied && usageAnswered) {
      await this.loadFailuresSinceMarkers(overviewParams, isCurrent);
    }
    if (isCurrent()) {
      this.isLoading = false;
      this.initialLoad = false;
      this.refreshInFlight = false;
      finish();
    }
  }

  /**
   * The fleet window, or the one before it when `periodsBack` is 1. The prior
   * window is what the spend delta compares against.
   */
  private getOverviewParams(periodsBack = 0) {
    const days = AIModelsView.FLEET_WINDOW_DAYS;
    const endDate = new Date();
    endDate.setDate(endDate.getDate() - days * periodsBack);
    const startDate = new Date(endDate);
    startDate.setDate(startDate.getDate() - (days - 1));
    return {
      startDate: startDate.toISOString(),
      endDate: endDate.toISOString(),
    };
  }

  private markerCountKey(modelId: string, state: ModelAttentionState): string {
    // A newer failure can change the row's active alias. Only reuse a
    // count for the same model, alias and acknowledgement timestamp.
    return JSON.stringify([modelId, state.itemId, state.markerFailureAt]);
  }

  /**
   * A model whose acknowledged failure has been overtaken by a newer one is
   * flagged again, and the honest number to show then is how many failures
   * arrived after the acknowledgement, not how many the window holds.
   *
   * Only the API can split a window at a moment, so ask it again with the
   * `failed_since` pairs; only for rows that have a stale marker, which is
   * rare, so the common load stays at the requests it already made.
   */
  private async loadFailuresSinceMarkers(
    params: ReturnType<AIModelsView['getOverviewParams']>,
    isCurrent: () => boolean
  ): Promise<void> {
    const pairs: string[] = [];
    const keys = new Map<string, string>();
    for (const item of this.modelOverview.values()) {
      const state = this.fingerprintStateFor(item);
      if (state.status === 'failing' && state.markerFailureAt) {
        pairs.push(`${item.ai_model_id}:${state.markerFailureAt}`);
        keys.set(
          item.ai_model_id,
          this.markerCountKey(item.ai_model_id, state)
        );
      }
    }
    if (pairs.length === 0) {
      if (this.markerCounts.size) this.markerCounts = new Map();
      return;
    }
    try {
      const counts = await getAIModelsFailureCounts(
        {
          ...params,
          failedSinceByModel: pairs,
        },
        (overview) => {
          if (isCurrent() && modelSpendRefused(overview, overview.models))
            this.clearSpend();
        }
      );
      if (!isCurrent()) return;
      const next = new Map<string, number>();
      for (const [modelId, key] of keys) {
        const count = counts[modelId];
        if (typeof count === 'number') next.set(key, count);
      }
      this.markerCounts = next;
    } catch (error) {
      if (!isCurrent()) return;
      // Keep Attention, but drop the unconfirmed count and any refused spend.
      this.markerCounts = new Map();
      if (error instanceof ApiError && [401, 403].includes(error.status))
        this.clearSpend();
    }
  }

  /** Where one model stands, by the rule the Overview and the inbox use. */
  private attentionStateFor(
    item: AIModelOverviewItem | undefined,
    model?: AIModel | undefined
  ): ModelAttentionState {
    const state = this.fingerprintStateFor(item, model);
    const id = model?.id || item?.ai_model_id;
    return withFailuresSinceMarker(
      state,
      id ? this.markerCounts.get(this.markerCountKey(id, state)) : null
    );
  }

  private fingerprintStateFor(
    item: AIModelOverviewItem | undefined,
    model?: AIModel | undefined
  ): ModelAttentionState {
    const resolvedModel =
      model ||
      (item ? this.models.find((m) => m.id === item.ai_model_id) : undefined);
    return modelAttentionState(
      {
        modelId: resolvedModel?.id || item?.ai_model_id,
        modelAlias: resolvedModel?.alias || item?.model_alias,
        failureAlias: item?.last_failure_alias,
        providerName: resolvedModel?.provider_name || item?.provider_name,
        failedRequests: item?.failed_requests || 0,
        lastFailureAt: item?.last_failure_at,
        failedRequestsSince: item?.failed_requests_since,
        credentialsStatus: resolvedModel?.credentials_status,
        credentialsLastError: resolvedModel?.credentials_last_error,
        credentialsLastErrorCode: resolvedModel?.credentials_last_error_code,
        credentialsLastFailedAt: resolvedModel?.credentials_last_failed_at,
        credentialsLastVerifiedAt: resolvedModel?.credentials_last_verified_at,
        credentialType: resolvedModel?.credential_type,
        aliasFailures: (item?.alias_failures || []).map((group) => ({
          failureAlias: group.alias,
          lastFailureAt: group.last_failure_at,
          failedRequests: group.failed_requests,
          failedRequestsSince: group.failed_requests_since,
        })),
      },
      this.dismissals
    );
  }

  private attentionStateForModel(modelId: string): ModelAttentionState {
    const model = this.models.find((m) => m.id === modelId);
    return this.attentionStateFor(this.getModelOverview(modelId), model);
  }

  /**
   * Where one model stands on price. Separate from the failure state because
   * the two are independent facts with independent markers: a row that is
   * both failing and unpriced needs both before it reads Healthy.
   */
  private unpricedStateFor(
    item: AIModelOverviewItem | undefined,
    model?: AIModel | undefined
  ): UnpricedAttentionState {
    const resolvedModel =
      model ||
      (item ? this.models.find((m) => m.id === item.ai_model_id) : undefined);
    return unpricedAttentionState(
      {
        // The alias the requests carried, which is how the inbox keys the
        // same model; a key of our own would not match its dismissal.
        modelAlias: item?.model_alias || resolvedModel?.alias,
        providerName: resolvedModel?.provider_name || item?.provider_name,
        unpricedRequests: item?.unpriced_request_count || 0,
      },
      this.dismissals
    );
  }

  private unpricedStateForModel(modelId: string): UnpricedAttentionState {
    const model = this.models.find((m) => m.id === modelId);
    return this.unpricedStateFor(this.getModelOverview(modelId), model);
  }

  /** "30d", the suffix the Overview and Cost put after a windowed label. */
  private get windowSuffix(): string {
    return `${AIModelsView.FLEET_WINDOW_DAYS}d`;
  }

  private get fleetRequestCount(): number {
    return [...this.modelOverview.values()].reduce(
      (total, item) => total + item.total_requests,
      0
    );
  }

  private get fleetSpend(): number | null {
    if (this.spendWithheld || !this.modelOverview.size) return null;
    let total = 0;
    for (const { estimated_cost } of this.modelOverview.values()) {
      if (estimated_cost == null || !Number.isFinite(estimated_cost))
        return null;
      total += estimated_cost;
    }
    return total;
  }

  private get activeFleetSessions(): number {
    return [...this.modelOverview.values()].reduce(
      (total, item) => total + item.active_session_count,
      0
    );
  }

  private get activeModelsCount(): number {
    return [...this.modelOverview.values()].filter(
      (item) => item.total_requests > 0
    ).length;
  }

  /**
   * A model needs a person when its calls fail or when the calls it did serve
   * carry no price, which is the pair the stat card now names out loud
   * instead of hiding a second fact under "models with traffic".
   *
   * Failures somebody already marked fixed, expected or snoozed do not count
   * until something fails again: that is what dismissing one means on the
   * Overview, and a count that disagreed with the Overview's was the bug.
   * Unpriced requests somebody marked expected are out for the same reason
   * (#848): a model that is unpriced on purpose is not a task.
   */
  /**
   * "3 unpriced · 1 failing": the attention page counts unpriced models as
   * one pricing item and failing models as model items, so the split is what
   * makes the two pages reconcilable.
   */
  private get needAttentionBreakdown(): string {
    const rows: Array<[AIModelOverviewItem | undefined, AIModel | undefined]> =
      this.models.length > 0
        ? this.models.map((model) => [this.getModelOverview(model.id), model])
        : [...this.modelOverview.values()].map((item) => [item, undefined]);
    let unpriced = 0;
    let failing = 0;
    for (const [item, model] of rows) {
      if (this.unpricedStateFor(item, model).status === 'unpriced') unpriced++;
      if (this.attentionStateFor(item, model).status === 'failing') failing++;
    }
    if (unpriced === 0 && failing === 0) return 'none unpriced or failing';
    return [
      unpriced ? `${this.formatCompactNumber(unpriced)} unpriced` : '',
      failing ? `${this.formatCompactNumber(failing)} failing` : '',
    ]
      .filter(Boolean)
      .join(' · ');
  }

  private get modelsNeedingAttentionCount(): number {
    if (this.models.length > 0) {
      return this.models.filter((model) => {
        const overview = this.getModelOverview(model.id);
        return (
          this.attentionStateFor(overview, model).status === 'failing' ||
          this.unpricedStateFor(overview, model).status === 'unpriced'
        );
      }).length;
    }
    return [...this.modelOverview.values()].filter(
      (item) =>
        this.attentionStateFor(item).status === 'failing' ||
        this.unpricedStateFor(item).status === 'unpriced'
    ).length;
  }

  private formatNumber(value: number | null | undefined): string {
    return Intl.NumberFormat().format(value || 0);
  }

  /**
   * Counts under 1000 render whole, at or above they render compact, so this
   * page says 18.3K where the Overview says 18.3K instead of 18,306.
   */
  private formatCompactNumber(value: number | null | undefined): string {
    const amount = Number(value || 0);
    if (amount < 1000) {
      return String(Math.round(amount));
    }
    return new Intl.NumberFormat(undefined, {
      notation: 'compact',
      maximumFractionDigits: 1,
    }).format(amount);
  }

  /**
   * Percent change against the window before this one, in the arrow form the
   * Overview uses. Null when there is no prior period worth comparing to:
   * "up 100% from nothing" is noise, not news.
   */
  private get fleetSpendDelta(): string | null {
    const prior = this.priorFleetSpend;
    const total = this.fleetSpend;
    if (total === null || prior === null || prior <= 0) {
      return null;
    }
    const change = ((total - prior) / prior) * 100;
    const rounded = Math.round(change);
    if (rounded === 0) {
      return `No change vs prior ${AIModelsView.FLEET_WINDOW_DAYS}d`;
    }
    const arrow = rounded > 0 ? '▲' : '▼';
    return `${arrow} ${Math.abs(rounded)}% vs prior ${AIModelsView.FLEET_WINDOW_DAYS}d`;
  }

  private getModelOverview(modelId: string) {
    return this.modelOverview.get(modelId);
  }

  /** Failing or unpriced, either unacknowledged, is one badge: Attention. */
  private needsAttention(modelId: string): boolean {
    return (
      this.attentionStateForModel(modelId).status === 'failing' ||
      this.unpricedStateForModel(modelId).status === 'unpriced'
    );
  }

  private getHealthLabel(modelId: string): ModelHealthLabel {
    const overview = this.getModelOverview(modelId);
    return modelHealthLabel({
      needsAttention: this.needsAttention(modelId),
      totalRequests: overview?.total_requests,
      failedRequests: overview?.failed_requests,
    });
  }

  private getHealthVariant(modelId: string): ModelHealthVariant {
    return modelHealthVariant(this.getHealthLabel(modelId));
  }

  /** The tooltip that says why a flagged-looking model reads as healthy. */
  private getHealthTitle(modelId: string): string {
    const state = this.attentionStateForModel(modelId);
    if (state.status === 'failing' && state.reasonText) {
      return state.reasonText;
    }
    const unpriced = this.unpricedStateForModel(modelId);
    const overview = this.getModelOverview(modelId);
    return [
      modelFailureShareText(
        overview?.failed_requests,
        overview?.total_requests,
        this.windowSuffix
      ),
      state.status === 'marked' ? state.markerLabel : '',
      unpriced.status === 'marked' ? unpriced.markerLabel : '',
    ]
      .filter(Boolean)
      .join(' · ');
  }

  private getPricingSourceLabel(modelId: string): string {
    switch (this.getModelOverview(modelId)?.pricing_source) {
      case 'override':
        return 'Priced by account override';
      case 'model_config':
        return 'Priced by model config';
      case 'catalog':
        return 'Priced from catalog';
      case 'none':
        return 'No price set';
      default:
        return '—';
    }
  }

  private getLastRequestLabel(modelId: string): string | null {
    const lastRequestAt = this.getModelOverview(modelId)?.last_request_at;
    return lastRequestAt
      ? `Last request ${formatRelativeTime(lastRequestAt)}`
      : null;
  }

  private getGatewayAlias(model: AIModel): string | null {
    const gateway = model.meta_data?.gateway;
    if (!gateway || typeof gateway !== 'object') {
      return null;
    }
    const alias = (gateway as { model_alias?: string }).model_alias;
    return typeof alias === 'string' && alias.trim() ? alias.trim() : null;
  }

  private getManagedAgentDisplayName(model: AIModel): string | null {
    const value = model.meta_data?.managed_agent_display_name;
    return typeof value === 'string' && value.trim() ? value.trim() : null;
  }

  private getModelKindLabel(model: AIModel): string {
    switch (model.model_kind || 'llm') {
      case 'stt':
        return 'Speech to text';
      case 'tts':
        return 'Text to speech';
      default:
        return 'Inference';
    }
  }

  private get visibleModels(): AIModel[] {
    return filterModels(
      this.models,
      this.search,
      this.providerFilter,
      this.statusFilter
    );
  }

  private get effectiveView(): ListViewMode {
    return effectiveViewMode(this.currentView, this.narrowViewport);
  }

  /**
   * Prunes the selection to the models this pass paints, before the bulk bar
   * is built, so a filter change can never leave the bar counting models that
   * are no longer on the page.
   */
  protected willUpdate(): void {
    this.selection.setItems(
      this.visibleModels.filter((model) => !model.is_built_in)
    );
  }

  private get providerOptions(): string[] {
    return [...new Set(this.models.map((model) => model.provider_name))]
      .filter(Boolean)
      .sort((a, b) => a.localeCompare(b));
  }

  private get resultsLabel(): string {
    const shown = this.visibleModels.length;
    const total = this.models.length;
    const noun = total === 1 ? 'model' : 'models';
    if (shown === total) {
      return `${shown} ${noun}`;
    }
    return `${shown} of ${total} ${noun}`;
  }

  private handleSearchChange(event: CustomEvent<{ value: string }>) {
    this.search = event.detail.value;
    if (isNewConsole()) replaceListFilters({ q: this.search });
  }

  private handleViewChange(event: CustomEvent<{ value: ListViewMode }>) {
    this.currentView = event.detail.value;
    saveViewMode(VIEW_MODE_KEY, event.detail.value);
  }

  private handleProviderChange(event: Event) {
    const select = event.target as HTMLElement & { value: string | string[] };
    const value = Array.isArray(select.value) ? select.value[0] : select.value;
    this.providerFilter = value || '';
  }

  private handleStatusChange(event: Event) {
    const select = event.target as HTMLElement & { value: string | string[] };
    const value = Array.isArray(select.value) ? select.value[0] : select.value;
    this.statusFilter = value || '';
  }

  /**
   * Four cards, each with one fact and a label that says which window it is
   * about. "Configured models / Last 30 days" claimed a configuration count
   * was a 30-day metric, and "Models with traffic 6 / 5 need attention" put
   * two different facts in one card.
   */
  private renderFleetOverview() {
    const delta = this.fleetSpendDelta;
    return html`
      <div class="summary-grid">
        <sl-card class="summary-card">
          <div class="metric-label">Configured models</div>
          <div class="metric-value">
            ${this.formatCompactNumber(this.models.length)}
          </div>
          <div class="metric-subtext">
            ${this.formatCompactNumber(this.activeModelsCount)} with traffic in
            ${this.windowSuffix}
          </div>
        </sl-card>
        <sl-card class="summary-card">
          <div class="metric-label">Need attention</div>
          <div class="metric-value">
            ${this.formatCompactNumber(this.modelsNeedingAttentionCount)}
          </div>
          <div class="metric-subtext">${this.needAttentionBreakdown}</div>
        </sl-card>
        <sl-card class="summary-card">
          <div class="metric-label">Requests · ${this.windowSuffix}</div>
          <div
            class="metric-value"
            title=${this.formatNumber(this.fleetRequestCount)}
          >
            ${this.formatCompactNumber(this.fleetRequestCount)}
          </div>
          <div class="metric-subtext">
            ${this.formatCompactNumber(this.activeFleetSessions)} active
            session${this.activeFleetSessions === 1 ? '' : 's'}
          </div>
        </sl-card>
        <sl-card class="summary-card">
          <div class="metric-label">$ est. · ${this.windowSuffix}</div>
          <div class="metric-value">
            ${renderModelSpend(this.fleetSpend, this.spendWithheld)}
          </div>
          <div class="metric-subtext">
            ${this.spendWithheld ? 'Spend withheld' : this.fleetSpend === null ? 'Spend unavailable' : (delta ?? 'estimated, not billed')}
          </div>
        </sl-card>
      </div>
    `;
  }

  render() {
    if (this.directory) return html`<model-directory></model-directory>`;
    if (consoleSessionResolving())
      return html`<view-header headerText="Models"></view-header>`;
    const renderContent = () => {
      if (this.isLoading) {
        return html`<sl-card
          ><div style="display: flex; justify-content: center; padding: 2rem;">
            <sl-spinner></sl-spinner></div
        ></sl-card>`;
      }

      if (this.error && this.models.length === 0) {
        return html`
          <sl-alert variant="danger" open>
            <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
            <strong>Error:</strong> ${this.error}
          </sl-alert>
        `;
      }

      return this.renderModelsList();
    };

    return html`
      <view-header
        headerText="Models"
        description="The AI models your agents reach through the gateway. Each model gets a gateway alias; every call through it is metered and attributed to an agent and session."
        width="narrow"
      >
        ${
          this.models.length > 0
            ? html`
                <div slot="main-column">
                  <sl-tooltip
                    content=${!this.editPermissions.allows('create_ai_models') ? 'Requires create_ai_models' : ''}
                    ><sl-button
                      ?disabled=${!this.editPermissions.allows('create_ai_models')}
                      variant="primary"
                      @click=${this.openAddModelModal}
                    >
                      <sl-icon slot="prefix" name="plus-lg"></sl-icon> Add model
                    </sl-button></sl-tooltip
                  >
                </div>
              `
            : ''
        }
      </view-header>
      <div class="column-layout narrow">
        <div class="main-column">
          <div class="page">
            <allowance-notice></allowance-notice>
            ${
              this.additionalModelsWarning
                ? html`<sl-alert
                    variant="warning"
                    open
                    closable
                    style="overflow-wrap: anywhere"
                    @sl-hide=${() => (this.additionalModelsWarning = null)}
                    >${this.additionalModelsWarning}</sl-alert
                  >`
                : null
            }
            ${
              this.dismissError
                ? html`
                    <sl-alert variant="warning" open>
                      <sl-icon
                        slot="icon"
                        name="exclamation-triangle"
                      ></sl-icon>
                      ${this.dismissError}
                    </sl-alert>
                  `
                : null
            }
            ${
              !this.usageReady || this.models.length === 0
                ? null
                : this.renderFleetOverview()
            }
            ${this.models.length > 0 ? this.renderToolbar() : null}
            ${
              this.initialLoad && !this.isLoading && this.models.length > 0
                ? html`<div role="status" data-testid="models-refresh">
                    ${
                      this.catalogueFromSnapshot || this.usageFromSnapshot
                        ? 'Showing saved models while refreshing…'
                        : 'Refreshing model data…'
                    }
                  </div>`
                : null
            }
            ${
              !this.initialLoad &&
              this.models.length > 0 &&
              (this.error || this.usageUnavailable)
                ? html`<sl-alert variant="warning" open
                    >Could not refresh model data.</sl-alert
                  >`
                : null
            }
            ${renderContent()}
          </div>
        </div>
        <div class="side-column"></div>
      </div>
      <add-ai-model-modal
        ?open=${this.isModalOpen}
        .model=${this.editingModel}
        .takenGatewayAliases=${this.takenGatewayAliases}
        @model-created=${this._handleModelSaved}
        @model-updated=${this._handleModelSaved}
        @close-modal=${this.closeModal}
      ></add-ai-model-modal>
      ${this.renderDeleteConfirm()}
    `;
  }
  private renderToolbar() {
    return html`
      <div class="toolbar-wrap">
        <list-toolbar
          .search=${this.search}
          searchPlaceholder="Search models"
          toggleLabel="Models view"
          .view=${this.currentView}
          ?selecting=${this.selection.count > 0}
          @search-change=${this.handleSearchChange}
          @view-change=${this.handleViewChange}
        >
          <sl-select
            class="provider-filter"
            label="Provider"
            clearable
            placeholder="All providers"
            .value=${this.providerFilter}
            @sl-change=${this.handleProviderChange}
          >
            ${this.providerOptions.map(
              (provider) =>
                html`<sl-option value=${provider}>${provider}</sl-option>`
            )}
          </sl-select>
          <sl-select
            class="status-filter"
            label="Status"
            clearable
            placeholder="Any status"
            .value=${this.statusFilter}
            @sl-change=${this.handleStatusChange}
          >
            <sl-option value="enabled">Enabled</sl-option>
            <sl-option value="disabled">Disabled</sl-option>
          </sl-select>
          <span slot="count">${this.resultsLabel}</span>
          ${this.renderBulkBar()}
        </list-toolbar>
      </div>
    `;
  }

  renderModelsList() {
    return html`
      ${when(
        this.models.length === 0,
        () => html`
          <div class="empty-state-wrapper">
            <sl-card class="empty-card">
              <div class="empty-card-body">
                <div class="empty-icon-circle">
                  <sl-icon name="cpu"></sl-icon>
                </div>
                <h3 class="empty-card-title">No AI models configured</h3>
                <p class="empty-card-desc">
                  The AI models your agents reach through the gateway. Add your
                  OpenAI, Anthropic, Gemini, or custom model endpoints.
                </p>
                <sl-tooltip
                  content=${!this.editPermissions.allows('create_ai_models') ? 'Requires create_ai_models' : ''}
                  ><sl-button
                    ?disabled=${!this.editPermissions.allows('create_ai_models')}
                    class="empty-cta-btn"
                    variant="primary"
                    @click=${this.openAddModelModal}
                  >
                    <sl-icon slot="prefix" name="plus-lg"></sl-icon>
                    Add model
                  </sl-button></sl-tooltip
                >
              </div>
            </sl-card>
          </div>
        `,
        () => this.renderFilteredModels()
      )}
    `;
  }

  private renderFilteredModels() {
    const models = this.visibleModels;
    if (models.length === 0) {
      return html`<div class="filter-empty">
        No models match these filters.
      </div>`;
    }
    return html`
      ${
        this.effectiveView === 'cards'
          ? this.renderCardsView(models)
          : this.renderListView(models)
      }
    `;
  }

  /** One checkbox shape for the row and the card. */
  private renderSelectCheckbox(model: AIModel) {
    if (this.catalogueFromSnapshot || model.is_built_in) return null;
    return html`<list-select-checkbox
      item-id=${model.id}
      label=${`Select ${model.name}`}
      ?checked=${this.selection.isSelected(model.id)}
      ?disabled=${this.selection.busy}
      @selection-toggle=${this.selection.handleToggleEvent}
    ></list-select-checkbox>`;
  }

  /**
   * The bulk bar, docked in the toolbar's row: always rendered, visible only
   * while something is selected, so picking a model never moves the list.
   */
  private renderBulkBar() {
    if (
      this.catalogueFromSnapshot ||
      !this.editPermissions.allows('delete_ai_models')
    )
      return null;
    return html`<list-bulk-bar
      slot="bulk"
      docked
      label="Model bulk actions"
      .count=${this.selection.count}
      .total=${this.selection.order.length}
      .actions=${MODEL_BULK_ACTIONS}
      .running=${this.selection.running}
      .progressDone=${this.selection.progressDone}
      .progressTotal=${this.selection.progressTotal}
      @bulk-action=${() => void this.handleBulkDelete()}
      @selection-select-all=${() => this.selection.toggleAll(true)}
      @selection-clear=${() => this.selection.clear()}
    ></list-bulk-bar>`;
  }

  /**
   * Deletes every selected model, one DELETE each at the shared bound.
   *
   * Setting the default stays a single-model action and is deliberately not
   * here: an account has exactly one default, so "set default" over a
   * selection of four would silently pick one and discard three.
   */
  private async handleBulkDelete(): Promise<void> {
    if (
      this.catalogueFromSnapshot ||
      !this.editPermissions.allows('delete_ai_models')
    )
      return;
    const models = this.selection.selectedItems;
    if (models.length === 0) return;
    const defaults = models.filter((model) => model.is_default);
    const confirmed = await confirmBulkAction({
      title: models.length === 1 ? 'Delete model' : 'Delete models',
      message: `Delete ${models.length} ${
        models.length === 1 ? 'model' : 'models'
      }?`,
      names: models.map((model) => model.name),
      detail: defaults.length
        ? `Agents pointed at these models stop resolving. ${defaults[0].name} is the account default. This cannot be undone.`
        : 'Agents pointed at these models stop resolving. This cannot be undone.',
      confirmLabel: models.length === 1 ? 'Delete model' : 'Delete models',
      variant: 'danger',
    });
    if (!confirmed) return;

    await this.selection.run(
      'delete',
      models.map((model) => ({ id: model.id, name: model.name })),
      (model) => deleteAIModel(model.id),
      { verb: 'delete', verbPast: 'deleted', noun: 'model' }
    );
    await this.fetchModels();
  }

  /**
   * The Default column states a fact, it does not carry a rare action:
   * fourteen "Set as default" buttons in a column were fourteen invitations
   * to a thing an operator does once. Setting the default lives in the kebab.
   */
  private renderDefaultControl(model: AIModel) {
    return when(
      model.is_default,
      () =>
        html`<sl-badge class="chip" variant="success" pill>Default</sl-badge>`,
      () =>
        html`<span class="cell-secondary" aria-label="Not default"
          >&ndash;</span
        >`
    );
  }

  /**
   * A model a parent account shared opens read-only on the shared page; the
   * account's own models keep their detail page.
   */
  private modelHref(model: AIModel): string {
    if (sharedFrom(model)) return sharedResourceHref('ai_model', model.id);
    const href = consoleHref(
      '/console/ai-models/' + encodeURIComponent(model.id)
    );
    if (!this.search || !isNewConsole()) return href;
    return (
      href +
      '?' +
      new URLSearchParams({
        back: location.pathname + location.search + location.hash,
      })
    );
  }

  private modelActions(model: AIModel): ResourceAction[] {
    if (this.catalogueFromSnapshot || model.is_built_in || sharedFrom(model)) {
      return [
        { id: 'view', label: 'View', icon: 'eye', href: this.modelHref(model) },
      ];
    }
    const actions: ResourceAction[] = [
      {
        id: 'view',
        label: 'View',
        icon: 'eye',
        href: this.modelHref(model),
      },
      {
        id: 'edit',
        label: 'Edit',
        icon: 'pencil',
        onClick: () => this.openEditModal(model),
      },
    ];
    if (!model.is_default) {
      actions.push({
        id: 'set-default',
        label: 'Set default',
        icon: 'star',
        onClick: () => void this.handleSetDefault(model),
      });
    } else {
      actions.push({
        id: 'remove-default',
        label: 'Remove default',
        icon: 'star',
        onClick: () => void this.handleRemoveDefault(model),
      });
    }
    // Danger outline, last, after a gap (DESIGN.md "Destructive actions"): a
    // column of solid red circles read as a column of alarms.
    actions.push({
      id: 'delete',
      label: 'Delete',
      icon: 'trash',
      variant: 'danger',
      outline: true,
      separated: true,
      onClick: () => this.openDeleteConfirm(model),
    });
    return actions.filter(
      (action) =>
        action.id === 'view' ||
        this.editPermissions.allows(
          action.id === 'delete' ? 'delete_ai_models' : 'edit_ai_models'
        )
    );
  }

  private renderModelActions(model: AIModel) {
    return html`
      <div
        class="row-actions"
        @click=${(event: Event) => event.stopPropagation()}
      >
        <resource-actions
          .actions=${this.modelActions(model)}
          menu-only
        ></resource-actions>
      </div>
    `;
  }

  private modelColumns(): Array<ListColumn<AIModel>> {
    return [
      {
        id: 'name',
        header: 'Name',
        hideable: false,
        minWidth: 200,
        cell: (model) => this.renderNameCell(model),
      },
      {
        id: 'provider',
        header: 'Provider',
        cell: (model) => this.renderProviderCell(model),
      },
      {
        id: 'health',
        header: 'Fleet health',
        cell: (model) => this.renderHealthCell(model),
      },
      {
        id: 'usage',
        header: 'Usage',
        cell: (model) => this.renderUsageCell(model),
      },
      {
        id: 'default',
        header: 'Default',
        cell: (model) => this.renderDefaultControl(model),
      },
    ];
  }

  private renderListView(models: AIModel[]) {
    this.modelTable.data = models;
    return html`
      <sl-card class="table-card">
        <data-table
          .table=${this.modelTable}
          .rows=${this.modelTable.rows}
          .selection=${this.selection}
          .rowSelectable=${(model: AIModel) => !this.catalogueFromSnapshot && !model.is_built_in}
          .rowActions=${(model: AIModel) => this.modelActions(model)}
          .rowClass=${() => 'model-row'}
          .rowLabel=${(model: AIModel) => model.name}
          .stickyHeader=${false}
          label="AI models"
          noun="models"
        ></data-table>
      </sl-card>
    `;
  }

  /**
   * The name cell is two lines: the title, then the identifier the gateway
   * answers to. The row used to print four lines here (title, identifier,
   * "Gateway alias: ...", "Managed agent: ...") where the alias contains the
   * identifier and the title usually contains both, which cost 160px a row.
   * The managed agent moved next to the provider, which is the other fact
   * about where the calls go.
   */
  private renderNameCell(model: AIModel) {
    const alias = this.getGatewayAlias(model);
    return html`
      <div class="cell-stack">
        <a class="model-link" href=${this.modelHref(model)}> ${model.name} </a>
        ${model.is_built_in ? html`<sl-badge class="chip" pill variant="neutral">Built-in</sl-badge>` : sharedFromBadge(model)}
        ${unpricedBadge(model)}
        <div class="model-identifier" title=${alias || model.model_identifier}>
          ${alias || model.model_identifier}
        </div>
      </div>
    `;
  }

  private renderProviderCell(model: AIModel) {
    const managedAgent = this.getManagedAgentDisplayName(model);
    const secondary = [this.getPricingSourceLabel(model.id), managedAgent]
      .filter(Boolean)
      .join(' · ');
    return html`
      <div class="cell-stack">
        <div class="cell-primary">${model.provider_name}</div>
        <div class="cell-secondary">${secondary}</div>
      </div>
    `;
  }

  private renderHealthCell(model: AIModel) {
    const overview = this.getModelOverview(model.id);
    if (!overview) return '—';
    const state = this.attentionStateFor(overview, model);
    return html`
      <div class="cell-stack">
        <div class="badge-row">
          <sl-badge
            class="status-chip"
            variant=${this.getHealthVariant(model.id)}
            title=${this.getHealthTitle(model.id)}
            pill
          >
            ${this.getHealthLabel(model.id)}
          </sl-badge>
          ${
            overview?.active_session_count
              ? html`
                  <sl-badge class="chip" variant="neutral" pill>
                    ${this.formatCompactNumber(overview.active_session_count)}
                    active
                    session${overview.active_session_count === 1 ? '' : 's'}
                  </sl-badge>
                `
              : null
          }
        </div>
        <div class="cell-secondary">
          ${this.formatCompactNumber(overview?.successful_requests)} successful
          · ${this.formatCompactNumber(overview?.failed_requests)} failed
        </div>
        ${this.renderSinceMarker(model.id, state)}
        ${this.renderUnpricedLine(model.id)}
        ${this.renderDismiss(model.id, state, this.unpricedStateFor(overview, model))}
      </div>
    `;
  }

  /**
   * What an unpriced row costs nobody knows, and what ends the question.
   * Once marked, the same line records who said so and offers Restore, so a
   * hidden fact is never hidden without a way back.
   */
  private renderUnpricedLine(modelId: string) {
    const unpriced = this.unpricedStateForModel(modelId);
    if (unpriced.status === 'quiet') {
      return null;
    }
    if (unpriced.status === 'marked') {
      return html`
        <div
          class="cell-secondary"
          data-testid=${`unpriced-marker-${modelId}`}
          title=${UNPRICED_MODEL_FIX_HINT}
        >
          ${unpriced.markerLabel} ${this.renderRestoreUnpriced(modelId)}
        </div>
      `;
    }
    return html`
      <div
        class="cell-secondary"
        data-testid=${`unpriced-${modelId}`}
        title=${UNPRICED_MODEL_FIX_HINT}
      >
        ${this.formatCompactNumber(unpriced.unpricedRequests)} requests unpriced
        · set a price, then "Apply to past usage" on the model page
      </div>
    `;
  }

  private renderRestoreUnpriced(modelId: string) {
    const unpriced = this.unpricedStateForModel(modelId);
    if (!this.dismissalsSupported || !unpriced.restorable) {
      return null;
    }
    return html`
      <sl-button
        size="small"
        variant="text"
        data-testid=${`restore-unpriced-${modelId}`}
        ?loading=${this.dismissBusyModelId === modelId}
        @click=${(event: Event) => {
          event.stopPropagation();
          void this.restoreUnpriced(modelId, unpriced);
        }}
        >Restore</sl-button
      >
    `;
  }

  /**
   * After an acknowledged failure is overtaken, the count that matters is the
   * one since the acknowledgement: "2 failed since fix" is news, "9 failed"
   * mostly repeats what the operator already dealt with.
   */
  private renderSinceMarker(modelId: string, state: ModelAttentionState) {
    if (state.status !== 'failing' || !state.markerFailureAt) return null;
    const count =
      state.failuresSinceMarker ??
      this.markerCounts.get(this.markerCountKey(modelId, state));
    // Nothing since the marker is not news, and denies the badge beside it.
    if (!count) return null;
    const reason = state.dismissal?.reason;
    return html`
      <div class="cell-secondary" data-testid=${`since-marker-${modelId}`}>
        ${this.formatCompactNumber(count)} failed ${markerSinceLabel(reason)}
      </div>
    `;
  }

  /**
   * The same answers, the same call and the same fingerprints as the inbox,
   * so a model dismissed here is quiet there and the other way round.
   *
   * Failures and a missing price are separate claims with separate markers,
   * so a row that is both failing and unpriced offers both sets of entries
   * and needs both before it reads Healthy.
   */
  private renderDismiss(
    modelId: string,
    state: ModelAttentionState,
    unpriced: UnpricedAttentionState
  ) {
    if (
      !this.dismissalsSupported ||
      (!state.dismissable && !unpriced.dismissable)
    ) {
      return null;
    }
    return html`
      <div
        class="row-actions"
        @click=${(event: Event) => event.stopPropagation()}
      >
        <sl-dropdown class="dismiss-dropdown" hoist>
          <sl-button
            slot="trigger"
            size="small"
            caret
            data-testid=${`dismiss-${modelId}`}
            ?loading=${this.dismissBusyModelId === modelId}
            >Dismiss</sl-button
          >
          <sl-menu
            @sl-select=${(event: CustomEvent<{ item: { value: string } }>) =>
              void this.onDismissSelect(
                modelId,
                state,
                unpriced,
                event.detail.item.value
              )}
          >
            ${
              state.dismissable
                ? html`
                    <sl-menu-item value="expected"
                      >Expected, keep quiet until it changes</sl-menu-item
                    >
                    <sl-menu-item value="snoozed">Snooze 7 days</sl-menu-item>
                    <sl-menu-item value="fixed">Fixed</sl-menu-item>
                  `
                : null
            }
            ${
              unpriced.dismissable
                ? html`
                    <sl-menu-item value="unpriced-expected"
                      >Unpriced is expected for this model</sl-menu-item
                    >
                    <sl-menu-item value="unpriced-snoozed"
                      >Snooze unpriced 7 days</sl-menu-item
                    >
                  `
                : null
            }
          </sl-menu>
        </sl-dropdown>
      </div>
    `;
  }

  /** One menu, two markers: the value says which claim is being made. */
  private async onDismissSelect(
    modelId: string,
    state: ModelAttentionState,
    unpriced: UnpricedAttentionState,
    value: string
  ): Promise<void> {
    if (value.startsWith('unpriced-')) {
      await this.dismissUnpriced(
        modelId,
        unpriced,
        value.slice('unpriced-'.length) as UnpricedDismissReason
      );
      return;
    }
    await this.dismissModel(
      modelId,
      state,
      value as 'expected' | 'snoozed' | 'fixed'
    );
  }

  private async dismissModel(
    modelId: string,
    state: ModelAttentionState,
    reason: 'expected' | 'snoozed' | 'fixed'
  ): Promise<void> {
    this.dismissBusyModelId = modelId;
    this.dismissError = null;
    try {
      await dismissAttentionItem(state.itemId, {
        fingerprint: state.fingerprint,
        reason,
        snooze_days: reason === 'snoozed' ? 7 : undefined,
      });
      await this.fetchModels({ preserveLoadingState: true });
    } catch {
      this.dismissError = 'Could not dismiss that model. Try again.';
    } finally {
      this.dismissBusyModelId = null;
    }
  }

  /**
   * "This model has no price on purpose." The fingerprint carries no
   * timestamp, so another unpriced request does not undo the statement.
   */
  private async dismissUnpriced(
    modelId: string,
    unpriced: UnpricedAttentionState,
    reason: UnpricedDismissReason
  ): Promise<void> {
    this.dismissBusyModelId = modelId;
    this.dismissError = null;
    try {
      await dismissAttentionItem(unpriced.itemId, {
        fingerprint: unpriced.fingerprint,
        reason,
        snooze_days: reason === 'snoozed' ? 7 : undefined,
      });
      await this.fetchModels({ preserveLoadingState: true });
    } catch {
      this.dismissError =
        'Could not mark those unpriced requests expected. Try again.';
    } finally {
      this.dismissBusyModelId = null;
    }
  }

  /** Undo the statement: the model is counted and flagged again. */
  private async restoreUnpriced(
    modelId: string,
    unpriced: UnpricedAttentionState
  ): Promise<void> {
    this.dismissBusyModelId = modelId;
    this.dismissError = null;
    try {
      await restoreAttentionItem(unpriced.itemId);
      await this.fetchModels({ preserveLoadingState: true });
    } catch {
      this.dismissError = 'Could not restore that model. Try again.';
    } finally {
      this.dismissBusyModelId = null;
    }
  }

  private renderUsageCell(model: AIModel) {
    const overview = this.getModelOverview(model.id);
    if (!overview) return '—';
    return html`
      <div class="cell-stack">
        <div
          class="cell-primary"
          title=${this.formatNumber(overview?.total_requests)}
        >
          ${this.formatCompactNumber(overview?.total_requests)} requests
        </div>
        <!-- Tokens first, then what they cost. -->
        <div class="cell-secondary">
          <token-figures
            .usage=${overview?.token_usage || null}
          ></token-figures>
          ·
          ${renderModelSpend(overview?.estimated_cost, this.spendWithheld, true)}
        </div>
        ${
          this.getLastRequestLabel(model.id)
            ? html`<div
                class="cell-secondary"
                title=${formatAbsoluteTime(
                  this.getModelOverview(model.id)?.last_request_at
                )}
              >
                ${this.getLastRequestLabel(model.id)}
              </div>`
            : null
        }
      </div>
    `;
  }

  /**
   * Cards share the list's page (#1585): the whole catalog as cards was as
   * tall as the unpaged list, so a reader who prefers cards gets the same
   * page and the same pager.
   */
  private renderCardsView(models: AIModel[]) {
    const table = this.modelTable;
    table.data = models;
    const rows = table.rows;
    return html`
      <div class="models-grid">
        ${repeat(
          rows,
          (model) => model.id,
          (model) => this.renderModelCard(model)
        )}
      </div>
      <table-pagination
        page-index=${table.pageIndex}
        page-size=${table.pageSize}
        .pageSizes=${table.pageSizes}
        .total=${table.totalRows}
        page-rows=${rows.length}
        ?has-next=${table.canNextPage}
        noun="models"
        @page-change=${(event: CustomEvent) =>
          table.setPageIndex(event.detail.pageIndex)}
        @page-size-change=${(event: CustomEvent) =>
          table.setPageSize(event.detail.pageSize)}
      ></table-pagination>
    `;
  }

  private renderModelCard(model: AIModel) {
    const overview = this.getModelOverview(model.id);
    // Selection on a card is stated by its checkbox, not by aria-selected:
    // the card has no role that supports it (see the agents and flows cards).
    return html`
      <sl-card
        class="model-card"
        data-model-id=${model.id}
        data-selection-id=${model.id}
      >
        <div class="model-card-body">
          <div class="model-card-header">
            ${this.renderSelectCheckbox(model)}
            <a class="model-link" href=${this.modelHref(model)}>
              ${model.name}
            </a>
            ${model.is_built_in ? html`<sl-badge class="chip" pill variant="neutral">Built-in</sl-badge>` : sharedFromBadge(model)}
            ${unpricedBadge(model)} ${this.renderDefaultControl(model)}
          </div>
          <div class="model-identifier">
            ${this.getGatewayAlias(model) || model.model_identifier}
          </div>
          <div class="cell-primary">${model.provider_name}</div>
          <div class="cell-secondary">
            ${this.getModelKindLabel(model)} ·
            ${this.getPricingSourceLabel(model.id)}
          </div>
          <div class="badge-row">
            ${
              overview
                ? html`<sl-badge
                    class="status-chip"
                    variant=${this.getHealthVariant(model.id)}
                    title=${this.getHealthTitle(model.id)}
                    pill
                  >
                    ${this.getHealthLabel(model.id)}
                  </sl-badge>`
                : nothing
            }
            ${
              isGatewayEnabled(model)
                ? html`<sl-badge class="chip" variant="neutral" pill
                    >Enabled</sl-badge
                  >`
                : html`<sl-badge class="chip" variant="neutral" pill
                    >Disabled</sl-badge
                  >`
            }
          </div>
          ${
            overview
              ? html` <div class="cell-secondary">
                  ${this.formatCompactNumber(overview.total_requests)} requests
                  ·
                  ${renderModelSpend(overview.estimated_cost, this.spendWithheld, true)}
                </div>`
              : nothing
          }
          ${this.renderSinceMarker(
            model.id,
            this.attentionStateForModel(model.id)
          )}
          ${this.renderUnpricedLine(model.id)}
          <div class="model-card-actions">
            ${this.renderDismiss(
              model.id,
              this.attentionStateForModel(model.id),
              this.unpricedStateForModel(model.id)
            )}
            ${this.renderModelActions(model)}
          </div>
        </div>
      </sl-card>
    `;
  }

  renderDeleteConfirm() {
    return html`
      <sl-dialog
        label="Delete model"
        .open=${this.isDeleteConfirmOpen}
        @sl-hide=${() => (this.isDeleteConfirmOpen = false)}
      >
        Are you sure you want to delete the model "${this.modelToDelete?.name}"?
        ${
          this.deleteRefusal
            ? html`<p data-testid="delete-model-consumers">
                  ${refusalSentence(
                    this.deleteRefusal.flowCount,
                    this.deleteRefusal.flows.length
                  )}
                </p>
                <ul>
                  ${this.deleteRefusal.flows.map(
                    (flow) =>
                      html`<li>
                        <a
                          href=${`/console/flows/${encodeURIComponent(flow.id)}`}
                          >${flow.name}</a
                        >
                      </li>`
                  )}
                </ul>
                ${
                  this.deleteRefusal.disabledFlowCount
                    ? html`<p data-testid="delete-model-disabled">
                        ${disabledSentence(this.deleteRefusal.disabledFlowCount)}
                      </p>`
                    : nothing
                }`
            : nothing
        }
        <sl-button
          slot="footer"
          @click=${() => (this.isDeleteConfirmOpen = false)}
          >Cancel</sl-button
        >
        <sl-tooltip
          slot="footer"
          content=${!this.editPermissions.allows('delete_ai_models') ? 'Requires delete_ai_models' : ''}
          ><sl-button
            ?disabled=${!this.editPermissions.allows('delete_ai_models')}
            variant="danger"
            @click=${this.deleteModel}
            >${this.deleteRefusal ? 'Delete anyway' : 'Delete'}</sl-button
          ></sl-tooltip
        >
      </sl-dialog>
    `;
  }

  async openConsoleForm(request: FormRequest): Promise<void> {
    const { id, signal } = request;
    if (id !== 'model.add' || signal.aborted) return;
    if (consoleSessionResolving()) await consoleSessionReady();
    await this.updateComplete;
    if (!this.isConnected || signal.aborted) return;
    if (this.directory) {
      await this.directoryHost?.openAdd(request);
      return;
    }
    this.openAddModelModal();
    if (!this.isModalOpen) return;
    signal.addEventListener('abort', () => this.closeModal(), { once: true });
    await focusFormTitle(this, signal, 'add-ai-model-modal');
  }

  private takenGatewayAliases: ReadonlySet<string> = new Set();

  openAddModelModal() {
    if (!this.editPermissions.allows('create_ai_models')) return;
    this.additionalModelsWarning = null;
    this.acceptAdditionNotice = true;
    // Freeze suggestions for this dialog so live updates never rewrite a
    // route while someone is typing. The server still checks uniqueness.
    this.takenGatewayAliases = new Set(
      this.models
        .filter(
          (model) =>
            !model.is_built_in && !model.is_shared && isGatewayEnabled(model)
        )
        .map(gatewayAliasForModel)
    );
    this.editingModel = null;
    this.isModalOpen = true;
  }

  openEditModal(model: AIModel) {
    if (model.is_built_in) return;
    if (
      this.catalogueFromSnapshot ||
      !this.editPermissions.allows('edit_ai_models')
    )
      return;
    this.additionalModelsWarning = null;
    this.acceptAdditionNotice = false;
    this.editingModel = model;
    this.isModalOpen = true;
  }

  closeModal() {
    this.acceptAdditionNotice = false;
    this.takenGatewayAliases = new Set();
    this.isModalOpen = false;
    this.editingModel = null;
  }

  private async _handleModelSaved(
    event: CustomEvent<{ additionalModelsWarning?: string }>
  ): Promise<void> {
    this.additionalModelsWarning =
      this.isConnected && this.acceptAdditionNotice
        ? (event.detail?.additionalModelsWarning ?? null)
        : null;
    this.closeModal();
    await this.fetchModels();
  }

  openDeleteConfirm(model: AIModel) {
    if (model.is_built_in) return;
    if (
      this.catalogueFromSnapshot ||
      !this.editPermissions.allows('delete_ai_models')
    )
      return;
    this.additionalModelsWarning = null;
    this.modelToDelete = model;
    this.deleteRefusal = null;
    this.isDeleteConfirmOpen = true;
  }

  async handleSetDefault(model: AIModel) {
    if (model.is_built_in) return;
    this.additionalModelsWarning = null;
    try {
      await updateAIModel(model.id, { is_default: true });
      await this.fetchModels();
    } catch (error) {
      console.error('Failed to set default model:', error);
      this.error =
        error instanceof Error ? error.message : 'Failed to set default model';
    }
  }

  private defaultReview?: AbortController;

  async handleRemoveDefault(model: AIModel): Promise<void> {
    this.additionalModelsWarning = null;
    this.defaultReview?.abort();
    this.defaultReview = new AbortController();
    await reviewDefaultRemoval(
      { id: model.id, name: model.name, kind: model.model_kind || 'llm' },
      this.defaultReview.signal,
      () => (this.isConnected ? this.fetchModels() : undefined)
    );
  }

  async deleteModel() {
    if (
      this.catalogueFromSnapshot ||
      !this.editPermissions.allows('delete_ai_models')
    )
      return;
    if (this.modelToDelete) {
      try {
        await deleteAIModel(this.modelToDelete.id, {
          force: Boolean(this.deleteRefusal),
        });
        await this.fetchModels();
      } catch (error) {
        if (error instanceof ModelInUseError && !this.deleteRefusal) {
          // Keep the dialog open on the server's counts, so the second
          // click is a decision made with them in view, even when the
          // caller can see none of the flows.
          this.deleteRefusal = error;
          return;
        }
        console.error('Failed to delete model:', error);
        this.error =
          error instanceof Error ? error.message : 'Failed to delete model';
      }
    }
    this.isDeleteConfirmOpen = false;
    this.modelToDelete = null;
    this.deleteRefusal = null;
  }

  private handleInfoAlertHide() {
    localStorage.setItem(this.INFO_ALERT_DISMISSED_KEY, 'true');
    this._isInfoAlertOpen = false;
  }
}
