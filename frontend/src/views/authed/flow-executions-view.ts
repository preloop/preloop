import { bindRetryAccess, retryDisplayedRun } from './execution-retry';
import { pressConsoleLink } from '../../console-transition';
import {
  isNewConsole,
  preparedConsoleFrame,
  subscribeConsolePreferences,
} from '../../utils/console-preferences';
import { visibleExecution } from './execution-cost';
import { consoleHref } from '../../console-route-aliases';
import { hasPermission } from '../../permissions';
import { currentConsoleSession } from '../../console-session';
import { keyed } from 'lit/directives/keyed.js';
import { resolvedFlowListSession, type FlowListSession } from './flows-route';
import './grouped-runs';
import { ConsoleStatus } from '../../controllers/console-status';
import { flowRuntimeLabel } from '../../utils/flow-runtime';
import { tableScrollStyles } from '../../styles/table-scroll';
import { html, css, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { REST_API_PREFIX } from '../../api-path';
import { router } from '../../router';
import {
  ApiError,
  AuthedElement,
  fetchWithAuth,
  type UserProfile,
  getAccountOrganization,
  getFlowExecutionsPage,
  getAllFlowSummaries,
  getUserProfile,
  hasConsoleIdentity,
  onApiCachesInvalidated,
  sendCommandToExecution,
} from '../../api';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import {
  confirmStopExecution,
  isManualRepair,
} from '../../actions/flow-execution-actions';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/tooltip/tooltip.js';
import {
  parseUTCDate,
  formatRelativeTime,
  formatUTCDateTime,
} from '../../utils/date';
import { RUNNING_STATUSES, executionDurationText } from '../../utils/execution';
import {
  executionSubjectCss,
  renderExecutionSubject,
} from '../../utils/execution-subject';
import {
  executionModelCss,
  executionStatusLabel,
  executionStatusVariant,
  formatEstimatedCost,
  isWaitingForRunnerOwner,
  parkedRowTitle,
  renderExecutionModel,
  renderExecutionRunnerKind,
  shouldShowRunnerKind,
} from '../../utils/execution-presentation';
import { renderPrecheckSkipLine } from '../../utils/execution-presentation';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import type {
  ExecutionModelUsage,
  ExecutionRunner,
} from '../../utils/execution-presentation';
import type { GatewayTokenUsage } from '../../types';
import { renderFailureCategoryChip } from '../../utils/failure-category';
import {
  DEFAULT_FLOW_EXECUTION_FILTERS,
  FLOW_EXECUTION_QUERY_MAX,
  FLOW_EXECUTION_STATUSES,
  FLOW_EXECUTION_STATUS_LABELS,
  clearFlowExecutionFilters,
  flowExecutionStatusQuery,
  isDefaultFlowExecutionFilters,
  flowExecutionExcludeQuery,
  loadFlowExecutionFilters,
  saveFlowExecutionFilters,
  type FlowExecutionListFilters,
} from '../../utils/list-filters';
import '../../table/table-pagination';
import consoleStyles from '../../styles/console-styles.css?inline';
import { reducedMotionStyles } from '../../styles/reduced-motion';
import '../../components/view-header.ts';
import '../../components/resource-actions.ts';
import '../../components/list-toolbar.ts';
import '../../components/time-range-select.ts';
import '../../components/token-figures.ts';
import {
  ListTable,
  listTableStyles,
  renderHeaderColumnPicker,
  renderListCells,
  renderListHeaders,
} from '../../table';
import type { ListColumn } from '../../table';
import {
  cacheSplitOf,
  formatCacheHitRate,
  formatTokenCount,
  inputTokensOf,
  outputTokensOf,
  totalTokensOf,
} from '../../components/token-figures';
import type { ResourceAction } from '../../components/resource-actions';
import { actionsFor } from '../../actions';
import {
  subscribeNarrowViewport,
  type NarrowViewportSubscription,
} from '../../utils/view-mode';

interface FlowExecution {
  id: string;
  flow_id: string;
  flow_name?: string;
  status: string;
  queued_reason?: string | null;
  start_time: string;
  end_time?: string;
  tool_calls_count?: number;
  /**
   * The run's token split, from the same gateway aggregation the cost comes
   * from. Absent on a run with no attributable gateway usage, which is not
   * the same as a run that used no tokens.
   */
  token_usage?: GatewayTokenUsage | null;
  estimated_cost?: number | null;
  cost_withheld?: boolean;
  cost_is_partial?: boolean;
  cost_priced_at?: string | null;
  /**
   * Publishing execution this repair resumes. Absent on a first publication.
   * Distinct from parent_execution_id (delegation tree).
   */
  resume_of?: string | null;
  retry_kind?:
    import('../../actions/flow-execution-actions').ExecutionRetryKind | null;
  repair_stop_reason?: string | null;
  park_resume_of?: string | null;
  /**
   * Summed tokens and cost for the publishing execution plus every repair
   * that points at it. Absent when the row is not part of a multi-turn chain.
   */
  resume_totals?: {
    total_tokens: number;
    /** Null when a member's usage could not be priced (unknown, not free). */
    estimated_cost: number | null;
  } | null;
  /**
   * Short human-readable description of what triggered this execution, e.g.
   * 'preloop/preloop #78 · Pull Request Updated · 5167595c'. Computed when the
   * execution is created; absent on executions that predate subjects.
   */
  trigger_subject?: string | null;
  /** Link to the triggering pull/merge request, when the payload carries one. */
  trigger_subject_url?: string | null;
  /** CI provider that dispatched the run ("GitHub Actions"), when CI triggered it. */
  trigger_subject_ci?: string | null;
  /** Link to the CI run, when the provenance block carries one. */
  trigger_subject_ci_url?: string | null;
  /**
   * Which layer broke a failed run: `runner_conflict`, `model_transient`,
   * `no_confirmation`, ... Derived by the server at failure time (#361) and
   * absent both on runs that did not fail and on servers older than it.
   */
  failure_category?: string | null;
  /** Alias that served most of the run's gateway requests (wave 7). */
  model_alias?: string | null;
  agent_type?: string | null;
  provider_name?: string | null;
  models_used?: ExecutionModelUsage[] | null;
  runner?: ExecutionRunner | null;
  /** When a WAITING_FOR_HUMAN row was parked, and when its window closes. */
  parked_at?: string | null;
  park_expires_at?: string | null;
}

/** How often the elapsed time of running rows is recomputed. */
const DURATION_TICK_MS = 1000;

/** How long the bar waits after the last keystroke before it asks again. */
const SEARCH_DEBOUNCE_MS = 300;

/** The ranges the pill offers, and how far back each one reaches. */
export const RANGE_OPTIONS: Array<{
  value: string;
  label: string;
  days: number;
  /** How the empty state names the window, or undefined for all time. */
  window?: string;
}> = [
  { value: 'day', label: '24h', days: 1, window: 'last 24 hours' },
  { value: 'week', label: '7d', days: 7, window: 'last 7 days' },
  { value: 'month', label: '30d', days: 30, window: 'last 30 days' },
  { value: 'year', label: '1y', days: 365, window: 'last year' },
  { value: 'all', label: 'All', days: 0 },
];

@customElement('flow-executions-view')
export class FlowExecutionsView extends AuthedElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  static styles = [
    tableScrollStyles,
    [
      reducedMotionStyles,
      unsafeCSS(consoleStyles),
      // The sortable header button and the resize handle come from the table
      // layer now, so every list that adopts it gets one recipe.
      listTableStyles,
      unsafeCSS(executionSubjectCss),
      unsafeCSS(executionModelCss),
      css`
        :host {
          display: block;
        }
        .mobile-table-toggle {
          border: 1px solid var(--sl-color-neutral-300);
          border-radius: var(--sl-border-radius-medium);
          background: var(--sl-color-neutral-0);
          color: var(--sl-color-neutral-700);
          font: inherit;
          min-height: 44px;
          padding: 0 var(--sl-spacing-medium);
          cursor: pointer;
        }
        .mobile-table-toggle:focus-visible {
          outline: var(--sl-focus-ring);
          outline-offset: var(--sl-focus-ring-offset);
        }

        .execution-summaries,
        .mobile-table-toggle {
          display: none;
        }

        @media (max-width: 640px) {
          .execution-results {
            display: flex;
            flex-direction: column;
            min-width: 0;
          }
          .execution-summaries {
            display: grid;
            gap: var(--sl-spacing-medium);
            margin-top: var(--sl-spacing-medium);
          }
          .execution-summary {
            min-width: 0;
            padding: var(--sl-spacing-medium) 0;
            border-top: 1px solid var(--console-hairline);
            overflow-wrap: anywhere;
          }
          .execution-summary-heading {
            display: flex;
            align-items: start;
            gap: var(--sl-spacing-small);
          }
          .execution-summary-heading .row-link {
            flex: 1;
            min-width: 0;
            white-space: normal;
          }
          .execution-summary resource-actions {
            flex: 0 0 auto;
            width: auto;
          }
          .execution-summary .status-cell {
            flex-wrap: wrap;
            margin: var(--sl-spacing-small) 0;
          }
          .execution-summary .execution-subject-text {
            white-space: normal;
            -webkit-line-clamp: unset;
          }
          .execution-summary-time {
            margin-top: var(--sl-spacing-small);
            color: var(--console-meta-color);
            font-size: var(--console-text-meta);
          }
          .mobile-table-toggle {
            display: block;
            align-self: start;
            margin: var(--sl-spacing-small) 0;
          }
        }
        .table-wrapper {
          overflow-x: auto;
          margin-top: 1rem;
        }
        /* Fixed layout, because content-driven widths made this table 1250px
         wide inside a 1125px wrapper at 1440: the cost column and the kebab
         were off-screen behind a scrollbar that only appeared on hover. The
         widths are declared per column in EXECUTION_COLUMNS and set on the
         cell, so a drag can change them; Subject declares none and takes
         whatever is left.
         The 1080px min-width is the fixed columns (954px) plus a ~120px
         floor for Subject, so the flexible column that names a run stays
         readable at the narrowest layout. Below that the wrapper scrolls
         horizontally rather than squeezing Subject to a sliver. */
        table {
          width: 100%;
          border-collapse: collapse;
          min-width: 1080px;
          table-layout: fixed;
          font-size: var(--console-text-body);
        }
        /* A cell grid draws a box around every value in the table (wave 4).
         Rows are separated by a hairline and nothing else, and the header is
         the semibold label, not a filled band. */
        th,
        td {
          border: none;
          border-bottom: 1px solid var(--console-hairline);
          padding: 8px;
          text-align: left;
          vertical-align: middle;
        }
        th {
          background-color: transparent;
          color: var(--console-meta-color);
          font-weight: var(--sl-font-weight-semibold);
          font-size: var(--console-text-meta);
          white-space: nowrap;
        }
        tbody tr:last-child td {
          border-bottom: none;
        }
        .execution-row {
          cursor: pointer;
        }
        .execution-row:hover td {
          background-color: var(--console-hover-tint);
        }
        /* The flow name is the row's real anchor, so cmd-click opens a tab. */
        .row-link {
          color: var(--console-link-color);
          display: block;
          font-weight: var(--sl-font-weight-semibold);
          overflow: hidden;
          text-decoration: none;
          text-overflow: ellipsis;
          white-space: nowrap;
        }
        .row-link.pending {
          background: var(--console-hover-tint);
          opacity: 0.7;
        }
        .row-link:hover,
        .row-link:focus-visible {
          text-decoration: underline;
        }
        /* A table cell, not a flex row: as flex the name and the pool chip
         shared one line, which pushed the whole row taller and the table
         wider. The chip now sits under the name, as it does on the flows
         list. */
        .flow-cell {
          display: table-cell;
          overflow: hidden;
        }
        /* The subject is the primary way to tell executions apart, so it gets
         the width the fixed columns leave over. */
        .subject-cell {
          white-space: normal;
          overflow-wrap: anywhere;
        }
        .subject-cell .execution-subject-text {
          white-space: normal;
          overflow-wrap: anywhere;
        }
        .subject-cell .execution-subject {
          white-space: normal;
          overflow-wrap: anywhere;
        }
        .subject-cell .execution-subject.is-fallback {
          font-family: var(--sl-font-mono);
        }
        .model-cell {
          overflow: hidden;
        }
        .status-cell {
          display: flex;
          align-items: center;
          flex-wrap: wrap;
          gap: 4px 8px;
        }
        .resume-line {
          flex-basis: 100%;
          font-size: var(--console-text-meta);
          color: var(--console-meta-color);
          line-height: 1.3;
        }
        .resume-line a {
          color: var(--sl-color-primary-600);
          text-decoration: none;
        }
        .resume-line a:hover {
          text-decoration: underline;
        }
        /* One of the page's two ambient animations: the dot that says a run is
         still going. The chip beside it stays a soft tint. */
        .status-indicator {
          width: 8px;
          height: 8px;
          border-radius: 50%;
          flex-shrink: 0;
          animation: pulse 2s infinite;
        }
        .status-indicator.running {
          background-color: var(--sl-color-primary-600);
        }
        .status-indicator.pending {
          background-color: var(--sl-color-warning-600);
        }
        @keyframes pulse {
          0%,
          100% {
            opacity: 1;
          }
          50% {
            opacity: 0.5;
          }
        }
        .started-cell,
        .duration-cell {
          color: var(--console-meta-color);
          font-variant-numeric: tabular-nums;
          white-space: nowrap;
        }
        /* A live label ("Running · 12m 30s") is far wider than a finished one
         ("4m 32s"), and the Duration column is fixed. Clip rather than paint
         over the Model cell if a future label outgrows the declared width;
         the title carries the full text either way. */
        .duration-cell {
          overflow: hidden;
          text-overflow: ellipsis;
        }
        td.numeric,
        th.numeric {
          text-align: right;
          font-variant-numeric: tabular-nums;
          white-space: nowrap;
        }
        .actions-cell {
          width: 72px;
        }
        .row-actions {
          display: flex;
          justify-content: flex-end;
        }
        /* Under the bar, not inside it: whether updates are live is a state of
         the page, not a filter. */
        .header-controls {
          display: flex;
          justify-content: flex-start;
          align-items: center;
          gap: 12px;
          flex-wrap: wrap;
          margin: 8px 0 16px;
        }
        list-toolbar {
          margin-bottom: 4px;
        }
        list-toolbar sl-select {
          min-width: 180px;
        }
        /* The selects carry a label so a screen reader does not meet two
         unnamed comboboxes; the bar has no room to print it. */
        list-toolbar sl-select::part(form-control-label) {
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
        .reset-filters {
          background: none;
          border: 0;
          padding: 0;
          color: var(--sl-color-primary-600);
          font-size: var(--console-text-meta);
          cursor: pointer;
          text-decoration: underline;
        }
        .connection-status {
          display: flex;
          align-items: center;
          gap: 8px;
          font-size: var(--console-text-meta);
          color: var(--console-meta-color);
        }
        .connection-dot {
          width: 8px;
          height: 8px;
          border-radius: 50%;
          background-color: var(--sl-color-neutral-400);
        }
        .connection-dot.live {
          background-color: var(--sl-color-success-600);
        }
        .connection-dot.dropped {
          background-color: var(--sl-color-danger-600);
        }
        .result-count {
          color: var(--console-meta-color);
          font-size: var(--console-text-meta);
          margin-bottom: 12px;
        }
        .load-error {
          margin-bottom: 16px;
        }
        .load-error .retry-button {
          display: block;
          margin-top: 8px;
        }
      `,
    ],
  ];

  @state()
  private executions: FlowExecution[] = [];

  /** True while the unified socket reports `connected`. */
  @state()
  private wsConnected = false;

  /**
   * Whether live updates were ever running on this page.
   *
   * A page that has not connected yet is not broken, so it says "Live
   * updates off" in neutral ink. Only a connection that existed and then
   * went away earns the red dot.
   */
  @state()
  private wsWasConnected = false;

  @state()
  private statusFilter = 'all';

  /** "Hide skipped" (#2541): leave out runs the pre-check skipped. */
  @state()
  private hideSkipped = DEFAULT_FLOW_EXECUTION_FILTERS.hideSkipped;

  /**
   * Set from `?flow_id=` so links can point at the failed runs of one flow
   * (the Attention page groups failures per flow and links here).
   */
  @state()
  private flowIdFilter: string | null = null;

  @state()
  private flowNameFilter: string | null = null;

  /** What the search box holds; the query it produced is debounced. */
  @state()
  private searchQuery = '';

  /** The window the range pill names. */
  @state()
  private range = 'month';

  /** `X-Total-Count`: how many executions the filters matched. */
  @state()
  private totalCount: number | null = null;

  /** Options for the All flows select, name and id only. */
  @state()
  private flowOptions: Array<{ id: string; name: string }> = [];

  /**
   * Flow summaries (id, name, agent_type, ai_model_name) keyed by id, so
   * retry confirm can name the current harness and model without a second
   * fetch.
   */
  private flowMap = new Map<
    string,
    {
      id: string;
      name?: string;
      agent_type?: string;
      ai_model_name?: string | null;
      ci_only?: boolean;
      is_enabled?: boolean;
      retired_at?: string | null;
    }
  >();

  /**
   * The account's default runner pool, so a row only says where it ran when
   * that is not where the default would have sent it.
   */
  @state()
  private accountDefaultPool: string | null = null;

  /**
   * The list's table model: which columns exist, which are on, in what order,
   * how wide, and how the page in view is sorted.
   *
   * The page holds no sort state of its own any more. A page is a window on a
   * larger set, so the model starts with no sort at all (the order the server
   * sent, newest first) and only reorders when a header is clicked; the column
   * layout is remembered per operator, the sort is not.
   */
  private readonly table = new ListTable<FlowExecution>(this, {
    listId: 'flow-executions',
    getRowId: (execution) => execution.id,
    columns: this.buildColumns(),
  });

  @state() private mobileTableExpanded = false;
  @state() private narrowViewport = false;
  private viewportSubscription?: NarrowViewportSubscription;

  constructor() {
    super();
    // Keep viewport ownership separate from the execution request lifecycle.
    this.addController({
      hostConnected: () => {
        this.viewportSubscription = subscribeNarrowViewport((narrow) => {
          this.narrowViewport = narrow;
        });
        this.narrowViewport = this.viewportSubscription.matches;
      },
      hostDisconnected: () => this.viewportSubscription?.disconnect(),
    });
  }

  private searchDebounceId?: number;

  @state()
  private currentPage = 1;

  @state()
  private pageSize = 25;

  @state()
  private hasNextPage = false;

  /** Clock the Duration column of running rows is measured against. */
  @state()
  private durationNow: Date = new Date();

  /** Set when the executions fetch failed, so the page says so. */
  @state()
  private loadError: string | null = null;

  private durationTickIntervalId?: number;

  private unsubscribe?: () => void;
  /** The connection-state listener, kept so it can be dropped on disconnect. */
  private unsubscribeState?: () => void;

  private requestGeneration = 0;
  private executionsAbort?: AbortController;
  private liveRefreshTimer?: number;
  private liveRefreshQueued = false;

  /** Shared by the catalogue, pool and prompts across ordinary page reads. */
  private access = new AbortController();
  @state() private retrying?: FlowExecution;
  private retryAllowed = () => false;
  private unbindApi?: () => void;
  private viewer?: { id: string; account_id: string };

  /** Set before connection by the frame; the new console mounts grouped Runs. */
  consoleSession?: FlowListSession;
  @state() private grouped?: FlowListSession;
  @state() private classicPermissions?: string[] | null;
  private listPath = '';
  private accessGeneration = 0;
  private unbindAccess?: () => void;

  private get canViewFlows(): boolean {
    return (
      this.classicPermissions !== undefined &&
      !this.consoleSession?.cache.disposed &&
      hasPermission(this.classicPermissions, 'view_flows')
    );
  }

  private get canViewCost(): boolean {
    return (
      this.canViewFlows &&
      hasPermission(this.classicPermissions, 'view_cost') &&
      !this.executions.some((row) => row.cost_withheld)
    );
  }

  protected willUpdate(): void {
    // The shell replaces the cache whenever access changes. Recreate the
    // grouped page so no visited rows or sort state cross that boundary.
    if (!this.consoleSession?.cache.disposed) return;
    const session = currentConsoleSession();
    if (session?.enabled && this.grouped) {
      this.consoleSession = this.grouped = session;
    } else if (
      !this.grouped &&
      session &&
      !session.enabled &&
      session.cache.scope.account === this.consoleSession.cache.scope.account &&
      session.cache.scope.effectivePerson ===
        this.consoleSession.cache.scope.effectivePerson &&
      session.cache.scope.person === this.consoleSession.cache.scope.person
    ) {
      this.startClassic(session);
    }
  }

  async connectedCallback(): Promise<void> {
    super.connectedCallback();
    this.listPath = location.pathname;
    const generation = ++this.accessGeneration;
    // Wait for the frame's choice on a cold load, as the Flows list does.
    const session = this.consoleSession ?? (await resolvedFlowListSession());
    if (!this.isConnected || generation !== this.accessGeneration) return;
    if (session?.enabled) {
      this.consoleSession = this.grouped = session;
      return;
    }
    this.unbindApi = onApiCachesInvalidated((reason) => {
      if (reason !== 'refresh') this.scopeChanged();
    });
    if (session) {
      this.startClassic(session);
      return;
    }

    // Classic can have a verified membership without a preference scope.
    // Never turn a missing profile into the explicit null used by OSS.
    this.unbindAccess = subscribeConsolePreferences((change) => {
      if (change === 'reset') this.scopeChanged();
    });
    const frame = preparedConsoleFrame();
    const user = frame
      ? frame.profile
      : await getUserProfile().catch(() => null);
    if (!this.isConnected || generation !== this.accessGeneration) return;
    if (hasConsoleIdentity(user))
      this.viewer = { id: user.id, account_id: user.account_id };
    this.classicPermissions =
      hasConsoleIdentity(user) && !user.enroll_only ? user.permissions : [];
    this.startClassic();
  }

  private startClassic(session?: FlowListSession): void {
    if (session) {
      this.consoleSession = session;
      this.classicPermissions = session.permissions;
      this.viewer = {
        id: session.cache.scope.effectivePerson,
        account_id: session.cache.scope.account,
      };
      this.unbindAccess = session.cache.onDispose(this.scopeChanged);
    }
    if (!this.canViewFlows) return;
    this.retryAllowed = bindRetryAccess(this.classicPermissions);
    this.applyQueryParams();
    if (this.access.signal.aborted) this.access = new AbortController();
    this.connectWebSocket();
    void this.loadExecutions();
    void this.loadFilterSources(this.access.signal);
  }

  private readonly scopeChanged = (): void => {
    this.clearClassic();
    this.flowIdFilter = null;
    this.searchQuery = '';
    clearFlowExecutionFilters();
    this.writeFiltersToUrl();
  };

  /** A refused list may only recover after a fresh check of the same viewer. */
  private async verifyRetry(signal: AbortSignal): Promise<boolean> {
    const response = await fetchWithAuth(REST_API_PREFIX + '/auth/users/me', {
      cache: 'no-store',
      signal,
    });
    if (!response.ok)
      throw new ApiError('Could not verify access.', response.status);
    const user: UserProfile = await response.json();
    if (signal.aborted) return false;
    if (
      !hasConsoleIdentity(user) ||
      user.enroll_only ||
      user.id !== this.viewer?.id ||
      user.account_id !== this.viewer.account_id
    ) {
      this.scopeChanged();
      return false;
    }
    const session = this.consoleSession;
    if (
      !hasPermission(user.permissions, 'view_flows') ||
      (session &&
        (session.cache.disposed ||
          !hasPermission(session.permissions, 'view_flows')))
    ) {
      this.loadError = 'You cannot see runs in this scope.';
      return false;
    }
    // A cached frame cannot restore permissions that the fresh profile lost.
    this.classicPermissions =
      !session || session.permissions === null
        ? user.permissions
        : session.permissions.filter((permission) =>
            hasPermission(user.permissions, permission)
          );
    this.retryAllowed = bindRetryAccess(this.classicPermissions);
    return true;
  }

  /** `?status=FAILED&flow_id=<id>` preselects the filters on entry. */
  private applyQueryParams(): void {
    const params = new URLSearchParams(window.location.search);
    const page = Number(params.get('page'));
    const size = Number(params.get('size'));
    if ([25, 50, 100].includes(size)) this.pageSize = size;
    if (Number.isInteger(page) && page > 0 && page <= 1_000_000)
      this.currentPage = page;
    const status = params.get('status');
    const hasUrlFilters =
      status !== null ||
      params.has('skipped') ||
      params.has('flow') ||
      params.has('flow_id') ||
      params.has('q') ||
      params.has('range');
    if (hasUrlFilters) {
      this.applyExplicitQueryParams(params, status);
      return;
    }
    const stored = loadFlowExecutionFilters();
    if (!stored || isDefaultFlowExecutionFilters(stored)) return;
    // A stored visit keeps the range the operator left, including 30d.
    // Only a deep link with status or flow and no range opens on All.
    this.statusFilter = stored.status;
    this.flowIdFilter = stored.flow;
    this.range = stored.range;
    this.searchQuery = stored.q;
    this.hideSkipped = stored.hideSkipped;
    this.writeFiltersToUrl();
  }

  /** URL params win over storage so Attention and Overview links stay exact. */
  private applyExplicitQueryParams(
    params: URLSearchParams,
    status: string | null
  ): void {
    if (status) {
      const upper = status.toUpperCase();
      // TIMED_OUT is the other spelling of a timed-out run; one option
      // covers both.
      const normalized =
        status.toLowerCase() === 'all'
          ? 'all'
          : upper === 'TIMED_OUT'
            ? 'TIMEOUT'
            : upper;
      if ((FLOW_EXECUTION_STATUSES as readonly string[]).includes(normalized)) {
        this.statusFilter = normalized;
      }
    }
    // `?skipped=shown` is the toggle turned off; anything else keeps it on.
    this.hideSkipped = params.get('skipped') !== 'shown';
    // `?flow=` is what the flow page links with, `?flow_id=` what Attention
    // and the Overview inventory link with. Both mean the same filter.
    this.flowIdFilter = params.get('flow_id') || params.get('flow');
    const search = params.get('q');
    if (search) {
      this.searchQuery = search.slice(0, FLOW_EXECUTION_QUERY_MAX);
    }
    const range = params.get('range');
    if (range && RANGE_OPTIONS.some((option) => option.value === range)) {
      this.range = range;
    } else if (this.flowIdFilter || status) {
      // A deep link points at a run somebody wants to see. A 30d default
      // could hide exactly that run, so a filtered entry opens on All.
      this.range = 'all';
    }
  }

  private currentFilters(): FlowExecutionListFilters {
    const status = (FLOW_EXECUTION_STATUSES as readonly string[]).includes(
      this.statusFilter
    )
      ? this.statusFilter
      : DEFAULT_FLOW_EXECUTION_FILTERS.status;
    const range = RANGE_OPTIONS.some((option) => option.value === this.range)
      ? this.range
      : DEFAULT_FLOW_EXECUTION_FILTERS.range;
    return {
      status: status as FlowExecutionListFilters['status'],
      flow: this.flowIdFilter || null,
      range: range as FlowExecutionListFilters['range'],
      q: this.searchQuery.slice(0, FLOW_EXECUTION_QUERY_MAX),
      hideSkipped: this.hideSkipped,
    };
  }

  /** Any control off its default, so Reset filters has something to undo. */
  private get filtersActive(): boolean {
    return !isDefaultFlowExecutionFilters(this.currentFilters());
  }

  /**
   * Remember the filters and put them on the URL.
   *
   * A refresh and the back button then show the same list. Defaults are
   * removed from both places.
   */
  private persistFilters(): void {
    const filters = this.currentFilters();
    this.searchQuery = filters.q;
    if (isDefaultFlowExecutionFilters(filters)) {
      clearFlowExecutionFilters();
    } else {
      saveFlowExecutionFilters(filters);
    }
    this.writeFiltersToUrl();
  }

  /** Mirror the filters into the URL the way the flow select already did. */
  private writeFiltersToUrl(): void {
    // A refusal or scope reset can arrive between navigation and disconnect.
    if (!this.isConnected || location.pathname !== this.listPath) return;
    const filters = this.currentFilters();
    const url = new URL(window.location.href);
    url.searchParams.delete('flow');
    url.searchParams.delete('at');
    if (this.currentPage > 1)
      url.searchParams.set('page', String(this.currentPage));
    else url.searchParams.delete('page');
    if (this.pageSize !== 25)
      url.searchParams.set('size', String(this.pageSize));
    else url.searchParams.delete('size');
    if (filters.status === 'all') {
      url.searchParams.delete('status');
    } else {
      url.searchParams.set('status', filters.status);
    }
    if (filters.flow) {
      url.searchParams.set('flow_id', filters.flow);
    } else {
      url.searchParams.delete('flow_id');
    }
    if (filters.q) {
      url.searchParams.set('q', filters.q);
    } else {
      url.searchParams.delete('q');
    }
    if (filters.hideSkipped) {
      url.searchParams.delete('skipped');
    } else {
      url.searchParams.set('skipped', 'shown');
    }
    // A status or flow link with no range opens on All. Write the range
    // whenever any filter is set so a refresh does not widen a stored 30d.
    if (isDefaultFlowExecutionFilters(filters)) {
      url.searchParams.delete('range');
    } else {
      url.searchParams.set('range', filters.range);
    }
    try {
      window.history.replaceState(window.history.state, '', url.toString());
    } catch {
      // Safari throws SecurityError after about 100 history writes in 30s.
      // The list still uses the filters; the next successful write catches up.
    }
  }

  /** Back to the page defaults, including storage and the URL. */
  private resetFilters(): void {
    this.statusFilter = DEFAULT_FLOW_EXECUTION_FILTERS.status;
    this.flowIdFilter = DEFAULT_FLOW_EXECUTION_FILTERS.flow;
    this.flowNameFilter = null;
    this.range = DEFAULT_FLOW_EXECUTION_FILTERS.range;
    this.searchQuery = DEFAULT_FLOW_EXECUTION_FILTERS.q;
    this.hideSkipped = DEFAULT_FLOW_EXECUTION_FILTERS.hideSkipped;
    this.currentPage = 1;
    clearFlowExecutionFilters();
    this.writeFiltersToUrl();
    void this.loadExecutions();
  }

  /**
   * The two lists the bar needs: the flows to name in the select, and the
   * account default pool the runner chip is measured against. Neither is
   * worth failing the page over, so both fall back to "not known".
   */
  private async loadFilterSources(signal: AbortSignal): Promise<void> {
    try {
      const { flows } = await getAllFlowSummaries({ signal });
      if (signal.aborted) return;
      const loaded = (Array.isArray(flows) ? flows : []).filter(
        (flow) => flow && flow.id
      );
      this.flowMap = new Map(
        loaded.map((flow) => [
          String(flow.id),
          {
            id: String(flow.id),
            name: flow.name,
            agent_type: flow.agent_type,
            ai_model_name: flow.ai_model_name,
            ci_only: flow.ci_only,
            is_enabled: flow.is_enabled,
            retired_at: flow.retired_at,
          },
        ])
      );
      this.flowOptions = loaded
        .map((flow) => ({
          id: String(flow.id),
          name: String(flow.name || 'Unnamed flow'),
        }))
        .sort((a, b) => a.name.localeCompare(b.name));
      if (this.flowIdFilter && !this.flowNameFilter) {
        this.flowNameFilter =
          this.flowOptions.find((flow) => flow.id === this.flowIdFilter)
            ?.name || this.flowNameFilter;
      }
    } catch {
      if (signal.aborted) return;
      this.flowOptions = [];
      this.flowMap = new Map();
    }
    try {
      const account = await getAccountOrganization(signal);
      if (signal.aborted) return;
      this.accountDefaultPool = account?.default_runner_pool ?? null;
    } catch {
      if (signal.aborted) return;
      this.accountDefaultPool = null;
    }
  }

  /** The instant the range pill means, or undefined for All. */
  private get startedAfter(): string | undefined {
    const option = RANGE_OPTIONS.find((entry) => entry.value === this.range);
    if (!option || option.days <= 0) return undefined;
    return new Date(
      Date.now() - option.days * 24 * 60 * 60 * 1000
    ).toISOString();
  }

  /**
   * A failure here used to be an unhandled rejection: it skipped
   * `connectWebSocket()` on entry, left the page without live updates for the
   * session, and rendered "No executions found" over a list that may be full.
   * The error is caught, shown, and retryable instead.
   */
  async loadExecutions(): Promise<void> {
    if (
      !this.isConnected ||
      this.grouped ||
      (!this.canViewFlows && !this.loadError)
    )
      return;
    if (!localStorage.getItem('accessToken')) {
      this.scopeChanged();
      return;
    }
    const generation = ++this.requestGeneration;
    this.executionsAbort?.abort();
    const controller = new AbortController();
    this.executionsAbort = controller;
    // An explicit filter/page read covers invalidations queued before it.
    this.liveRefreshQueued = false;
    window.clearTimeout(this.liveRefreshTimer);
    this.liveRefreshTimer = undefined;
    try {
      if (
        this.access.signal.aborted &&
        !(await this.verifyRetry(controller.signal))
      )
        return;
      if (!this.canViewFlows || generation !== this.requestGeneration) return;
      const page = await getFlowExecutionsPage({
        limit: this.pageSize + 1,
        skip: (this.currentPage - 1) * this.pageSize,
        status: flowExecutionStatusQuery(this.statusFilter),
        excludeStatus: flowExecutionExcludeQuery(this.currentFilters()),
        flowId: this.flowIdFilter || undefined,
        search: this.searchQuery.trim() || undefined,
        startedAfter: this.startedAfter,
        signal: controller.signal,
      });
      if (generation !== this.requestGeneration || !this.canViewFlows) return;
      const allowed =
        hasPermission(this.classicPermissions, 'view_cost') &&
        !page.rows.some((row) => row.cost_withheld);
      if (!allowed) this.clearUsageSort();
      if (this.access.signal.aborted) {
        this.access = new AbortController();
        this.connectWebSocket();
        void this.loadFilterSources(this.access.signal);
      }
      const rows = page.rows;
      this.totalCount = page.total;
      this.loadError = null;
      this.hasNextPage = rows.length > this.pageSize;
      this.executions = rows
        .slice(0, this.pageSize)
        .map((row) => visibleExecution(row, allowed));
      const at = new URLSearchParams(location.search).get('at');
      if (at && !this.restoredRow) {
        this.restoredRow = true;
        void this.updateComplete.then(() => {
          if (generation !== this.requestGeneration) return;
          const links =
            this.renderRoot.querySelectorAll<HTMLAnchorElement>('a.row-link');
          for (const link of links) {
            if (link.dataset.execution === at && link.getClientRects().length) {
              link.focus({ preventScroll: true });
              link.scrollIntoView({ block: 'center' });
              break;
            }
          }
        });
      }
      this.flowNameFilter = this.flowIdFilter
        ? this.executions.find((execution) => execution.flow_name)?.flow_name ||
          this.flowNameFilter
        : null;
      this.syncDurationTicker();
    } catch (error) {
      if (generation !== this.requestGeneration) return;
      if (!localStorage.getItem('accessToken')) {
        this.scopeChanged();
        return;
      }
      if (error instanceof ApiError && [401, 403].includes(error.status)) {
        this.clearClassic(false);
        this.writeFiltersToUrl();
        this.loadError =
          error.status === 401
            ? 'Sign in again to view executions.'
            : 'You do not have access to these executions.';
        return;
      }
      console.error('Failed to load flow executions:', error);
      this.loadError = 'Could not load the executions.';
      if (error instanceof Error && error.message) {
        this.loadError += ' ' + error.message;
      }
      this.hasNextPage = false;
      this.syncDurationTicker();
    } finally {
      if (generation === this.requestGeneration) {
        this.executionsAbort = undefined;
        if (this.liveRefreshQueued) this.scheduleLiveRefresh();
      }
    }
  }

  /** Collapse a burst, retaining a refresh for events received during a read. */
  private scheduleLiveRefresh(): void {
    if (!this.isConnected || this.access.signal.aborted) return;
    this.liveRefreshQueued = true;
    if (this.executionsAbort || this.liveRefreshTimer !== undefined) return;
    this.liveRefreshTimer = window.setTimeout(() => {
      this.liveRefreshTimer = undefined;
      void this.loadExecutions();
    }, 150);
  }

  private clearFlowFilter(): void {
    this.setFlowFilter(null);
  }

  /** The All flows select, and the deep links that preselect one flow. */
  private setFlowFilter(flowId: string | null): void {
    this.flowIdFilter = flowId;
    this.flowNameFilter = flowId
      ? this.flowOptions.find((flow) => flow.id === flowId)?.name || null
      : null;
    this.currentPage = 1;
    this.persistFilters();
    void this.loadExecutions();
  }

  /**
   * Typing asks the server, because a page of 25 rows cannot answer "where
   * is that run" for an account with thousands. One request per pause.
   */
  private handleSearchChange(value: string): void {
    this.searchQuery = value.slice(0, FLOW_EXECUTION_QUERY_MAX);
    if (this.searchDebounceId !== undefined) {
      clearTimeout(this.searchDebounceId);
    }
    // Storage and the URL wait for the same pause as the request. A
    // replaceState per character trips Safari's history throttle, and a
    // throw there used to skip re-arming this timer.
    this.searchDebounceId = window.setTimeout(() => {
      this.searchDebounceId = undefined;
      this.currentPage = 1;
      this.persistFilters();
      void this.loadExecutions();
    }, SEARCH_DEBOUNCE_MS);
  }

  private setRange(range: string): void {
    this.range = range;
    this.currentPage = 1;
    this.persistFilters();
    void this.loadExecutions();
  }

  get filteredExecutions(): FlowExecution[] {
    return this.executions;
  }

  /** The page's rows in the order the header says they are in. */
  get paginatedExecutions(): FlowExecution[] {
    // `filteredExecutions` hands back the same array until a fetch replaces
    // it, and the setter compares by reference, so handing it over on every
    // read costs nothing and there is no second place that can forget to.
    this.table.data = this.filteredExecutions;
    return this.table.rows;
  }

  /**
   * The columns of the executions list, in their declared order.
   *
   * Widths are declared here rather than in CSS because they are model state
   * now: a drag on a header writes one back, and the cell takes whichever the
   * operator is owed. Subject declares none on purpose, so it absorbs what the
   * fixed columns leave over inside the fixed table layout.
   */
  private buildColumns(): Array<ListColumn<FlowExecution>> {
    const text = (value: string | null | undefined) => (value || '').trim();
    const startedAt = (row: FlowExecution) =>
      parseUTCDate(row.start_time).getTime() || 0;
    const durationOf = (row: FlowExecution) => {
      const end = row.end_time
        ? parseUTCDate(row.end_time).getTime()
        : Date.now();
      const start = startedAt(row);
      return start ? end - start : 0;
    };
    const tokenCell = (
      row: FlowExecution,
      count: (usage: GatewayTokenUsage | null) => number
    ) => {
      const usage = row.token_usage || null;
      if (!usage) return '-';
      return formatTokenCount(count(usage));
    };
    return [
      {
        id: 'flow',
        header: 'Flow',
        width: 176,
        // A list of runs with no flow to attribute them to is a list of
        // nothing, so this column cannot be switched off.
        hideable: false,
        cellClass: 'flow-cell',
        value: (row) => text(row.flow_name),
        cell: (row) => html`
          <a
            class="row-link"
            @pointerdown=${isNewConsole() ? pressConsoleLink : nothing}
            data-execution=${row.id}
            @click=${(event: MouseEvent) => this.rememberRow(event, row.id)}
            href=${this.executionUrl(row)}
            >${row.flow_name || 'Unnamed flow'}</a
          >
          <!-- Where it ran, only when that is news: see
               shouldShowRunnerKind. -->
          ${
            shouldShowRunnerKind(row.runner, this.accountDefaultPool)
              ? renderExecutionRunnerKind(row.runner)
              : nothing
          }
        `,
      },
      {
        id: 'subject',
        header: 'Subject',
        minWidth: 200,
        // No width and no resize handle: this is the column that takes what
        // the others leave, which is how the table fits its wrapper.
        resizable: false,
        hideable: false,
        cellClass: 'subject-cell',
        value: (row) => text(row.trigger_subject),
        // A skip says under its subject how many ticks it folds and why
        // (#2541): the status column is too narrow for a sentence.
        cell: (row) =>
          html`${renderExecutionSubject(row)}${renderPrecheckSkipLine(row)}`,
      },
      {
        id: 'status',
        header: 'Status',
        width: 96,
        value: (row) => text(row.status),
        cell: (row) => this.renderStatusCell(row),
      },
      {
        id: 'started',
        header: 'Started',
        width: 76,
        sort: 'number',
        cellClass: 'started-cell',
        value: (row) => startedAt(row),
        cellTitle: (row) => formatUTCDateTime(row.start_time),
        cell: (row) => formatRelativeTime(row.start_time),
      },
      {
        id: 'duration',
        header: 'Duration',
        // Tuned to the widest live label the console expects to show in
        // practice, "Running · 999h 59m" (~131px at the 14px tabular-nums,
        // plus the cell's 8px padding on each side). `formatDurationBetween`
        // has no hour cap, so a longer span is deliberately clipped by the
        // cell ellipsis rather than treated as a formatter bound. Finished
        // labels ("4m 32s") are far narrower.
        width: 152,
        sort: 'number',
        cellClass: 'duration-cell',
        value: (row) => durationOf(row),
        cell: (row) => {
          const label = executionDurationText(row, this.durationNow) || '-';
          // The span gives the layout test the text box to measure; the
          // cell's ellipsis already clips the row when an operator drags the
          // column narrower.
          return html`<span class="duration-text">${label}</span>`;
        },
        cellTitle: (row) => executionDurationText(row, this.durationNow) || '-',
      },
      {
        id: 'model',
        header: 'Agent / model',
        width: 150,
        cellClass: 'model-cell',
        value: (row) => text(row.model_alias),
        // No provider column here, so the alias prints once: the cell used to
        // read "deepseek/deepseek-v4-pro deepseek".
        cell: (row) =>
          renderExecutionModel(row, {
            aliasOnly: true,
            harness: row.agent_type
              ? flowRuntimeLabel(row.agent_type)
              : undefined,
          }),
      },
      {
        id: 'tools',
        header: 'Tool calls',
        width: 64,
        numeric: true,
        sort: 'number',
        value: (row) => row.tool_calls_count || 0,
        cell: (row) => (row.tool_calls_count || 0).toLocaleString(),
      },
      // Tokens is a composite column: the total is what a list needs to
      // compare runs, and the parts it is made of are one checkbox away, each
      // sortable on its own. Total-only in the list matches what the agents
      // and flows tables settled on.
      {
        id: 'tokens',
        header: 'Tokens',
        pickerLabel: 'Total',
        group: 'Tokens',
        available: () => this.canViewCost,
        width: 92,
        numeric: true,
        sort: 'number',
        value: (row) => totalTokensOf(row.token_usage),
        cell: (row) =>
          html`<token-figures
            total-only
            .usage=${row.token_usage || null}
          ></token-figures>`,
      },
      {
        id: 'tokens-in',
        header: 'In',
        pickerLabel: 'Input',
        group: 'Tokens',
        available: () => this.canViewCost,
        width: 72,
        numeric: true,
        sort: 'number',
        visible: false,
        value: (row) => inputTokensOf(row.token_usage),
        cell: (row) => tokenCell(row, inputTokensOf),
      },
      {
        id: 'tokens-out',
        header: 'Out',
        pickerLabel: 'Output',
        group: 'Tokens',
        available: () => this.canViewCost,
        width: 72,
        numeric: true,
        sort: 'number',
        visible: false,
        value: (row) => outputTokensOf(row.token_usage),
        cell: (row) => tokenCell(row, outputTokensOf),
      },
      {
        id: 'tokens-cached',
        header: 'Cached',
        pickerLabel: 'Cached',
        group: 'Tokens',
        available: () => this.canViewCost,
        width: 84,
        numeric: true,
        sort: 'number',
        visible: false,
        // Unknown is not zero: a provider that reports no cache fields has
        // not told us that nothing hit, so the cell says nothing.
        value: (row) => cacheSplitOf(row.token_usage)?.hit ?? 0,
        cellTitle: (row) => {
          const rate = formatCacheHitRate(cacheSplitOf(row.token_usage)?.ratio);
          return rate ? `${rate} cache hit rate` : undefined;
        },
        cell: (row) => this.renderCachedCell(row),
      },
      {
        id: 'cost',
        available: () => this.canViewCost,
        header: '$ est.',
        width: 60,
        numeric: true,
        sort: 'number',
        value: (row) => row.estimated_cost ?? null,
        cell: (row) => {
          if (
            row.estimated_cost === 0 &&
            row.cost_priced_at &&
            !row.cost_is_partial
          )
            return '$0.00';
          const amount = formatEstimatedCost(row.estimated_cost);
          return row.cost_is_partial ? amount + ' (partial)' : amount;
        },
      },
    ];
  }

  /** The "Hide skipped" switch. Persisted like the other filters. */
  setHideSkipped(hide: boolean) {
    this.hideSkipped = hide;
    this.currentPage = 1;
    this.persistFilters();
    void this.loadExecutions();
  }

  setStatusFilter(status: string) {
    this.statusFilter = status;
    this.currentPage = 1; // Reset to first page when filter changes
    this.persistFilters();
    void this.loadExecutions();
  }

  /** The shared pager's page change; pages are 1-based here. */
  goToPage(page: number) {
    if (page < 1) return;
    this.currentPage = page;
    this.writeFiltersToUrl();
    void this.loadExecutions();
  }

  connectWebSocket() {
    // Subscribe before reading so events during the initial request are kept.
    this.unsubscribe?.();
    this.unsubscribe = unifiedWebSocketManager.subscribe(
      'flow_executions',
      (message: any) => this.handleWebSocketMessage(message)
    );

    // Track connection state. The unsubscribe is kept: dropping it leaked a
    // listener holding this view for every connect.
    this.unsubscribeState?.();
    this.wsConnected = unifiedWebSocketManager.getState() === 'connected';
    this.wsWasConnected ||= this.wsConnected;
    this.unsubscribeState = unifiedWebSocketManager.onStateChange((state) => {
      const wasConnected = this.wsConnected;
      this.wsConnected = state === 'connected';
      if (this.wsConnected) {
        if (!wasConnected) this.scheduleLiveRefresh();
        this.wsWasConnected = true;
      }
    });
  }

  private clearUsageSort(): void {
    this.table.setSorting(
      this.table.sorting.filter(
        ({ id }) => id !== 'cost' && !id.startsWith('tokens')
      )
    );
  }

  handleWebSocketMessage(message: any) {
    // Handle status updates
    if (message.type === 'status_update' && message.execution_id) {
      const executionIndex = this.executions.findIndex(
        (exec) => exec.id === message.execution_id
      );

      if (executionIndex >= 0) {
        const row = this.executions[executionIndex]!;
        if (
          !message.payload ||
          (message.flow_id && message.flow_id !== row.flow_id) ||
          (message.payload?.flow_id &&
            message.payload.flow_id !== row.flow_id) ||
          (message.payload?.execution_id &&
            message.payload.execution_id !== row.id)
        )
          return;
        if (message.payload.cost_withheld) {
          this.clearUsageSort();
          this.executions = this.executions.map((item) =>
            visibleExecution(item, false)
          );
        }
        if (!message.payload.status) return;
        // Update existing execution
        const updated = [...this.executions];
        updated[executionIndex] = {
          ...updated[executionIndex],
          status: message.payload.status,
          ...(message.payload.end_time && {
            end_time: message.payload.end_time,
          }),
        };
        // Maintain sort order after update
        this.executions = updated.sort(
          (a, b) =>
            parseUTCDate(b.start_time).getTime() -
            parseUTCDate(a.start_time).getTime()
        );
        this.syncDurationTicker();
      }
      // A changed status can move the row out of the active filter, change
      // aggregates, or race a list response that still has the old status.
      this.scheduleLiveRefresh();
    }

    // Handle new executions
    if (message.type === 'execution_started' && message.payload) {
      this.scheduleLiveRefresh();
    }
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.unbindApi?.();
    this.clearClassic();
    this.consoleSession = this.grouped = undefined;
  }

  private clearClassic(dispose = true): void {
    if (dispose) {
      this.unbindAccess?.();
      this.unbindAccess = undefined;
      this.viewer = undefined;
    }
    this.accessGeneration++;
    this.classicPermissions = [];
    this.loadError = null;
    this.access.abort();
    this.executions = [];
    this.table.data = [];
    this.table.setSorting([]);
    this.mobileTableExpanded = false;
    this.flowNameFilter = null;
    this.accountDefaultPool = null;
    this.flowOptions = [];
    this.flowMap.clear();
    this.retrying = undefined;
    this.totalCount = null;
    this.currentPage = 1;
    this.hasNextPage = false;
    this.restoredRow = false;
    this.wsConnected = false;
    this.wsWasConnected = false;
    this.requestGeneration += 1;
    this.executionsAbort?.abort();
    this.executionsAbort = undefined;
    window.clearTimeout(this.liveRefreshTimer);
    this.liveRefreshTimer = undefined;
    this.liveRefreshQueued = false;
    this.stopDurationTicker();
    if (this.searchDebounceId !== undefined) {
      clearTimeout(this.searchDebounceId);
      this.searchDebounceId = undefined;
    }
    // Unsubscribe from flow execution updates
    this.unsubscribe?.();
    this.unsubscribe = undefined;
    this.unsubscribeState?.();
    this.unsubscribeState = undefined;
  }

  /**
   * The Duration column counts up on its own while a run is live, and the
   * timer exists only while there is something to count: a page of finished
   * runs leaves no interval behind.
   */
  private syncDurationTicker(): void {
    const hasRunningRow = this.executions.some((execution) =>
      RUNNING_STATUSES.has(execution.status)
    );
    if (hasRunningRow) {
      if (this.durationTickIntervalId === undefined) {
        this.durationTickIntervalId = window.setInterval(() => {
          this.durationNow = new Date();
        }, DURATION_TICK_MS);
      }
    } else {
      this.stopDurationTicker();
    }
  }

  private stopDurationTicker(): void {
    if (this.durationTickIntervalId !== undefined) {
      clearInterval(this.durationTickIntervalId);
      this.durationTickIntervalId = undefined;
    }
  }

  private restoredRow = false;

  private rememberRow(event: MouseEvent, id: string): void {
    if (
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey ||
      event.button !== 0
    )
      return;
    const url = new URL(location.href);
    url.searchParams.set('at', id);
    history.replaceState(history.state, '', url);
  }

  private executionUrl(execution: FlowExecution): string {
    return router.urlForPath(
      consoleHref(`/console/flows/executions/${execution.id}`)
    );
  }

  /**
   * The whole row is clickable, but the flow name and the subject link are
   * real anchors, so cmd-click and middle-click keep working. Clicks that
   * started inside a link or the kebab are left alone.
   */
  private handleRowClick(event: MouseEvent, execution: FlowExecution): void {
    if (event.defaultPrevented) return;
    if (
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.button !== 0
    ) {
      return;
    }
    for (const node of event.composedPath()) {
      if (!(node instanceof HTMLElement)) continue;
      if (node.tagName === 'TR') break;
      const tag = node.tagName.toLowerCase();
      if (
        tag === 'a' ||
        tag === 'sl-button' ||
        tag === 'sl-icon-button' ||
        tag === 'sl-menu-item' ||
        tag === 'resource-actions'
      ) {
        return;
      }
    }
    this.rememberRow(event, execution.id);
    window.location.href = this.executionUrl(execution);
  }

  /**
   * What this run offers, from the one registry the execution page reads
   * (`src/actions/flow-execution-actions.ts`). Open session used to be on
   * every row, including runs that never opened one, which lands on a search
   * with no results.
   */
  private getRowActions(execution: FlowExecution): ResourceAction[] {
    return actionsFor('flow-execution', execution, {
      includeOpen: true,
      permissions: this.classicPermissions,
      canExecute: this.retryAllowed(),
      missingFlow: !this.flowMap.has(execution.flow_id),
      busy: !!this.retrying,
      readOnlyReview: this.flowMap.get(execution.flow_id)?.ci_only,
      // From the list, the run's own transcript is the conversation, one page
      // closer than the sessions list.
      sessionHref: () => `${this.executionUrl(execution)}?tab=transcript`,
      onCancel: () => void this.cancelExecution(execution),
      onRetry: this.retryAllowedForFlow(execution)
        ? () => void this.retryExecution(execution)
        : undefined,
    });
  }

  /**
   * Stopping a run destroys work in progress and cannot be undone from here,
   * which is exactly the kind of thing the console asks about first.
   */
  private async cancelExecution(execution: FlowExecution): Promise<void> {
    if (!this.executions.includes(execution)) return;
    const { signal } = this.access;
    const confirmed = await confirmStopExecution(execution, signal);
    if (!confirmed || signal.aborted || !this.executions.includes(execution))
      return;

    try {
      await sendCommandToExecution(execution.id, 'stop');
      if (signal.aborted || !this.executions.includes(execution)) return;
      // Say so at once: a run stopped before it was ever dispatched has no
      // runtime to publish a status update, so waiting for one leaves the row
      // reading PENDING until a reload.
      this.executions = this.executions.map((row) =>
        row.id === execution.id ? { ...row, status: 'STOPPED' } : row
      );
      await this.loadExecutions();
    } catch (error) {
      if (signal.aborted) return;
      this.showToast(
        error instanceof Error ? error.message : 'Could not cancel the run'
      );
    }
  }

  private retryAllowedForFlow(run: FlowExecution): boolean {
    const flow = this.flowMap.get(run.flow_id);
    return (
      !flow?.retired_at && (!isManualRepair(run) || flow?.is_enabled !== false)
    );
  }

  private async retryExecution(execution: FlowExecution): Promise<void> {
    const { signal } = this.access;
    const flow = this.flowMap.get(execution.flow_id);
    const allowed = this.retryAllowed;
    if (!flow || this.retrying) return;
    this.retrying = execution;
    try {
      await retryDisplayedRun(execution, flow, {
        signal,
        current: () =>
          this.isConnected &&
          location.pathname === this.listPath &&
          this.canViewFlows &&
          this.retryAllowed === allowed &&
          allowed() &&
          this.executions.includes(execution) &&
          this.flowMap.get(execution.flow_id) === flow &&
          this.retryAllowedForFlow(execution),
        readOnly: () => !!flow.ci_only,
        open: (id) => {
          window.location.href = router.urlForPath(
            consoleHref(`/console/flows/executions/${id}`)
          );
        },
        fail: (message) => this.showToast(message),
        refresh: () => void this.loadExecutions(),
      });
    } finally {
      if (this.retrying === execution) this.retrying = undefined;
    }
  }

  private showToast(message: string): void {
    this.dispatchEvent(
      new CustomEvent('show-toast', {
        bubbles: true,
        composed: true,
        detail: { message, variant: 'danger' },
      })
    );
  }

  /**
   * Live updates read as three states, and only the third is a fault: on,
   * off (never connected on this page), and lost (connected, then dropped).
   */
  private renderConnectionStatus() {
    const state = this.wsConnected
      ? 'live'
      : this.wsWasConnected
        ? 'dropped'
        : 'off';
    const label =
      state === 'live'
        ? 'Live updates on'
        : state === 'dropped'
          ? 'Live updates lost'
          : 'Live updates off';
    return html`
      <div class="connection-status" data-connection=${state}>
        <div class="connection-dot ${state === 'off' ? '' : state}"></div>
        <span>${label}</span>
      </div>
    `;
  }

  /**
   * A transient failure leaves the last page available with a retry above it.
   */
  private renderLoadError() {
    if (!this.loadError) return nothing;
    return html`
      <sl-alert variant="danger" open class="load-error">
        <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
        ${this.loadError}
        <sl-button
          size="small"
          class="retry-button"
          @click=${() => void this.loadExecutions()}
        >
          <sl-icon slot="prefix" name="arrow-clockwise"></sl-icon>
          Try again
        </sl-button>
        ${
          this.access.signal.aborted && this.filtersActive
            ? html`<sl-button
                variant="text"
                class="reset-filters"
                @click=${this.resetFilters}
              >
                Reset filters
              </sl-button>`
            : nothing
        }
      </sl-alert>
    `;
  }

  /**
   * Search, the flow, the status, the range, then the count: the bar the
   * Flows list established, so the two collections read as one product.
   */
  private renderToolbar() {
    return html`
      <list-toolbar
        .search=${this.searchQuery}
        searchPlaceholder="Search subject or flow"
        .views=${['list']}
        @search-change=${(event: CustomEvent) =>
          this.handleSearchChange(event.detail.value)}
      >
        <sl-select
          class="flow-filter"
          label="Flow"
          clearable
          placeholder="All flows"
          value=${this.flowIdFilter || ''}
          @sl-change=${(event: Event) => {
            const select = event.target as HTMLElement & { value: string };
            this.setFlowFilter(select.value || null);
          }}
        >
          ${this.flowOptions.map(
            (flow) => html`<sl-option value=${flow.id}>${flow.name}</sl-option>`
          )}
        </sl-select>

        <sl-select
          class="status-filter"
          label="Status"
          placeholder="Any status"
          value=${this.statusFilter === 'all' ? '' : this.statusFilter}
          @sl-change=${(event: Event) => {
            const select = event.target as HTMLElement & { value: string };
            this.setStatusFilter(select.value || 'all');
          }}
        >
          <sl-option value="">Any status</sl-option>
          ${Object.entries(FLOW_EXECUTION_STATUS_LABELS).map(
            ([value, label]) =>
              html`<sl-option value=${value}>${label}</sl-option>`
          )}
        </sl-select>
        <!-- Runs the pre-check skipped are hidden by default (#2541): a
             five-minute schedule that idles would otherwise fill the page.
             Choosing Skipped in Status shows them regardless. -->
        <sl-switch
          class="hide-skipped"
          size="small"
          data-hide-skipped
          ?checked=${this.hideSkipped}
          ?disabled=${this.statusFilter === 'SKIPPED'}
          @sl-change=${(event: Event) =>
            this.setHideSkipped((event.target as HTMLInputElement).checked)}
          >Hide skipped</sl-switch
        >
        ${
          this.filtersActive
            ? html`<button
                type="button"
                class="reset-filters"
                @click=${() => this.resetFilters()}
              >
                Reset filters
              </button>`
            : nothing
        }

        <time-range-select
          size="medium"
          ariaLabel="Executions time range"
          .value=${this.range}
          .options=${RANGE_OPTIONS.map(({ value, label }) => ({
            value,
            label,
          }))}
          @range-change=${(event: CustomEvent) =>
            this.setRange(event.detail.value as string)}
        ></time-range-select>

        <sl-button size="small" @click=${this.loadExecutions}>
          <sl-icon name="arrow-clockwise"></sl-icon>
          Refresh
        </sl-button>

        <span slot="count">${this.resultsLabel}</span>
      </list-toolbar>
    `;
  }

  /**
   * "25 of 1,412 executions" when the server sent the total, and just what
   * is on screen when it did not: the count is never guessed.
   */
  private get resultsLabel(): string {
    const shown = this.executions.length;
    const noun = shown === 1 ? 'execution' : 'executions';
    if (this.totalCount === null || this.totalCount <= shown) {
      return `${shown.toLocaleString()} ${noun}`;
    }
    return `${shown.toLocaleString()} of ${this.totalCount.toLocaleString()} executions`;
  }

  /**
   * The list opens on the last 30 days, so an account whose last run is
   * older than that lands here. "No executions found." would read as "you
   * have none" and hide the one control that would show them, so the empty
   * state names the window and offers to drop it.
   */
  private renderEmptyState() {
    const activeWindow = RANGE_OPTIONS.find(
      (option) => option.value === this.range
    )?.window;
    if (!activeWindow) {
      return html`
        <div class="empty-state">
          <sl-icon name="inbox"></sl-icon>
          <p>No executions found.</p>
        </div>
      `;
    }
    return html`
      <div class="empty-state">
        <sl-icon name="inbox"></sl-icon>
        <p>No executions in the ${activeWindow}.</p>
        <sl-button
          size="small"
          variant="text"
          class="widen-range"
          @click=${() => this.setRange('all')}
        >
          Show all time
        </sl-button>
      </div>
    `;
  }

  render() {
    if (this.grouped)
      return keyed(
        this.grouped.cache,
        html`<console-runs-page .session=${this.grouped}></console-runs-page>`
      );
    if (!this.canViewFlows)
      return html`
        <view-header headerText="Flow executions" width="wide"></view-header>
        ${
          this.loadError
            ? this.renderLoadError()
            : this.classicPermissions === undefined
              ? nothing
              : html`<p role="alert">You cannot see runs in this scope.</p>`
        }
      `;
    const showTable = !this.narrowViewport || this.mobileTableExpanded;
    return html`
      <view-header headerText="Flow executions" width="wide"></view-header>
      <div class="column-layout wide">
        <div class="main-column">
          ${
            this.access.signal.aborted
              ? nothing
              : html`
                  ${this.renderToolbar()}
                  <div class="header-controls">
                    ${this.renderConnectionStatus()}
                  </div>
                `
          }
          ${this.renderLoadError()}
          ${
            this.paginatedExecutions.length === 0
              ? this.loadError
                ? // The error above already said what happened; "No
                  // executions found" underneath it would contradict it.
                  nothing
                : this.renderEmptyState()
              : html`
                  <div class="execution-results">
                    <button
                      type="button"
                      class="mobile-table-toggle"
                      aria-expanded=${String(this.mobileTableExpanded)}
                      aria-controls="execution-detail-table"
                      @click=${() => (this.mobileTableExpanded = !this.mobileTableExpanded)}
                    >
                      ${this.mobileTableExpanded ? 'Show summaries' : 'Show all columns and sorting'}
                    </button>
                    <div
                      id="execution-detail-table"
                      class="table-wrapper"
                      ?hidden=${!showTable}
                    >
                      ${
                        showTable
                          ? html`
                              <div class="table-scroll">
                                <table>
                                  <thead>
                                    <tr>
                                      ${renderListHeaders(this.table)}
                                      <th class="actions-cell">
                                        <div class="table-header-content">
                                          ${renderHeaderColumnPicker(this.table, false)}
                                        </div>
                                      </th>
                                    </tr>
                                  </thead>
                                  <tbody>
                                    ${this.paginatedExecutions.map((exec) =>
                                      this.renderRow(exec)
                                    )}
                                  </tbody>
                                </table>
                              </div>
                            `
                          : nothing
                      }
                    </div>
                    ${
                      !showTable
                        ? html` <div
                            class="execution-summaries"
                            aria-label="Execution summaries"
                          >
                            ${this.paginatedExecutions.map((exec) => this.renderMobileSummary(exec))}
                          </div>`
                        : nothing
                    }
                  </div>

                  <table-pagination
                    page-index=${this.currentPage - 1}
                    page-size=${this.pageSize}
                    .pageSizes=${[25, 50, 100]}
                    .total=${null}
                    page-rows=${this.executions.length}
                    ?has-next=${this.hasNextPage}
                    noun="runs"
                    @page-change=${(
                      event: CustomEvent<{ pageIndex: number }>
                    ) => this.goToPage(event.detail.pageIndex + 1)}
                    @page-size-change=${(
                      event: CustomEvent<{ pageSize: number }>
                    ) => {
                      this.pageSize = event.detail.pageSize;
                      this.goToPage(1);
                    }}
                  ></table-pagination>
                `
          }
        </div>
      </div>
    `;
  }

  private renderMobileSummary(exec: FlowExecution) {
    return html`
      <article class="execution-summary">
        <div class="execution-summary-heading">
          <a
            class="row-link"
            @pointerdown=${isNewConsole() ? pressConsoleLink : nothing}
            data-execution=${exec.id}
            @click=${(event: MouseEvent) => this.rememberRow(event, exec.id)}
            href=${this.executionUrl(exec)}
            >${exec.flow_name || 'Unnamed flow'}</a
          >
          <resource-actions
            .actions=${this.getRowActions(exec)}
            menu-only
          ></resource-actions>
        </div>
        ${this.renderStatusCell(exec)} ${renderExecutionSubject(exec)}
        ${renderPrecheckSkipLine(exec)}
        <div class="execution-summary-time">
          Started ${formatUTCDateTime(exec.start_time)} ·
          ${executionDurationText(exec, this.durationNow) || '-'}
        </div>
      </article>
    `;
  }

  private renderRow(exec: FlowExecution) {
    return html`
      <tr
        class="execution-row"
        @click=${(event: MouseEvent) => this.handleRowClick(event, exec)}
      >
        ${renderListCells(this.table, exec)}
        <td class="actions-cell">
          <div
            class="row-actions"
            @click=${(event: Event) => event.stopPropagation()}
            @keydown=${(event: Event) => event.stopPropagation()}
          >
            <resource-actions
              .actions=${this.getRowActions(exec)}
              menu-only
            ></resource-actions>
          </div>
        </td>
      </tr>
    `;
  }

  /** The status chip, the live dot, and what kind of failure it was. */
  private renderStatusCell(exec: FlowExecution) {
    // Held for the runner owner's approval: amber, like any wait on a person.
    const ownerWait = isWaitingForRunnerOwner(exec);
    const variant = ownerWait ? 'warning' : executionStatusVariant(exec.status);
    // A wait on a person is not activity: no live dot.
    const isLive = !ownerWait && RUNNING_STATUSES.has(exec.status);
    // A parked row is a status, not an activity: no live dot, and the chip
    // carries when the approval window closes rather than a running clock.
    const waitingTitle = parkedRowTitle(exec);
    return html`
      <div class="status-cell">
        ${
          isLive
            ? html`<div
                class="status-indicator ${
                  exec.status === 'PENDING' ? 'pending' : 'running'
                }"
              ></div>`
            : ''
        }
        <sl-badge
          class="chip ${variant === 'danger' ? 'solid' : ''}"
          pill
          variant=${variant}
          title=${
            exec.queued_reason === 'account_concurrency_cap'
              ? 'Queued because the account has reached its running execution limit.'
              : waitingTitle || nothing
          }
          data-testid=${
            exec.status === 'WAITING_FOR_HUMAN' ? 'waiting-chip' : nothing
          }
          >${
            ownerWait
              ? 'Waiting for runner owner'
              : executionStatusLabel(exec.status)
          }</sl-badge
        >
        <!-- "Failed" says that it broke; the category says what broke, which
             is the difference between a provider hiccup and a flow that never
             confirms it finished. -->
        ${
          // A stopped run whose category is "cancelled" said the same thing
          // twice ("Stopped" over "Cancelled"): one chip is enough (U-14).
          ['STOPPED', 'CANCELLED'].includes(exec.status) &&
          String(exec.failure_category || '').toLowerCase() === 'cancelled'
            ? nothing
            : renderFailureCategoryChip(exec.failure_category)
        }
        ${this.renderResumeLine(exec)}
      </div>
    `;
  }

  /**
   * Review/CI repair label: not a delegation child. Link the publishing
   * execution and state the chain total when the server rolled one up.
   */
  private renderResumeLine(exec: FlowExecution) {
    const resumeOf = exec.resume_of;
    const totals = this.canViewCost ? exec.resume_totals : null;
    if (!resumeOf && !totals) return nothing;
    const chain = totals
      ? html`${
          Number.isFinite(totals.total_tokens)
            ? html` · ${formatTokenCount(totals.total_tokens)}`
            : nothing
        }${
          !exec.cost_withheld
            ? html` · ${formatEstimatedCost(totals.estimated_cost)}`
            : nothing
        }`
      : nothing;
    if (resumeOf) {
      const href = router.urlForPath(
        consoleHref(`/console/flows/executions/${resumeOf}`)
      );
      return html`<div class="resume-line" data-testid="resume-line">
        Continuation of original execution
        <a href=${href} data-testid="resume-of-link">${resumeOf.slice(0, 8)}</a
        >${chain}
      </div>`;
    }
    return html`<div class="resume-line" data-testid="resume-line">
      Chain total${chain}
    </div>`;
  }

  /**
   * Cache reads, with the hit rate on the cell's `title`.
   *
   * The count is what sorts and what compares between runs; the rate is the
   * sentence about it, and it belongs where the rest of the token detail
   * already keeps its exact figures.
   */
  private renderCachedCell(exec: FlowExecution) {
    const split = cacheSplitOf(exec.token_usage || null);
    if (!split) return '-';
    return formatTokenCount(split.hit);
  }

  /** Kept for callers and tests from earlier waves. */
  getStatusVariant(status: string) {
    return executionStatusVariant(status);
  }
}
