import { memberName, ownerName } from '../../utils/member-name';
import '../../components/allowance-notice';
import { feeDetails, feeComparison, feeStyles } from './subscription-fees';
import '../../components/page-filters';
import { pageFrameStyles } from '../../styles/page-frame';
import '../../components/conversation-activity';
import { keyed } from 'lit/directives/keyed.js';
import {
  consoleHref,
  legacyConsolePath,
  consolePanel,
  spendPartTarget,
} from '../../console-route-aliases';
import {
  consoleSessionReady,
  consoleSessionResolving,
  forgetKept,
  readKept,
} from '../../console-session';
import { bindSpendScope } from '../../spend-api';
import { readRunCase, type RunCase } from '../../work-case-api';
import {
  isNewConsole,
  preparedConsoleFrame,
} from '../../utils/console-preferences';
import { downloadBlob } from '../../utils/records-format';
import {
  customDates,
  investigationClock,
  investigationHref,
  InvestigationPosition,
  investigationStyles,
  requestScope,
  retainedWindow,
  type RequestScope,
} from './cost-investigation';
import { ConsoleStatus } from '../../controllers/console-status';
import { tableScrollStyles } from '../../styles/table-scroll';
import { parseUTCDate } from '../../utils/date';
import { formatUsd, formatUsdExact } from '../../utils/money';
import {
  getConsoleSnapshotScope,
  readConsoleSnapshot,
  removeConsoleSnapshot,
  writeConsoleSnapshot,
} from '../../utils/console-snapshot';
import { costSnapshotUnavailable } from '../../utils/cost-snapshot';
import '@shoelace-style/shoelace/dist/components/tooltip/tooltip.js';
import { EditPermissions } from '../../controllers/edit-permissions';
import '../../components/hosted-allowance';
import '../../components/spend-chart';
import './spend-console';
import {
  parseDigestLink,
  withoutDigestPeriod,
  type DigestPeriod,
} from '../../utils/digest-period';
import { html, css, unsafeCSS, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import {
  AuthedElement,
  createModelPriceOverride,
  createProviderBillingConnection,
  deleteModelPriceOverride,
  updateModelPriceOverride,
  getAccountAgents,
  getAccountDetails,
  getAIModels,
  getBudgetPolicies,
  getCostAnalyticsSummary,
  getCostHealth,
  getCostReconciliation,
  getCopilotUsage,
  getFeatures,
  getProviderBillingConnections,
  getUsers,
  getModelPriceOverrides,
  getToolCostFlags,
  onApiCachesInvalidated,
  repriceCost,
  syncProviderBillingConnection,
  type BudgetPolicy,
  type CostUsageBreakdown,
} from '../../api';
import type {
  AIModel,
  CostAnalyticsSummaryResponse,
  CostHealthCheck,
  CostReconciliationResponse,
  CostReconciliationRow,
  GatewayTokenUsage,
  GatewayUsageByModel,
  GatewayUsageBySession,
  GatewayUsageByTool,
  ImportedUsageByConversation,
  ImportedUsageByModel,
  ModelPriceOverride,
  ModelPriceOverrideCreate,
  ProviderBillingConnection,
} from '../../types';
import { SessionPages } from '../../controllers/session-pages';
import consoleStyles from '../../styles/console-styles.css?inline';
import {
  ListTable,
  dataTableStyles,
  listTableStyles,
  renderDataTableToolbar,
} from '../../table';
import type { ListColumn } from '../../table';
import type { RowData } from '@tanstack/table-core';
import '../../table/data-table';
import { sessionCountLabel } from '../../utils/session-count';
import { replaceListFilters } from '../../utils/list-filter-url';
import {
  resolvePreviousTimeRange,
  ceilToMinute,
  resolveTimeRange,
  normalizeTimeRangeKey,
  timeRangeShortLabel,
} from '../../utils/time-range';
import '../../components/view-header.ts';
import { formatProviderLookupSummary } from '../../components/reprice-job-status';
import '../../components/time-range-select.ts';
import '../../components/budget-policy-editor.ts';
import '../../components/budget-health-card.ts';
import '../../components/spend-pricing-models';
import type { ApplyPastEvent } from '../../components/spend-pricing-models';
import '../../components/tool-cost-flags-panel.ts';
import '../../components/copilot-usage-panel.ts';
import '../../components/copilot-activity-panel.ts';
import '../../components/anthropic-usage-panel.ts';
import '../../components/token-figures.ts';
import { sumTokenUsage } from '../../components/token-figures';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/tab/tab.js';
import '@shoelace-style/shoelace/dist/components/tab-group/tab-group.js';
import '@shoelace-style/shoelace/dist/components/tab-panel/tab-panel.js';
import { consoleDialogStyles } from '../../styles/console-dialog';
import { flagsToolCosts, hasCapability } from '../../capabilities';
import { Router } from '../../router';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';

/** Where an operator learns why a model can have no price. */
const MODEL_PRICING_DOCS_URL =
  'https://docs.preloop.ai/guide/model-price-refresh';

type DateRangePreset =
  | 'last-24h'
  | 'last-365'
  | 'today'
  | 'this-week'
  | 'this-month'
  | 'last-month'
  | 'last-7'
  | 'last-30'
  | 'last-90';

type DateRangeParams = {
  startDate: string;
  endDate: string;
};

type SortDirection = 'asc' | 'desc';

type SortState = {
  key: string;
  dir: SortDirection;
};

// A single sortable column. `value` extracts the sort key from a row; `numeric`
// selects numeric vs. locale-string comparison.
// Outlier alerts live on Attention; Spend settings links there rather than
// embedding the alert engine.
const SPEND_OUTLIERS_HREF = '/console/attention#spend-outliers';

type SortColumn<T> = {
  key: string;
  label: string;
  numeric: boolean;
  value: (row: T) => number | string;
  /** The cell body; defaults to the value as text. */
  cell?: (row: T) => unknown;
};

/**
 * The Spend tabs' column shape, as a `ListColumn` for the shared table:
 * numbers sort as numbers and stay out of the search, names sort A to Z.
 */
export function sortColumnsToList<T extends RowData>(
  columns: readonly SortColumn<T>[]
): Array<ListColumn<T>> {
  return columns.map((column, index) => ({
    id: column.key,
    header: column.label,
    hideable: index !== 0,
    numeric: column.numeric,
    sort: column.numeric ? 'number' : 'text',
    firstSort: column.numeric ? 'desc' : 'asc',
    value: column.value,
    searchText: column.numeric
      ? () => ''
      : (row: T) => String(column.value(row)),
    cell: column.cell ?? ((row: T) => String(column.value(row))),
  }));
}

// Aggregated row for the Agents tab (agent sessions or full flow totals).
type AgentGroupRow = {
  key: string;
  name: string;
  agentId: string | null;
  flowId: string | null;
  requests: number;
  totalTokens: number;
  /** The in/out/cache split behind `totalTokens`, or null when unmeasured. */
  tokenUsage: GatewayTokenUsage | null;
  cost: number;
};

// Aggregated row for the Users tab (grouped sessions by resolved owner).
type UserGroupRow = {
  fees?: number;
  /** The member's id. Two people can have the same name. */
  key: string;
  name: string;
  requests: number;
  /** The in/out/cache split behind the row, or null when unmeasured. */
  tokenUsage: GatewayTokenUsage | null;
  cost: number;
};

/** Who a session's spend belongs to: `key` groups, `name` is shown. */
type SpendOwner = Pick<UserGroupRow, 'key' | 'name'>;

const UNATTRIBUTED: SpendOwner = { key: 'unattributed', name: 'Unattributed' };

// One imported-usage thread: a conversation plus the subagent conversations
// spawned from it (rows whose parent_conversation_id points at it).
type ImportedConversationThread = {
  row: ImportedUsageByConversation;
  children: ImportedUsageByConversation[];
};

const COST_DATE_RANGE_STORAGE_KEY = 'preloop.cost.dateRange';
const DATE_RANGE_PRESETS: DateRangePreset[] = [
  'last-24h',
  'last-365',
  'today',
  'this-week',
  'this-month',
  'last-month',
  'last-7',
  'last-30',
  'last-90',
];

// The page carries one range control, the shared `time-range-select`, so Cost
// speaks the same range vocabulary as the Overview instead of a bare labelled
// select. The calendar presets stay: "This month" and "Today" are what the
// Month-to-date and Projected cards are computed from.
const DATE_RANGE_OPTIONS: { value: DateRangePreset; label: string }[] = [
  { value: 'today', label: 'Today' },
  { value: 'last-24h', label: '24h' },
  { value: 'this-week', label: 'This week' },
  { value: 'this-month', label: 'This month' },
  { value: 'last-month', label: 'Last month' },
  { value: 'last-7', label: '7d' },
  { value: 'last-30', label: '30d' },
  { value: 'last-90', label: '90d' },
  { value: 'last-365', label: '1y' },
];

type CostHeadlineSnapshot = Pick<
  CostAnalyticsSummaryResponse,
  | 'period_start'
  | 'period_end'
  | 'total_requests'
  | 'successful_requests'
  | 'failed_requests'
  | 'estimated_cost'
  | 'token_usage'
  | 'budget'
> & { fetched_at: string };

export { ceilToMinute };

type SpendPart = 'breakdowns' | 'pricing' | 'imports';

/** Title and one line for each part of Spend with a page of its own. */
const SPEND_PARTS: Record<SpendPart, readonly [string, string]> = {
  pricing: [
    'Pricing',
    'What each model costs this account, and the models still missing a price.',
  ],
  breakdowns: [
    'Breakdowns',
    'Estimated gateway spend by agent, model, tool, session, person or issue.',
  ],
  imports: [
    'Imports and reconciliation',
    'Usage that did not pass the gateway, and what providers say they charged. Not included in Spend.',
  ],
};

/** The same two instants, however the server writes them. */
function samePeriod(
  before: DateRangeParams | null,
  next: DateRangeParams
): boolean {
  return (
    !!before &&
    Date.parse(before.startDate) === Date.parse(next.startDate) &&
    Date.parse(before.endDate) === Date.parse(next.endDate)
  );
}

/** The part this address names in the new console. */
function spendPart(): SpendPart | undefined {
  if (!isNewConsole()) return undefined;
  const panel = consolePanel(
    location.pathname,
    new URLSearchParams(location.search)
  );
  return panel && panel in SPEND_PARTS ? (panel as SpendPart) : undefined;
}

/** What the Agents breakdown adds up, said before and after its rows load. */
const ATTRIBUTION_NOTE =
  'Estimated gateway cost by flow, agent or principal. Unmatched requests stay separate.';

@customElement('cost-view')
export class CostView extends AuthedElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  private readonly editPermissions = new EditPermissions(this);
  @state() private summary: CostAnalyticsSummaryResponse | null = null;
  // Accounting findings shown on this page (#1401); other checks stay in
  // GET /cost/health for operators and alerting.
  private pendingHealth?: ReturnType<typeof getCostHealth>;
  @state() private accountingFindings: CostHealthCheck[] = [];
  @state() private previousRangeSummary: CostAnalyticsSummaryResponse | null =
    null;
  // When the numbers on screen were fetched. The page dropped its Refresh
  // button, so it says how fresh it is instead of offering a manual poll.
  @state() private loadedAt: string | null = null;
  @state() private budgetPolicies: BudgetPolicy[] = [];
  @state() private aiModels: AIModel[] = [];
  @state() private pricingOverrides: ModelPriceOverride[] = [];
  @state() private featureFlags: Record<string, boolean | string[]> = {};
  @state() private loading = true;
  @state() private saving = false;
  @state() private error: string | null = null;
  @state() private digestPeriod: DigestPeriod | null = null;
  @state() private digestNotice: string | null = null;
  @state() private digestBlocked = false;
  @state() private activeAccountLabel = '';
  /**
   * The account a mismatched digest belongs to, when this person is a member
   * of it and the deployment can switch accounts (multi_account).
   */
  @state() private digestSwitchTarget: { id: string; name: string } | null =
    null;
  @state() private digestSwitching = false;
  private digestAccountId: string | null = null;
  private readonly restoreUrlPeriod = () => {
    if (
      !['/console/cost', '/console/cost/spend'].includes(
        legacyConsolePath(location.pathname)
      )
    )
      return;
    this.readUrlPeriod();
    void this.load();
  };

  @state() private selectedRange: DateRangePreset = 'last-30';
  @state() private budgetDialogOpen = false;
  @state() private priceDialogOpen = false;
  @state() private priceMode:
    | 'custom_token_price'
    | 'fixed_request_price'
    | 'discount'
    | 'prepaid_tokens'
    | 'prepaid_credit' = 'custom_token_price';
  @state() private priceModelAlias = '';
  @state() private priceProvider = '';
  @state() private priceInput = '';
  @state() private priceOutput = '';
  @state() private pricePer1k = '';
  @state() private requestPrice = '';
  @state() private discountPercent = '';
  @state() private prepaidTokens = '';
  @state() private prepaidCredit = '';
  @state() private priceCurrency = 'USD';
  @state() private priceFxRate = '';
  // The override being edited, or null when the dialog is creating one. The
  // row itself is kept so a save preserves the fields the dialog does not
  // show (cache rates, effective dates, notes) instead of nulling them.
  @state() private priceEditOverride: ModelPriceOverride | null = null;
  // The override a confirm dialog is asking about, and what came of it.
  @state() private overrideRemoveTarget: ModelPriceOverride | null = null;
  @state() private overrideRemoving = false;
  @state() private overrideActionError: string | null = null;
  @state() private overrideRemoved: ModelPriceOverride | null = null;
  // What the override dialog itself has to say: a refusal or a validation
  // complaint belongs in the modal, not in the page banner behind it.
  @state() private priceFormError: string | null = null;
  // Reprice action (billing flag): re-derives cost for unpriced rows in the
  // selected window from stored tokens and current prices.
  @state() private repricing = false;
  @state() private repriceJobId: string | null = null;
  @state() private repricePending = false;
  @state() private repriceNotice: string | null = null;
  // Reconciliation tab (provider_billing_reconciliation flag).
  @state() private reconciliation: CostReconciliationResponse | null = null;
  @state() private reconciliationError: string | null = null;
  @state() private reconciliationLoading = false;
  @state() private providerConnections: ProviderBillingConnection[] = [];
  @state() private connectionProvider = 'openai';
  @state() private connectionAdminKey = '';
  @state() private connectionSaving = false;
  // Owner attribution for the Users tab: agent_id -> owner. Populated
  // from the account's managed agents; empty when the lookup fails.
  @state() private agentOwnerMap = new Map<string, SpendOwner>();
  @state() private agentOwnerBySource: Array<{
    sourceId: string;
    owner: SpendOwner;
  }> = [];
  // For single-user accounts, unowned sessions (e.g. traffic from an agent kind
  // with no registered managed agent) are attributed to the sole user rather
  // than "Unattributed", since all account spend is that user's.
  @state() private fallbackOwner: SpendOwner | null = null;
  @state() private ownerAttributionAvailable = true;
  // Tool cost flags fetched here so the Tools tab can choose between the full
  // <tool-cost-flags-panel> (when flags exist) and a small inline notice.
  /** Null until the analysis answered: then nothing is said about it. */
  @state() private toolFlagCount: number | null = null;
  /** The load that already asks for the count. */
  private toolFlagsAsked?: number;
  // Tracks which tabs have already triggered their lazy auxiliary fetch, so we
  // fetch per-tab data only when a tab is first opened (see D). Reset on every
  // core reload (e.g. date-range change) so the aux data re-fetches for the new
  // range when its tab is next shown.
  @state() private loadedTabs = new Set<string>();
  @state() private activeTab = 'agents';
  // Team id -> name, for team rows of the budget health card.
  @state() private teamNames: Record<string, string> = {};
  @state() private sectionStates: Record<
    string,
    'loading' | 'ready' | 'error'
  > = {};
  @state() private sectionErrors: Record<string, string> = {};
  @state() private contextLoading = true;
  @state() private contextError: string | null = null;
  @state() private budgetContextReady = false;
  @state() private pricingContextReady = false;
  private loadGeneration = 0;
  @state() private usingSnapshot = false;
  private snapshotWindow: string | null = null;
  private renderedRange: DateRangePreset | null = null;
  private unsubscribeSnapshotReset?: () => void;
  private currentPeriod: DateRangeParams | null = null;
  /**
   * The window this load asked for, known before any answer: the chart draws
   * it while the headline summary is still on its way (UX3-20).
   */
  @state() private requestedPeriod: DateRangeParams | null = null;
  private readyBreakdowns = new Set<CostUsageBreakdown>();
  private pendingBreakdowns = new Map<CostUsageBreakdown, Promise<void>>();
  private initialSessionPage: CostAnalyticsSummaryResponse | null = null;
  // Per-tab sort state. Keys reference the column identifiers used in each tab.
  /**
   * Sessions in the period, paged on the server by session with the total
   * from the server (#1585); the table sorts and searches the page it shows.
   */
  readonly sessionPages = new SessionPages(this, (sessionPage) => {
    if (sessionPage.offset === 0 && this.initialSessionPage) {
      const result = this.initialSessionPage;
      this.initialSessionPage = null;
      return Promise.resolve(result);
    }
    return getCostAnalyticsSummary({
      ...(this.currentPeriod ?? this.getDateParams()),
      projection: 'sections',
      breakdowns: ['sessions'],
      sessionPage,
    });
  });

  /** Spend by agent, model, tool and user: the same table as Sessions. */
  readonly agentTable = this.spendTable<AgentGroupRow>(
    'cost-agents',
    (row) => row.key,
    this.agentColumns('Agent'),
    'cost'
  );
  readonly flowTable = this.spendTable<AgentGroupRow>(
    'cost-flows',
    (row) => row.key,
    this.agentColumns('Flow'),
    'cost'
  );
  readonly modelTable = this.spendTable<GatewayUsageByModel>(
    'cost-models',
    (row) => `${row.provider_name ?? ''}/${row.model_alias ?? ''}`,
    this.modelColumns(),
    'cost'
  );
  readonly toolTable = this.spendTable<GatewayUsageByTool>(
    'cost-tools',
    (row) => `${row.server_name ?? ''}/${row.tool_name}`,
    this.toolColumns(),
    'total_cost'
  );
  readonly userTable = this.spendTable<UserGroupRow>(
    'cost-users',
    (row) => row.key,
    this.userColumns(),
    'cost'
  );

  readonly sessionTable = new ListTable<GatewayUsageBySession>(this, {
    listId: 'cost-sessions',
    // One row per (session, model, provider): the slice is part of the id.
    getRowId: (row) => {
      const slice = `${row.model_alias ?? ''}:${row.provider_name ?? ''}`;
      return row.runtime_session_id
        ? `${row.runtime_session_id}:${slice}`
        : `${this.getSessionTitle(row)}:${slice}:${row.last_activity_at ?? row.last_request_at ?? ''}`;
    },
    pageSize: 0,
    defaultSorting: [{ id: 'last_activity', desc: true }],
    columns: this.sessionColumns(),
  });
  @state() private importedSort: SortState = { key: 'cost', dir: 'desc' };
  // Copilot is an import, so its tab waits for a connection: a Copilot
  // connection, or a Copilot provider billing connection. Checked once per
  // visit; the Imports destination in Spend settings reveals it to set one up.
  @state() private copilotConnected = false;
  @state() private copilotRevealed = false;

  private get modelPriceOverridesEnabled(): boolean {
    return this.featureFlags.model_price_overrides === true;
  }

  private get billingEnabled(): boolean {
    return this.featureFlags.billing === true;
  }

  private get reconciliationEnabled(): boolean {
    return this.featureFlags.provider_billing_reconciliation === true;
  }
  // Teams tab and team names on budget rows: the team budgets plugin
  // (`team_budgets`) on a server where teams exist (`team_management`).
  private get teamBudgetsEnabled(): boolean {
    return (
      this.featureFlags.team_budgets === true &&
      this.featureFlags.team_management === true
    );
  }

  static styles = [
    feeStyles,
    investigationStyles,
    tableScrollStyles,
    [
      consoleDialogStyles,
      unsafeCSS(consoleStyles),
      listTableStyles,
      dataTableStyles,
      css`
        :host {
          display: block;
        }

        .page {
          display: flex;
          flex-direction: column;
          gap: var(--sl-spacing-large);
        }

        .page.console-page-body {
          gap: var(--sl-spacing-medium);
        }

        /* The header owns the gap below it; the column gap doubled it and
           left an empty band between the tabs and the budget summary. */
        .page.budgets-page > view-header {
          margin-bottom: 0;
        }

        /* Room for the usual answer, so what follows does not jump. */
        .spend-part [data-section='reconciliation'][aria-busy='true'],
        .spend-part .loading-state {
          min-height: 17rem;
        }
        /* What follows a list is drawn once the list has its height. */
        .after-list {
          display: contents;
        }
        .after-list[hidden] {
          display: none;
        }
        @media (max-width: 767px) {
          .spend-part [data-section='reconciliation'][aria-busy='true'],
          .spend-part .loading-state {
            min-height: 25rem;
          }
        }
        .spend-part h2,
        .past-usage h2,
        .results > [data-breakdown] {
          margin: 0 0 var(--sl-spacing-x-small);
          font-size: var(--console-text-body);
          font-weight: var(--sl-font-weight-semibold);
        }

        #panel-pricing .action-card-body > sl-tooltip > sl-button {
          align-self: start;
        }

        .past-usage p {
          margin: 0 0 var(--sl-spacing-small);
          font-size: var(--console-text-body);
        }

        .analytics-stack,
        .actions-stack {
          display: flex;
          flex-direction: column;
          gap: var(--sl-spacing-large);
        }

        .toolbar {
          display: flex;
          gap: var(--sl-spacing-medium);
          align-items: center;
          flex-wrap: wrap;
        }

        .model-provider {
          font-size: var(--sl-font-size-x-small);
          color: var(--sl-color-neutral-600);
        }

        [data-breakdown] {
          margin: 0;
          font: inherit;
        }
        [data-breakdown] sl-select {
          width: 12rem;
          max-width: 100%;
        }
        .toolbar time-range-select {
          --time-range-select-width: 140px;
        }

        /* The window the numbers cover, restated beside the control that chose
         it, plus how fresh they are now that there is no Refresh button. */
        .range-window {
          overflow-wrap: anywhere;
          color: var(--sl-color-neutral-600);
          font-size: var(--sl-font-size-small);
          font-variant-numeric: tabular-nums;
        }

        .active-account {
          margin: 0 0 var(--sl-spacing-small);
          color: var(--console-meta-color, var(--sl-color-neutral-600));
          font-size: var(--sl-font-size-small);
        }

        .digest-actions {
          margin-top: var(--sl-spacing-small);
        }

        .unpriced-links {
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-medium);
          margin-top: var(--sl-spacing-x-small);
        }

        /* It opens a dialog, so it is a button. As an anchor it pointed at a
         fragment that cannot resolve inside a shadow root, and told assistive
         tech it was a link. */
        .catalog-action {
          appearance: none;
          background: none;
          border: none;
          padding: 0;
          font: inherit;
          color: var(--sl-color-primary-600);
          cursor: pointer;
        }

        .catalog-action:hover {
          text-decoration: underline;
        }

        .metric-grid {
          display: grid;
          grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
          gap: var(--sl-spacing-medium);
        }

        .metric-card {
          padding: var(--sl-spacing-medium);
          border: 1px solid var(--sl-color-neutral-200);
          border-radius: var(--sl-border-radius-medium);
          background: var(--sl-color-neutral-0);
        }

        .metric-label {
          color: var(--sl-color-neutral-600);
          font-size: var(--sl-font-size-small);
        }

        .metric-value {
          margin-top: var(--sl-spacing-x-small);
          font-size: 1.6rem;
          font-weight: 700;
          color: var(--sl-color-neutral-950);
        }

        .metric-detail {
          margin-top: var(--sl-spacing-2x-small);
          color: var(--sl-color-neutral-600);
          font-size: var(--sl-font-size-small);
        }

        /* Sections of the results share one rhythm instead of each
           carrying its own margin (or none, which left the catalog line and
           the accounting alert touching their neighbours). */
        .results {
          display: flex;
          flex-direction: column;
          gap: var(--sl-spacing-medium);
        }

        .side-column {
          display: flex;
          flex-direction: column;
          gap: var(--sl-spacing-medium);
        }

        .metric-grid.subscription-usage {
          grid-template-columns: repeat(
            auto-fit,
            minmax(min(100%, 210px), 1fr)
          );
        }

        .subscription-usage-heading {
          grid-column: 1 / -1;
          color: var(--sl-color-neutral-700);
          font-size: var(--sl-font-size-small);
          font-weight: 600;
        }

        .accounting-findings {
          color: var(--sl-color-warning-700);
          font-size: var(--sl-font-size-small);
        }

        .accounting-findings summary {
          cursor: pointer;
          display: inline-flex;
          align-items: center;
          gap: var(--sl-spacing-2x-small);
        }

        .accounting-findings ul {
          margin: var(--sl-spacing-2x-small) 0 0;
          padding-left: var(--sl-spacing-large);
        }

        .section-header {
          display: flex;
          justify-content: space-between;
          align-items: flex-start;
          gap: var(--sl-spacing-small);
        }

        .section-title {
          display: flex;
          align-items: center;
          gap: var(--sl-spacing-small);
          font-weight: 700;
          color: var(--sl-color-neutral-900);
        }

        .tool-cost-flags-section {
          display: flex;
          flex-direction: column;
          width: 100%;
        }

        /* Breakdowns picks one in the toolbar, not in a second row of tabs. */
        sl-tab-group.chosen-above::part(nav) {
          display: none;
        }
        /* Room for a few rows, so the totals below stay where they are. */
        .chosen-above [data-section][aria-busy='true'] {
          min-height: 23rem;
        }
        /* The export button arrives with the rows and must not push them. */
        .chosen-above .investigation:has(+ .breakdown-part) {
          min-height: var(--sl-input-height-small);
        }
        .chosen-above > .tab-panel-body {
          padding: var(--sl-spacing-medium) 0;
        }
        @media (min-width: 768px) {
          .analytics-card:has(.chosen-above) {
            position: relative;
          }
          .analytics-card:has(.chosen-above) .main-column-actions {
            position: absolute;
            inset: var(--sl-spacing-medium) var(--sl-spacing-medium) auto auto;
            z-index: 1;
          }
          .chosen-above .tab-panel-body > :first-child {
            padding-inline-end: 9rem;
          }
        }

        sl-tab-group::part(base) {
          --track-color: var(--sl-color-neutral-200);
        }

        .breakdown-part {
          margin: 0;
          font-size: var(--console-text-section);
          font-weight: 600;
        }

        .tab-panel-body {
          display: flex;
          flex-direction: column;
          gap: var(--sl-spacing-medium);
        }

        .styled-table th.sortable {
          cursor: pointer;
          user-select: none;
          white-space: nowrap;
        }

        .styled-table th.sortable:hover {
          color: var(--sl-color-primary-600);
        }

        .sort-header {
          display: inline-flex;
          align-items: center;
          gap: var(--sl-spacing-2x-small);
        }

        .sort-header sl-icon {
          font-size: 0.85em;
          color: var(--sl-color-primary-600);
        }

        .cell-subtitle {
          color: var(--console-meta-color);
          font-size: var(--sl-font-size-x-small);
        }

        .table-scope {
          color: var(--console-meta-color);
          font-size: var(--console-text-meta, 13px);
          margin: 0 0 var(--sl-spacing-small);
        }
        .tools-notice {
          margin-bottom: var(--sl-spacing-medium);
        }

        .form-grid {
          display: grid;
          grid-template-columns: 1fr;
          gap: var(--sl-spacing-medium);
        }

        /* The button belongs to the two fields: it stands beside them. */
        .connection-form {
          grid-template-columns: minmax(10rem, 14rem) minmax(14rem, 26rem) auto;
          align-items: end;
          justify-content: start;
          margin-top: var(--sl-spacing-medium);
        }
        @media (max-width: 767px) {
          .connection-form {
            grid-template-columns: 1fr;
            justify-content: stretch;
          }
          .connection-form sl-button {
            justify-self: start;
          }
        }

        .empty {
          color: var(--sl-color-neutral-600);
          padding: var(--sl-spacing-large);
        }

        .action-card-body,
        .dialog-description {
          color: var(--sl-color-neutral-600);
          font-size: var(--sl-font-size-small);
          line-height: 1.5;
        }

        .action-card-body {
          display: flex;
          flex-direction: column;
          gap: var(--sl-spacing-medium);
        }

        .action-row {
          display: flex;
          justify-content: space-between;
          gap: var(--sl-spacing-small);
          align-items: center;
        }

        .policy-summary {
          display: flex;
          flex-direction: column;
          gap: var(--sl-spacing-small);
        }

        .policy-summary-row {
          display: flex;
          justify-content: space-between;
          gap: var(--sl-spacing-small);
        }

        .policy-summary-label {
          color: var(--sl-color-neutral-600);
        }

        .policy-summary-value {
          color: var(--sl-color-neutral-900);
          font-weight: 600;
        }

        /* An override that is off or out of its window still belongs in the
         table: it explains a past cost. It is dimmed, not hidden. */
        tr.override-inactive td {
          opacity: 0.6;
        }

        .override-model-meta {
          color: var(--console-meta-color);
          font-size: var(--sl-font-size-x-small);
          display: flex;
          align-items: center;
          gap: var(--sl-spacing-2x-small);
        }

        .override-model-link {
          color: var(--sl-color-primary-600);
          text-decoration: none;
        }

        .override-model-link:hover {
          text-decoration: underline;
        }

        .override-notes {
          max-width: 18ch;
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
        }

        .override-actions {
          white-space: nowrap;
          display: flex;
          gap: var(--sl-spacing-2x-small);
        }

        .override-empty {
          color: var(--console-meta-color);
        }

        .override-error {
          color: var(--sl-color-danger-700);
        }

        .override-removed-notice {
          color: var(--sl-color-neutral-700);
        }

        .loading-state {
          display: flex;
          align-items: center;
          justify-content: center;
          gap: var(--sl-spacing-small);
          min-height: 160px;
          color: var(--sl-color-neutral-600);
        }

        .results > sl-card .loading-state {
          min-height: var(--sl-spacing-x-large);
        }

        /* The previous range's answers, on their way out: readable, clearly not
         current, and in exactly the place the new ones will appear. Only the
         answers dim and go inert. The side column (budgets, pricing
         overrides) is not an answer about the range, so it stays live: no
         opacity here on the wrapper, which would group the side column into
         the fade. */
        .refresh-status {
          display: flex;
          align-items: center;
          gap: var(--sl-spacing-small);
          color: var(--sl-color-neutral-600);
        }

        .results.is-updating > *:not(.column-layout, .refresh-status),
        .results.is-updating .main-column > :not(.analytics-card) {
          opacity: 0.6;
          pointer-events: none;
        }

        .analytics-card::part(body) {
          padding: var(--sl-spacing-large);
        }

        .imported-usage-note {
          margin-bottom: var(--sl-spacing-medium);
          color: var(--sl-color-neutral-600);
          font-size: var(--sl-font-size-small);
          line-height: 1.5;
        }

        .imported-usage-totals {
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-large);
          margin-bottom: var(--sl-spacing-medium);
        }

        .imported-usage-total-label {
          color: var(--sl-color-neutral-600);
          font-size: var(--sl-font-size-small);
        }

        .imported-usage-total-value {
          margin-top: var(--sl-spacing-2x-small);
          font-size: 1.25rem;
          font-weight: 700;
          color: var(--sl-color-neutral-950);
        }

        .imported-conversations-title {
          margin: var(--sl-spacing-large) 0 var(--sl-spacing-x-small);
          font-size: var(--sl-font-size-medium);
          font-weight: 600;
          color: var(--sl-color-neutral-950);
        }

        .imported-session {
          display: inline-flex;
          flex-direction: column;
          gap: 2px;
        }

        .imported-session-id {
          color: var(--console-meta-color);
          font-size: var(--console-text-meta, 13px);
          font-family: var(--sl-font-mono);
          overflow-wrap: anywhere;
        }

        .conversation-child-cell {
          padding-left: var(--sl-spacing-x-large);
        }

        .conversation-child-marker {
          color: var(--console-meta-color);
          margin-right: var(--sl-spacing-2x-small);
        }

        .conversation-thread-total td {
          font-weight: 600;
          background: var(--sl-color-neutral-50);
        }

        .not-reported {
          color: var(--console-meta-color);
          font-style: italic;
        }

        .analytics-table-wrap a.investigation {
          display: inline-flex;
          white-space: nowrap;
        }
        .analytics-table-wrap {
          overflow-x: auto;
        }

        .analytics-card .styled-table th {
          background: transparent;
          font-weight: 700;
        }

        .subject-links {
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-2x-small);
        }

        .agent-breakdown {
          margin-top: var(--sl-spacing-x-small);
          padding-left: var(--sl-spacing-medium);
          color: var(--sl-color-neutral-600);
          font-size: var(--sl-font-size-x-small);
        }

        .agent-breakdown-row {
          display: flex;
          justify-content: space-between;
          gap: var(--sl-spacing-small);
          padding: 2px 0;
        }

        sl-dialog::part(panel) {
          --width: 640px;
        }

        .main-column-actions {
          display: flex;
          justify-content: flex-end;
          margin-bottom: var(--sl-spacing-x-small);
        }

        /* Full screen: the main column covers the page surface. */
        .main-column.expanded {
          position: fixed;
          inset: 0;
          z-index: var(--sl-z-index-dialog);
          overflow: auto;
          padding: var(--sl-spacing-large);
          background: var(--console-page);
        }
      `,
      pageFrameStyles,
    ],
  ];

  onAfterEnter(): void {
    // The router reuses a budget page when only the subject changes.
    this.requestUpdate();
    // It also reuses Spend for an address that names another part of it.
    if (
      isNewConsole() &&
      !consoleSessionResolving() &&
      this.isConnected &&
      this.section !== spendPart()
    ) {
      this.stopSpend();
      this.openSpend();
    }
  }

  connectedCallback() {
    super.connectedCallback();
    if (consoleSessionResolving()) {
      // A direct link can mount the leaf before the person's frame is known.
      void consoleSessionReady().then(() => {
        if (!this.isConnected) return;
        this.openSpend();
        this.requestUpdate();
      });
    } else {
      this.openSpend();
    }
  }

  private releaseRun?: () => void;
  private runRead?: AbortController;
  @state() private selectedRun?: RunCase;
  @state() private runError = false;
  @state() private runDenied = false;

  private async loadRunSpend(id: string): Promise<void> {
    this.runRead?.abort();
    const read = (this.runRead = new AbortController());
    this.runError = false;
    this.loading = true;
    try {
      const row = await readRunCase(id, read.signal).refresh;
      if (read.signal.aborted) return;
      if (row.id.toLowerCase() !== id.toLowerCase())
        throw new Error('Unexpected run');
      this.selectedRun = row;
    } catch {
      if (!read.signal.aborted) this.runError = true;
    } finally {
      if (!read.signal.aborted) this.loading = false;
    }
  }

  private renderRunSpend(id: string) {
    const run = this.selectedRun;
    const cost = run?.cost;
    return html`<div class="page console-page-body">
      <view-header headerText="Spend for this run"></view-header>
      <a href="/console/spend">All Spend</a>
      ${
        this.runDenied
          ? html`<p>Spend is unavailable.</p>`
          : this.runError
            ? html`<p role="alert">
                Could not load run costs.
                <button @click=${() => this.loadRunSpend(id)}>Retry</button>
              </p>`
            : !run
              ? html`<p role="status">Loading run costs…</p>`
              : html` <section>
                  <h2>${run.flow_name}</h2>
                  <p>Run ${run.id} · ${run.status}</p>
                  ${
                    !cost
                      ? html`<p>Cost unavailable</p>`
                      : !cost.metered
                        ? html`<p>Not metered</p>`
                        : html` <h3>
                              ${cost.estimated_cost == null ? 'Unknown cost' : formatUsd(cost.estimated_cost) + ' est.'}
                            </h3>
                            ${cost.partial ? html`<p>Partial spend · ${cost.unpriced_requests} unpriced requests</p>` : nothing}
                            <p>
                              ${cost.api_requests?.toLocaleString() ?? '—'}
                              requests ·
                              ${cost.total_tokens?.toLocaleString() ?? '—'}
                              tokens
                            </p>`
                  }
                  ${run.publications.map((pr) => html`<p>Pull request · ${pr.repository} ${pr.pull_request}</p>`)}
                </section>`
      }
    </div>`;
  }

  private openSpend(): void {
    if (isNewConsole()) {
      // An old link to a part of the page opens the page that part became.
      const target = spendPartTarget(
        location.pathname,
        location.search,
        location.hash
      );
      if (target) history.replaceState(history.state, '', target);
    }
    this.section = spendPart();
    const run = new URLSearchParams(location.search).get('flow_execution_id');
    if (isNewConsole() && run && /^[\w-]+$/.test(run)) {
      this.releaseRun = bindSpendScope(
        () => {
          this.runDenied = false;
          void this.loadRunSpend(run);
        },
        () => {
          this.runRead?.abort();
          this.selectedRun = undefined;
          this.runDenied = true;
          this.loading = false;
        }
      );
      return;
    }
    if (
      isNewConsole() &&
      new URLSearchParams(location.search).has('conversation_id')
    )
      return;
    // The frame already knows the features, so no block arrives late.
    if (this.section)
      this.featureFlags =
        preparedConsoleFrame()?.features?.features ?? this.featureFlags;
    if (location.pathname === '/console/spend/budgets') {
      // The editor fetches its own scoped policies. Do not fetch the
      // account-wide dashboard, unscoped policies or pricing context.
      void getFeatures().then(
        ({ features }) => {
          this.featureFlags = features;
        },
        () => {
          this.featureFlags = {};
        }
      );
      this.loading = false;
      return;
    }
    if (!isNewConsole() || this.section) {
      this.startBreakdowns();
    } else {
      // The Spend body reads and reports its own state. Nothing of this
      // view's is loading.
      this.loading = false;
      this.contextLoading = false;
    }
  }

  @state() private breakdownsStarted = false;
  /** The first list of a part has settled, so what follows may be drawn. */
  @state() private listSettled = false;
  /** The part of Spend the new console shows. Undefined in Classic. */
  @state() private section?: SpendPart;

  /** Model records that belong to this account, so it may price them. */
  private get ownModels(): ReadonlySet<string> {
    if (this.ownModelsOf !== this.aiModels) {
      this.ownModelsOf = this.aiModels;
      this.ownModelIds = new Set(
        this.aiModels
          .filter((m) => !m.is_built_in && !m.is_shared && !m.read_only)
          .map((m) => m.id)
      );
    }
    return this.ownModelIds;
  }
  private ownModelsOf?: unknown;
  private ownModelIds: ReadonlySet<string> = new Set();

  private startBreakdowns(): void {
    if (this.breakdownsStarted) return;
    this.breakdownsStarted = true;
    this.requestedPanel = this.section
      ? null
      : new URLSearchParams(location.search).get('panel');
    this.readUrlPeriod();
    this.unsubscribeSnapshotReset = onApiCachesInvalidated(() => {
      // Token refresh also fires this hook. Only invalidate saved totals here.
      if (!this.usingSnapshot) return;
      this.usingSnapshot = false;
      this.summary = null;
      this.loadedAt = null;
    });
    window.addEventListener('popstate', this.restoreUrlPeriod);
    void this.load();
    if (!this.section) void this.loadCopilotConnection();
  }

  /** Tabs a `?tab=` link may open directly. */
  static readonly LINKABLE_TABS = new Set([
    'agents',
    'models',
    'tools',
    'sessions',
    'users',
    'work-items',
    'issues',
  ]);

  /** The main column fills the window (Escape or the button restores it). */
  @state() private mainExpanded = false;

  private readonly onExpandedKeydown = (event: KeyboardEvent) => {
    if (event.key === 'Escape' && this.mainExpanded)
      this.setMainExpanded(false);
  };

  private setMainExpanded(expanded: boolean) {
    this.mainExpanded = expanded;
    if (expanded) window.addEventListener('keydown', this.onExpandedKeydown);
    else window.removeEventListener('keydown', this.onExpandedKeydown);
  }

  private async loadCopilotConnection() {
    const [copilot, billing] = await Promise.allSettled([
      getCopilotUsage({}),
      getProviderBillingConnections({ passive: true }),
    ]);
    const viaCopilot =
      copilot.status === 'fulfilled' && copilot.value?.connection != null;
    const viaBilling =
      billing.status === 'fulfilled' &&
      Array.isArray(billing.value) &&
      billing.value.some((connection) =>
        String(connection.provider).toLowerCase().includes('copilot')
      );
    this.copilotConnected = viaCopilot || viaBilling;
  }

  private get copilotTabShown(): boolean {
    return (
      !this.section &&
      (this.copilotConnected ||
        this.copilotRevealed ||
        this.activeTab === 'copilot')
    );
  }

  private clock = ceilToMinute();
  private readonly position = new InvestigationPosition(this);
  @state() private scope: RequestScope = {};
  @state() private custom = false;

  private readUrlPeriod() {
    this.position.restore();
    this.clock = investigationClock();
    this.scope = requestScope();
    const link = parseDigestLink(window.location.search);
    this.digestPeriod = link.period;
    this.digestAccountId = link.accountId;
    this.digestNotice = link.error;
    this.digestBlocked = link.blocked;
    this.digestSwitchTarget = null;
    if (!link.period && !link.accountId) this.activeAccountLabel = '';
    const params = new URLSearchParams(window.location.search);
    const range = normalizeTimeRangeKey(params.get('range'));
    this.selectedRange =
      DATE_RANGE_PRESETS.find((preset) => preset === range) ??
      this.loadStoredDateRange();
    this.custom = !!link.period && params.get('range') === 'custom';
    const tab = params.get('tab');
    this.activeTab = tab && CostView.LINKABLE_TABS.has(tab) ? tab : 'agents';
    this.summary = null;
    this.focusBreakdown = !!tab && !this.requestedPanel;
    void this.updateComplete.then(() => {
      const group = this.renderRoot.querySelector('sl-tab-group');
      group?.show(this.activeTab);
    });
  }

  disconnectedCallback() {
    this.stopSpend();
    super.disconnectedCallback();
  }

  private stopSpend(): void {
    this.position.stop();
    this.breakdownsStarted = false;
    ++this.loadGeneration;
    this.pendingHealth = undefined;
    this.unsubscribeSnapshotReset?.();
    this.unsubscribeSnapshotReset = undefined;
    this.runRead?.abort();
    this.releaseRun?.();
    this.selectedRun = undefined;
    window.removeEventListener('popstate', this.restoreUrlPeriod);
    window.removeEventListener('keydown', this.onExpandedKeydown);
  }

  /**
   * `?panel=pricing` is how an attention item about unpriced models lands on
   * the part of this page that fixes it, instead of at the top of a long page
   * with no hint where to look.
   */
  protected updated(): void {
    if (this.focusBreakdown && this.requestedPeriod) {
      this.focusBreakdown = false;
      this.renderRoot
        .querySelector<HTMLElement>('[data-breakdown]')
        ?.focus({ preventScroll: true });
    }
    if (
      this.loading ||
      !this.requestedPanel ||
      (this.requestedPanel === 'pricing' && !this.pricingContextReady)
    ) {
      return;
    }
    const panel = this.requestedPanel;
    const target =
      this.renderRoot.querySelector(`#panel-${panel}`) ||
      this.renderRoot.querySelector('#panel-pricing-catalog');
    if (!target) return;
    this.requestedPanel = null;
    target.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }

  private focusBreakdown = false;
  private requestedPanel: string | null = null;

  private loadStoredDateRange(): DateRangePreset {
    const stored = window.localStorage.getItem(COST_DATE_RANGE_STORAGE_KEY);
    return DATE_RANGE_PRESETS.includes(stored as DateRangePreset)
      ? (stored as DateRangePreset)
      : 'last-30';
  }

  private persistDateRange(value: DateRangePreset) {
    window.localStorage.setItem(COST_DATE_RANGE_STORAGE_KEY, value);
  }

  /**
   * Cost asks the shared range math, so its "30d" is the same 30 days the
   * Overview, API usage and the model detail page ask for.
   */
  private getDateParams(
    range: DateRangePreset = this.selectedRange,
    now: Date = this.clock
  ): DateRangeParams {
    if (this.digestPeriod) return { ...this.digestPeriod };
    const window = resolveTimeRange(range, now);
    return {
      startDate: window.startDate as string,
      endDate: window.endDate as string,
    };
  }

  private getPreviousDateParams(
    range: DateRangePreset,
    now: Date = this.clock
  ): DateRangeParams {
    const window = resolvePreviousTimeRange(range, now);
    return {
      startDate: window.startDate as string,
      endDate: window.endDate as string,
    };
  }

  private handleBudgetPoliciesChanged(
    event: CustomEvent<{ policies: BudgetPolicy[] }>
  ) {
    this.budgetPolicies = event.detail.policies;
  }

  // Build the agent_id -> owner map used by the Users tab. Owner is
  // resolved from the account's managed agents; a failed lookup leaves the map
  // empty and flips `ownerAttributionAvailable` so the tab degrades gracefully.
  private async loadAgentOwners(generation: number) {
    const response = await getAccountAgents({ limit: 100 });
    const map = new Map<string, SpendOwner>();
    const bySource: Array<{ sourceId: string; owner: SpendOwner }> = [];
    for (const agent of response.items) {
      if (agent.owner_user_id) {
        const owner = {
          key: agent.owner_user_id,
          name: ownerName(agent) || 'Member',
        };
        map.set(agent.id, owner);
        if (agent.session_source_id)
          bySource.push({
            sourceId: agent.session_source_id,
            owner,
          });
      }
    }
    bySource.sort((a, b) => b.sourceId.length - a.sourceId.length);
    const users = await getUsers(0, 100).catch(() => null);
    if (generation !== this.loadGeneration) return;
    this.agentOwnerMap = map;
    this.agentOwnerBySource = bySource;
    this.ownerAttributionAvailable = true;
    const list = users?.users || [];
    this.fallbackOwner =
      list.length === 1
        ? { key: list[0].id, name: memberName(list[0]) || 'Member' }
        : null;
  }

  // Resolve a session's owner: prefer the backend-resolved agent_id, else
  // prefix-match the session source id against agent base source ids (per-run
  // ids append ':<id>' or '-<timestamp|uuid>'). Robust to a missing agent_id.
  private resolveSessionOwner(session: GatewayUsageBySession): SpendOwner {
    if (session.agent_id) {
      const owner = this.agentOwnerMap.get(session.agent_id);
      if (owner) {
        return owner;
      }
    }
    const sourceId = session.session_source_id;
    if (sourceId) {
      for (const { sourceId: base, owner } of this.agentOwnerBySource) {
        if (
          sourceId === base ||
          sourceId.startsWith(`${base}:`) ||
          sourceId.startsWith(`${base}-`)
        ) {
          return owner;
        }
      }
    }
    return this.fallbackOwner || UNATTRIBUTED;
  }

  // Fetch the tool cost flag count so the Tools tab can decide between the full
  // <tool-cost-flags-panel> and a lightweight inline notice.
  // The features may arrive after the tab has started: then they start it.
  private async loadToolFlagCount(generation: number) {
    if (
      !flagsToolCosts(this.featureFlags) ||
      this.toolFlagsAsked === generation
    )
      return;
    this.toolFlagsAsked = generation;
    try {
      const flags = await getToolCostFlags();
      if (generation === this.loadGeneration) this.toolFlagCount = flags.length;
    } catch (error) {
      // Retry asks again.
      if (this.toolFlagsAsked === generation) this.toolFlagsAsked = undefined;
      throw error;
    }
  }

  // Date-range selector change handler. Defined as a bound arrow property so
  // `this` is always the element regardless of how Lit invokes the listener.
  // Clears previous-period comparison before reload so a stale delta from
  // another range is never shown (see C).
  private handleRangeChange = (event: Event) => {
    const detail = (event as CustomEvent<{ value?: string }>).detail;
    const value = (detail?.value ??
      (event.target as HTMLSelectElement).value) as DateRangePreset;
    if (
      !DATE_RANGE_PRESETS.includes(value) ||
      (value === this.selectedRange &&
        !this.digestPeriod &&
        !this.digestAccountId &&
        !this.digestNotice)
    ) {
      return;
    }
    const hadDigestContext =
      this.digestPeriod !== null ||
      this.digestAccountId !== null ||
      this.digestNotice !== null;
    this.digestPeriod = null;
    this.digestAccountId = null;
    this.digestNotice = null;
    this.digestBlocked = false;
    this.digestSwitchTarget = null;
    this.activeAccountLabel = '';
    // Keep the digest as a Back destination. Preset changes update the
    // current entry so Back still returns to the preceding page.
    if (hadDigestContext)
      window.history.pushState(
        window.history.state,
        '',
        withoutDigestPeriod(window.location.href)
      );
    this.custom = false;
    this.clock = ceilToMinute();
    replaceListFilters({ range: value, as_of: null });
    this.selectedRange = value;
    this.previousRangeSummary = null;
    this.persistDateRange(value);
    void this.load();
  };

  private costSnapshotWindow(
    range: DateRangePreset,
    period: DateRangeParams
  ): string {
    if (
      this.digestPeriod ||
      new URLSearchParams(location.search).has('as_of') ||
      range === 'last-month'
    ) {
      return JSON.stringify([
        this.digestPeriod ? 'digest' : range,
        period.startDate,
        period.endDate,
      ]);
    }
    // Calendar presets can only reuse the same day, week or month. A rolling
    // snapshot keeps its actual dates and may be reused across page visits.
    return JSON.stringify([
      range,
      range.startsWith('last-')
        ? Intl.DateTimeFormat().resolvedOptions().timeZone
        : period.startDate,
    ]);
  }

  private async load() {
    const generation = ++this.loadGeneration;
    const range = this.selectedRange;
    // Resolve both windows from one clock so their boundary agrees exactly,
    // rounded up to the minute so loads within a minute ask the same window
    // and share the server's and this tab's cached answers. Rounding up
    // never leaves out a request that already happened.
    const now = this.clock;
    const period = this.getDateParams(range, now);
    this.loading = true;
    this.error = null;
    this.previousRangeSummary = null;
    this.currentPeriod = null;
    this.accountingFindings = [];
    if (
      this.usingSnapshot ||
      this.digestPeriod ||
      this.digestAccountId ||
      this.digestBlocked
    ) {
      this.summary = null;
      this.loadedAt = null;
    }
    this.usingSnapshot = false;
    this.snapshotWindow = null;
    // A digest link waits for the account check below: a window it is
    // about to block starts no read.
    this.requestedPeriod =
      this.digestBlocked || this.digestAccountId || this.digestPeriod
        ? null
        : { ...period };
    // Never carry an in-flight check through a digest account boundary.
    if (!this.requestedPeriod) this.pendingHealth = undefined;
    this.loadedTabs = new Set();
    this.sectionStates = {};
    this.sectionErrors = {};
    this.readyBreakdowns = new Set();
    this.pendingBreakdowns = new Map();
    this.initialSessionPage = null;
    this.budgetContextReady = false;
    this.pricingContextReady = false;
    this.overrideRemoved = null;
    // Overrides do not depend on the totals, so Pricing does not wait for them.
    const contextStarted = this.section === 'pricing' && !!this.requestedPeriod;
    if (contextStarted) void this.loadContext(generation);
    // Neither do the imports. They need the period only.
    if (this.section === 'imports' && this.requestedPeriod) {
      this.currentPeriod = { ...this.requestedPeriod };
      void this.loadTab('copilot', generation);
      if (this.reconciliationEnabled)
        void this.loadTab('reconciliation', generation);
    }
    let totalsShown = (): void => undefined;
    this.headlineShown = new Promise((resolve) => (totalsShown = resolve));
    // Nor do the rows of a breakdown. Only drawing them needs the totals.
    if (this.section === 'breakdowns' && this.requestedPeriod) {
      this.currentPeriod = { ...this.requestedPeriod };
      void this.loadTab(this.activeTab, generation);
    }
    const scope = this.digestBlocked
      ? Promise.resolve(null)
      : getConsoleSnapshotScope(['view_cost']);
    let snapshotKey: string | null = null;
    let settled = false;
    try {
      if (this.digestBlocked) {
        this.loading = false;
        return;
      }
      // Resolve the authenticated account before any window-specific request.
      // Never send the URL's account id to an analytics endpoint.
      if (this.digestAccountId || this.digestPeriod) {
        const account = await getAccountDetails();
        if (generation !== this.loadGeneration) return;
        this.activeAccountLabel = account.organization_name || account.id;
        if (
          this.digestAccountId &&
          account.id.toLowerCase() !== this.digestAccountId
        ) {
          this.digestNotice =
            'This digest belongs to a different account. Switch accounts to view it.';
          this.digestBlocked = true;
          this.loading = false;
          void this.resolveDigestSwitch(this.digestAccountId, generation);
          return;
        }
      }
      if (!this.requestedPeriod) this.requestedPeriod = { ...period };
      this.snapshotWindow = this.costSnapshotWindow(range, period);
      snapshotKey = 'cost-headline:v1:' + this.snapshotWindow;
      const key = snapshotKey;
      void scope.then((owner) => {
        if (settled || generation !== this.loadGeneration) return;
        const snapshot = readConsoleSnapshot<CostHeadlineSnapshot>(owner, key);
        if (!snapshot?.token_usage) return;
        this.usingSnapshot = true;
        this.renderedRange = range;
        this.summary = {
          ...snapshot,
          requests_by_day: [],
          usage_by_model: [],
          usage_by_flow: [],
          usage_by_session: [],
        };
        this.loadedAt = snapshot.fetched_at;
      });
      // First paint waits only for the totals. The comparison window and
      // the visible tab's breakdowns are separate reads that fill their
      // cards as they arrive, so the slowest section never holds the page.
      const previousPeriod = this.digestPeriod
        ? null
        : this.getPreviousDateParams(range, now);
      const headline = getCostAnalyticsSummary({
        ...period,
        projection: 'headline',
        includeBreakdown: false,
      });
      // Health covers the last 24 hours independently of the page window.
      // Start after the digest account check, alongside the headline.
      if (!this.section || this.section === 'imports')
        void this.loadAccountingFindings();
      const summary = await headline;
      settled = true;
      if (generation !== this.loadGeneration) return;
      this.usingSnapshot = false;
      this.renderedRange = range;
      this.summary = summary;
      this.readyBreakdowns = new Set();
      const answered = this.digestPeriod
        ? retainedWindow(period, summary)
        : {
            startDate: summary.period_start,
            endDate: summary.period_end,
          };
      // The imports already loading for this same window keep it.
      if (!samePeriod(this.currentPeriod, answered))
        this.currentPeriod = answered;
      totalsShown();
      const fetchedAt = summary.fetched_at ?? new Date().toISOString();
      this.loadedAt = fetchedAt;
      void scope.then((owner) => {
        if (generation !== this.loadGeneration) return;
        writeConsoleSnapshot<CostHeadlineSnapshot>(owner, key, {
          period_start: summary.period_start,
          period_end: summary.period_end,
          total_requests: summary.total_requests,
          successful_requests: summary.successful_requests,
          failed_requests: summary.failed_requests,
          estimated_cost: summary.estimated_cost,
          token_usage: summary.token_usage,
          budget: summary.budget,
          fetched_at: fetchedAt,
        });
      });
      this.loading = false;
      const part = this.section;
      if (part === 'pricing') void this.loadTab('models', generation);
      else if (part === 'imports') void this.loadTab('copilot', generation);
      else void this.loadTab(this.activeTab, generation);
      if (!part || part === 'imports') {
        // Imported is a separate card. Older servers return its totals inline.
        if (summary.has_imported_usage ?? summary.imported_usage?.event_count)
          void this.loadTab('imported', generation);
        void this.loadTab('subscription', generation);
      }
      if (!part && summary.unpriced_requests)
        void this.loadTab('pricing', generation);
      if (part !== 'pricing' || !contextStarted)
        void this.loadContext(generation);
      if (previousPeriod && (!part || part === 'breakdowns'))
        void this.loadPreviousRange(previousPeriod, generation);
    } catch (error) {
      if (generation !== this.loadGeneration) return;
      if (costSnapshotUnavailable(error)) {
        settled = true;
        const key = snapshotKey;
        if (key) void scope.then((owner) => removeConsoleSnapshot(owner, key));
        this.usingSnapshot = false;
        this.summary = null;
        this.loadedAt = null;
        this.requestedPeriod = null;
      }
      if (!this.usingSnapshot) this.summary = null;
      this.error =
        error instanceof Error
          ? error.message
          : 'Failed to load cost analytics';
    } finally {
      if (generation === this.loadGeneration) this.loading = false;
      totalsShown();
    }
  }

  /** Rows join the totals of their load, so they wait for those to be there. */
  private headlineShown: Promise<void> = Promise.resolve();

  /** The comparison window's totals, for the period-over-period figures. */
  private async loadPreviousRange(
    previous: { startDate: string; endDate: string },
    generation = this.loadGeneration
  ) {
    try {
      const result = await getCostAnalyticsSummary({
        ...previous,
        projection: 'comparison',
        includeBreakdown: false,
      });
      if (generation === this.loadGeneration)
        this.previousRangeSummary = result;
    } catch (error) {
      // Decoration only: the window's own numbers stand without it.
      console.warn('Could not load the comparison window:', error);
    }
  }

  /** Health checks this page explains: token detail drift, subscription billing. */
  private static readonly SHOWN_HEALTH_CHECKS = new Set([
    'token_details_normalized',
    'subscription_billing_coverage',
  ]);

  private async loadAccountingFindings(): Promise<void> {
    // Range changes can share this account-wide read until it settles.
    if (this.pendingHealth) return;
    const request = getCostHealth();
    this.pendingHealth = request;
    try {
      const health = await request;
      if (request !== this.pendingHealth) return;
      this.accountingFindings = (health.checks ?? []).filter(
        (check) =>
          CostView.SHOWN_HEALTH_CHECKS.has(check.key) &&
          (check.status === 'warn' || check.status === 'fail')
      );
    } catch (error) {
      // Decoration only: the cost numbers stand without it.
      console.warn('Could not load accounting health:', error);
    } finally {
      if (request === this.pendingHealth) this.pendingHealth = undefined;
    }
  }

  private async loadContext(generation = this.loadGeneration) {
    this.contextLoading = true;
    this.contextError = null;
    const tasks = [
      {
        label: 'model choices',
        request: getAIModels().then((models) => {
          if (generation === this.loadGeneration) this.aiModels = models;
        }),
      },
      {
        label: 'budget rules',
        request: getBudgetPolicies().then((policies) => {
          if (generation !== this.loadGeneration) return;
          this.budgetPolicies = policies;
          this.budgetContextReady = true;
        }),
      },
      {
        label: 'pricing settings',
        request: getFeatures().then(async (features) => {
          if (generation !== this.loadGeneration) return;
          this.featureFlags = features.features || {};
          if (this.teamBudgetsEnabled) void this.loadTeamNames(generation);
          if (
            this.sectionStates.tools === 'loading' ||
            this.loadedTabs.has('tools')
          )
            // An answer that fails leaves the tab without the notice.
            void this.loadToolFlagCount(generation).catch(() => undefined);
          if (this.section === 'imports' && this.reconciliationEnabled)
            void this.loadTab('reconciliation', generation);
          // The whole list, not only the active rows: an expired or disabled
          // override is exactly what somebody reading this table came to
          // find, and the summary count still counts the active ones.
          const overrides = this.modelPriceOverridesEnabled
            ? await getModelPriceOverrides({ activeOnly: false, passive: true })
            : [];
          if (generation !== this.loadGeneration) return;
          this.pricingOverrides = overrides;
          this.pricingContextReady = true;
        }),
      },
    ];
    const results = await Promise.allSettled(tasks.map((task) => task.request));
    if (generation !== this.loadGeneration) return;
    const failed = tasks
      .filter((_, index) => results[index].status === 'rejected')
      .map((task) => task.label);
    this.contextError = failed.length
      ? `Could not load ${failed.join(', ')}.`
      : null;
    this.contextLoading = false;
  }

  private async loadTeamNames(generation = this.loadGeneration): Promise<void> {
    try {
      const { listTeamBudgets, teamNamesFrom } =
        await import('../../team-budgets-api');
      const names = teamNamesFrom(await listTeamBudgets());
      if (generation === this.loadGeneration) this.teamNames = names;
    } catch {
      // Labels only: a team row falls back to "Team".
    }
  }

  private async loadBreakdowns(
    names: CostUsageBreakdown[],
    generation: number
  ) {
    if (generation !== this.loadGeneration || !this.currentPeriod) return;
    const missing = names.filter(
      (name) =>
        !this.readyBreakdowns.has(name) && !this.pendingBreakdowns.has(name)
    );
    if (missing.length) {
      const headline = this.headlineShown;
      const request = getCostAnalyticsSummary({
        ...this.currentPeriod,
        projection: 'sections',
        breakdowns: missing,
      })
        .then(async (result) => {
          await headline;
          if (generation !== this.loadGeneration || !this.summary) return;
          const fields = {
            models: 'usage_by_model',
            flows: 'usage_by_flow',
            sessions: 'usage_by_session',
            tools: 'usage_by_tool',
            days: 'requests_by_day',
            imported: 'imported_usage',
          } as const;
          const next = { ...this.summary };
          for (const name of missing) {
            const field = fields[name];
            // Merge only selected sections, never a later request's totals.
            if (name === 'imported' && next.imported_usage) {
              next.imported_usage = {
                ...next.imported_usage,
                usage_by_model: result.imported_usage?.usage_by_model ?? [],
                usage_by_conversation:
                  result.imported_usage?.usage_by_conversation ?? [],
              };
            } else {
              Object.assign(next, { [field]: result[field] });
            }
            this.readyBreakdowns.add(name);
          }
          this.summary = next;
        })
        .finally(() => {
          if (generation !== this.loadGeneration) return;
          for (const name of missing) this.pendingBreakdowns.delete(name);
        });
      for (const name of missing) this.pendingBreakdowns.set(name, request);
    }
    await Promise.all(names.map((name) => this.pendingBreakdowns.get(name)));
  }

  private async loadCostDetail(
    projection: 'attribution' | 'subscription' | 'pricing',
    generation: number
  ) {
    if (!this.currentPeriod) return;
    const headline = this.headlineShown;
    const detail = await getCostAnalyticsSummary({
      ...this.currentPeriod,
      projection,
      // Older servers ignore projection. Keep their limited Agents fallback.
      ...(projection === 'attribution'
        ? { breakdowns: ['sessions', 'flows'] as CostUsageBreakdown[] }
        : { includeBreakdown: false }),
    });
    await headline;
    if (generation !== this.loadGeneration || !this.summary) return;
    if (projection === 'attribution') {
      this.summary = detail.attribution
        ? { ...this.summary, attribution: detail.attribution }
        : {
            ...this.summary,
            usage_by_session: detail.usage_by_session,
            usage_by_flow: detail.usage_by_flow,
          };
    } else if (projection === 'subscription') {
      this.summary = {
        ...this.summary,
        subscription_usage: detail.subscription_usage,
      };
    } else {
      this.summary = {
        ...this.summary,
        unpriced_models: detail.unpriced_models,
      };
    }
  }

  private async loadTab(tab: string, generation = this.loadGeneration) {
    if (
      !this.currentPeriod ||
      generation !== this.loadGeneration ||
      this.loadedTabs.has(tab) ||
      this.sectionStates[tab] === 'loading'
    )
      return;
    const sections: Record<string, CostUsageBreakdown[]> = {
      agents: [],
      subscription: [],
      pricing: [],
      models: ['models'],
      // Sessions pages independently. Only Users needs recent slices.
      sessions: [],
      users: ['sessions'],
      tools: ['tools'],
      imported: ['imported'],
      copilot: [],
      reconciliation: [],
      teams: [],
      'work-items': [],
      issues: [],
    };
    if (!(tab in sections)) return;
    this.sectionStates = { ...this.sectionStates, [tab]: 'loading' };
    try {
      await Promise.all([
        this.loadBreakdowns(sections[tab], generation),
        tab === 'agents'
          ? this.loadCostDetail('attribution', generation)
          : undefined,
        tab === 'subscription' || tab === 'pricing'
          ? this.loadCostDetail(tab, generation)
          : undefined,
        tab === 'users' ? this.loadAgentOwners(generation) : undefined,
        tab === 'tools' ? this.loadToolFlagCount(generation) : undefined,
        tab === 'sessions' ? this.sessionPages.reset() : undefined,
        tab === 'reconciliation'
          ? this.loadReconciliation(generation)
          : undefined,
        // The panel ships in its own chunk, fetched when the tab opens.
        tab === 'teams'
          ? import('../../components/team-budgets-panel')
          : undefined,
        tab === 'work-items' ? import('./work-item-cost-view') : undefined,
        tab === 'issues' ? import('./issue-cost-view') : undefined,
      ]);
      if (generation !== this.loadGeneration) return;
      this.loadedTabs = new Set(this.loadedTabs).add(tab);
      this.sectionStates = { ...this.sectionStates, [tab]: 'ready' };
      if (this.section === 'breakdowns') this.listSettled = true;
    } catch (error) {
      if (generation !== this.loadGeneration) return;
      if (this.section === 'breakdowns') this.listSettled = true;
      this.sectionErrors = {
        ...this.sectionErrors,
        [tab]:
          error instanceof Error
            ? error.message
            : 'Could not load this section.',
      };
      this.sectionStates = { ...this.sectionStates, [tab]: 'error' };
    }
  }

  private async handleTabShow(event: CustomEvent<{ name: string }>) {
    const tab = event.detail?.name;
    if (!tab || event.target !== event.currentTarget) return;
    if (tab !== this.activeTab) {
      this.activeTab = tab;
      replaceListFilters({
        tab: CostView.LINKABLE_TABS.has(tab) && tab !== 'agents' ? tab : null,
        ...(this.digestPeriod ? {} : { range: this.selectedRange }),
      });
    }
    await this.loadTab(tab);
  }

  private renderSectionState(section: string) {
    if (this.sectionStates[section] === 'error') {
      return html`<div data-section=${section} role="alert">
        ${this.sectionErrors[section]}
        <sl-button size="small" @click=${() => void this.loadTab(section)}
          >Retry</sl-button
        >
      </div>`;
    }
    if (
      this.section === 'breakdowns' &&
      section === this.activeTab &&
      section in this.pendingTables
    )
      return this.renderPendingBreakdown(section);
    return html`<div
      data-section=${section}
      role="status"
      aria-live="polite"
      aria-busy="true"
    >
      <sl-spinner></sl-spinner> Loading ${section}…
    </div>`;
  }

  /** The breakdowns drawn as one table, with that table's own headers. */
  private readonly pendingTables: Record<
    string,
    { table: () => ListTable<any>; label: string }
  > = {
    agents: { table: () => this.agentTable, label: 'Spend by agent' },
    models: { table: () => this.modelTable, label: 'Spend by model' },
    tools: { table: () => this.toolTable, label: 'Tool schema cost' },
    users: { table: () => this.userTable, label: 'Spend by user' },
  };

  /**
   * A breakdown before its rows: the table it is about to be, with its headers
   * and room for rows, so nothing appears out of an empty card.
   */
  private renderPendingBreakdown(section: string) {
    const { table, label } = this.pendingTables[section];
    return html`<div
      class="tab-panel-body"
      data-section=${section}
      aria-busy="true"
    >
      ${
        section === 'agents'
          ? html`<div class="investigation">${ATTRIBUTION_NOTE}</div>
              <h3 class="breakdown-part">Agents</h3>`
          : nothing
      }
      ${this.renderSpendTable(table(), [], label, section, true)}
    </div>`;
  }

  private renderTab(tab: string, render: () => unknown) {
    return this.sectionStates[tab] === 'ready'
      ? render()
      : this.renderSectionState(tab);
  }

  // Fetches provider connections and the estimated-vs-actual comparison for
  // the current date range. Only called when the Reconciliation tab is shown.
  /** A named range keeps its answers under its name, exact dates under them. */
  private get keptRange(): string {
    const { startDate, endDate } = this.currentPeriod ?? {};
    return this.digestPeriod ? `${startDate}/${endDate}` : this.selectedRange;
  }

  private async loadReconciliation(generation = this.loadGeneration) {
    this.reconciliationLoading = true;
    this.reconciliationError = null;
    try {
      const range = this.currentPeriod || this.getDateParams();
      const read = readKept(
        { resource: 'imports.reconciliation', range: this.keptRange },
        () =>
          Promise.all([
            getProviderBillingConnections().catch(() => []),
            getCostReconciliation({
              startDate: range.startDate,
              endDate: range.endDate,
            }),
          ])
      );
      if (read.hit) {
        [this.providerConnections, this.reconciliation] = read.hit.value;
        this.reconciliationLoading = false;
        this.sectionStates = { ...this.sectionStates, reconciliation: 'ready' };
      }
      const [connections, reconciliation] = await read.refresh;
      if (generation !== this.loadGeneration) return;
      this.providerConnections = connections;
      this.reconciliation = reconciliation;
    } catch (error) {
      if (generation !== this.loadGeneration) return;
      this.reconciliationError =
        error instanceof Error
          ? error.message
          : 'Failed to load reconciliation data';
    } finally {
      if (generation === this.loadGeneration)
        this.reconciliationLoading = false;
    }
  }

  private async saveProviderConnection() {
    if (!this.connectionAdminKey.trim()) {
      this.reconciliationError = 'Enter the provider admin API key.';
      return;
    }
    this.connectionSaving = true;
    this.reconciliationError = null;
    try {
      const connection = await createProviderBillingConnection({
        provider: this.connectionProvider,
        admin_api_key: this.connectionAdminKey.trim(),
      });
      this.connectionAdminKey = '';
      // Trigger the first backfill immediately so the table populates.
      await syncProviderBillingConnection(connection.id).catch(() => undefined);
      forgetKept('imports.reconciliation');
      await this.loadReconciliation();
    } catch (error) {
      this.reconciliationError =
        error instanceof Error ? error.message : 'Failed to save connection';
    } finally {
      this.connectionSaving = false;
    }
  }

  // Re-price unpriced usage rows in the current window from stored tokens and
  // the current price catalog/overrides, then reload the summary.
  private async handleReprice() {
    if (!this.editPermissions.allows('manage_budgets')) return;
    if (this.repricing || this.repricePending) return;
    if (isNewConsole()) {
      const dates = this.getDateParams();
      this.renderRoot
        .querySelector('spend-console')
        ?.openReprice(
          dates.startDate.slice(0, 10),
          new Date(Date.parse(dates.endDate) - 1).toISOString().slice(0, 10)
        );
      return;
    }
    this.repricing = true;
    this.repriceNotice = null;
    this.repriceJobId = null;
    try {
      const range = this.getDateParams();
      const result = await repriceCost({
        start_date: range.startDate,
        end_date: range.endDate,
        only_unpriced: true,
      });
      if (result.submitted_async) {
        this.repriceJobId = result.job_id ?? null;
        this.repricePending = Boolean(this.repriceJobId);
        if (!this.repriceJobId) {
          this.repriceNotice =
            'Repricing accepted in the background. This server provides no job status, so completion cannot be confirmed. Refresh the page later to see current costs.';
        }
      } else {
        this.repricePending = false;
        this.repriceNotice =
          `Reprice finished: ${result.rows_updated ?? 0} of ` +
          `${result.rows_examined ?? 0} requests updated. ` +
          formatProviderLookupSummary(result.provider_lookup);
        await this.load();
      }
    } catch (error) {
      this.error =
        error instanceof Error ? error.message : 'Failed to reprice usage';
    } finally {
      this.repricing = false;
    }
  }

  private renderRepriceStatus() {
    return this.repriceJobId
      ? html`<reprice-job-status
          .jobId=${this.repriceJobId}
          @reprice-paused=${() => {
            this.repricePending = false;
          }}
          @reprice-complete=${() => {
            this.repricePending = false;
            void this.load();
          }}
        ></reprice-job-status>`
      : this.repriceNotice;
  }

  // Route from the unpriced banner into the existing price-override dialog
  // with the highest-volume unpriced model pre-filled. A $0 override is
  // honored by repricing, which is the supported escape hatch for custom
  // models that will never appear in a shared price catalog. The backend
  // coalesces rows with no model alias to "unknown"; pre-filling that
  // placeholder would invite a no-op override, so the field stays empty.
  private openPriceOverrideForUnpriced() {
    if (!this.editPermissions.allows('edit_ai_models')) return;
    this.openPriceOverrideEditor(null);
    const top = this.summary?.unpriced_models?.[0];
    if (top && top.model !== 'unknown') {
      this.priceModelAlias = top.model;
    }
  }

  private formatNumber(value?: number | null): string {
    return Number(value || 0).toLocaleString();
  }

  /**
   * Counts big enough to lose their shape are compact, as on the Overview
   * ("836.5M"), with the exact figure kept in a title attribute for anyone
   * who needs to read every digit.
   */
  private formatCompactNumber(value?: number | null): string {
    const amount = Number(value || 0);
    if (amount < 1000) return String(Math.round(amount));
    return new Intl.NumberFormat(undefined, {
      notation: 'compact',
      maximumFractionDigits: 1,
    }).format(amount);
  }

  /**
   * The short form of the selected range, for stat labels ("$ est. · 30d").
   */
  private rangeChipLabel(): string {
    return this.digestPeriod
      ? this.custom
        ? 'Custom'
        : 'Digest period'
      : timeRangeShortLabel(this.renderedRange ?? this.selectedRange);
  }

  /**
   * Which days the numbers cover, restated beside the range control. The
   * server's own window is preferred over the client's presets: the four
   * sibling pages disagree about "30 days", and this one prints what it was
   * actually given.
   */
  private rangeWindowLabel(): string {
    if (this.digestPeriod) {
      const visible = retainedWindow(this.digestPeriod, this.summary);
      const label =
        visible !== this.digestPeriod
          ? 'Available history'
          : this.custom
            ? 'Custom'
            : 'Digest period';
      return `${label}: ${visible.startDate} to ${visible.endDate} (UTC, end exclusive)`;
    }
    const params = this.getDateParams();
    const start = parseUTCDate(this.summary?.period_start || params.startDate);
    const end = parseUTCDate(this.summary?.period_end || params.endDate);
    if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime())) return '';
    const day = (date: Date) =>
      date.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
    const window = `${day(start)} to ${day(end)}`;
    // Cost has no websocket subscription and no poll, so the numbers are as
    // old as the last load. A relative "updated just now" painted once would
    // still say "just now" an hour later; a clock time cannot go stale.
    const loaded = this.loadedAt ? parseUTCDate(this.loadedAt) : null;
    if (!loaded || Number.isNaN(loaded.getTime())) return window;
    const read = loaded.toLocaleTimeString(undefined, {
      hour: 'numeric',
      minute: '2-digit',
    });
    return `${window} · read ${read}`;
  }

  /** The full timestamp behind "read 14:02", for the label's tooltip. */
  private rangeWindowTitle(): string {
    const loaded = this.loadedAt ? parseUTCDate(this.loadedAt) : null;
    if (!loaded || Number.isNaN(loaded.getTime())) return '';
    return `Loaded ${loaded.toLocaleString()}`;
  }

  /**
   * A delta in the Overview's form: an arrow, a percentage, and the window it
   * is measured against. A dollar difference alone ("+$14.30") says nothing
   * about whether spend doubled or moved a percent.
   */
  private percentDelta(current: number, previous: number): string {
    if (!previous || previous <= 0) {
      return `No comparison for ${this.previousRangeLabel()}`;
    }
    const change = ((current - previous) / previous) * 100;
    if (Math.abs(change) < 0.5) {
      return `No change vs ${this.previousRangeLabel()}`;
    }
    const arrow = change > 0 ? '▲' : '▼';
    return `${arrow} ${Math.abs(Math.round(change))}% vs ${this.previousRangeLabel()}`;
  }

  private getProjectedPeriodCost(): number | null {
    if (
      !this.summary ||
      this.digestPeriod ||
      this.usingSnapshot ||
      (this.loading && this.renderedRange !== this.selectedRange)
    )
      return null;
    const now = this.clock;
    if (this.selectedRange === 'today') {
      const dayStart = new Date(this.getDateParams('today').startDate);
      const elapsedHours = Math.max(
        (now.getTime() - dayStart.getTime()) / (60 * 60 * 1000),
        1
      );
      return (this.summary.estimated_cost / elapsedHours) * 24;
    }
    if (this.selectedRange === 'this-week') {
      const weekStart = new Date(this.getDateParams('this-week').startDate);
      const elapsedDays = Math.max(
        (now.getTime() - weekStart.getTime()) / (24 * 60 * 60 * 1000),
        1
      );
      return (this.summary.estimated_cost / elapsedDays) * 7;
    }
    if (this.selectedRange !== 'this-month') return null;
    const dayOfMonth = Math.max(now.getDate(), 1);
    const daysInMonth = new Date(
      now.getFullYear(),
      now.getMonth() + 1,
      0
    ).getDate();
    return (this.summary.estimated_cost / dayOfMonth) * daysInMonth;
  }

  private projectedPeriodLabel(): string {
    return this.selectedRange === 'this-week'
      ? 'Projected week'
      : this.selectedRange === 'today'
        ? 'Projected today'
        : 'Projected month';
  }

  private projectedPeriodComparisonDetail(projectedCost: number): string {
    const previousCost = this.previousRangeSummary?.estimated_cost;
    if (previousCost === null || previousCost === undefined) {
      return `Compared to ${this.previousRangeLabel()}`;
    }
    return this.percentDelta(projectedCost, previousCost);
  }

  // Named as on the Overview ("vs prior 30d"), not "previous 30 days": the
  // same comparison should read the same on both pages.
  private previousRangeLabel(): string {
    if (this.selectedRange === 'today') return 'same time yesterday';
    if (this.selectedRange === 'this-week') return 'prior week';
    if (this.selectedRange === 'this-month') return 'prior month';
    if (this.selectedRange === 'last-month') return 'month before';
    if (this.selectedRange === 'last-24h' || this.selectedRange === 'last-365')
      return 'prior ' + this.rangeChipLabel();
    if (this.selectedRange === 'last-7') return 'prior 7d';
    if (this.selectedRange === 'last-90') return 'prior 90d';
    return 'prior 30d';
  }

  private spendComparisonDetail(): string {
    if (this.usingSnapshot) return 'Saved totals';
    if (this.loading && this.renderedRange !== this.selectedRange)
      return 'Updating totals';
    if (this.digestPeriod) return 'Gateway estimate for this interval';
    const previousCost = this.previousRangeSummary?.estimated_cost;
    if (previousCost === null || previousCost === undefined) {
      return `Compared to ${this.previousRangeLabel()}`;
    }
    return this.percentDelta(this.summary?.estimated_cost || 0, previousCost);
  }

  private renderSessionSubjects(row: GatewayUsageBySession) {
    const subjects = [];
    if (row.agent_id) {
      subjects.push(
        html`<a href=${`/console/agents/${encodeURIComponent(row.agent_id)}`}>
          ${row.agent_name || row.runtime_principal_name || 'Agent'}
        </a>`
      );
    } else if (
      row.runtime_principal_type === 'managed_agent' &&
      row.runtime_principal_id
    ) {
      subjects.push(
        html`<span>
          ${row.runtime_principal_name || row.runtime_principal_id}
        </span>`
      );
    }
    if (row.flow_id) {
      subjects.push(
        html`<a href=${`/console/flows/${encodeURIComponent(row.flow_id)}`}>
          ${row.flow_name || 'Flow'}
        </a>`
      );
    }
    return subjects.length
      ? html`<div class="subject-links">${subjects}</div>`
      : html`<span>n/a</span>`;
  }

  private renderSectionHeader(icon: string, title: string, action?: unknown) {
    return html`
      <div slot="header" class="section-header">
        <div>
          <div class="section-title">
            <sl-icon name=${icon}></sl-icon>
            <span>${title}</span>
          </div>
        </div>
        ${action}
      </div>
    `;
  }

  /**
   * Open the override dialog, either empty or filled from an existing row.
   * Editing reuses the create form so there is one place that knows how an
   * override is spelled; the row is remembered so a save updates it in place.
   */
  private openPriceOverrideEditor(override: ModelPriceOverride | null) {
    if (!this.editPermissions.allows('edit_ai_models')) return;
    this.overrideActionError = null;
    this.priceFormError = null;
    this.overrideRemoved = null;
    this.priceEditOverride = override;
    const text = (value: number | null | undefined): string =>
      typeof value === 'number' ? String(value) : '';
    this.priceModelAlias = override?.model_alias ?? '';
    this.priceProvider = override?.provider_name ?? '';
    this.priceInput = text(override?.input_price_per_1k);
    this.priceOutput = text(override?.output_price_per_1k);
    this.pricePer1k = text(override?.price_per_1k);
    this.requestPrice = text(override?.request_price);
    this.discountPercent = text(override?.discount_percent);
    this.prepaidTokens = text(override?.prepaid_token_balance);
    this.prepaidCredit = text(override?.prepaid_credit_balance_usd);
    this.priceCurrency = override?.currency ?? 'USD';
    this.priceFxRate = text(override?.fx_rate_to_usd);
    this.priceMode = this.priceModeFor(override);
    this.priceDialogOpen = true;
    if (override) void this.refreshEditedOverride(override.id);
  }

  /**
   * Re-read the row being edited, without touching what the reader typed.
   *
   * The update is a whole row, including the fields this dialog does not show,
   * and overrides are also managed by API. Re-reading when the dialog opens
   * narrows the window in which a save reverts somebody else's change from
   * "since this page loaded" to "since this dialog opened". A failure here
   * changes nothing: the row captured at load time is still what gets sent.
   */
  private async refreshEditedOverride(id: string): Promise<void> {
    try {
      const overrides = await getModelPriceOverrides({
        activeOnly: false,
        passive: true,
      });
      // Only the read the dialog on screen asked for is allowed to paint: an
      // answer to a cancelled or superseded edit would repaint the table with
      // a list that is already older than the one after it.
      if (this.priceEditOverride?.id !== id) return;
      this.pricingOverrides = overrides;
      const fresh = overrides.find((row) => row.id === id);
      if (fresh) {
        this.priceEditOverride = fresh;
      }
    } catch {
      // Keeping the row we have is better than refusing to edit.
    }
  }

  private priceModeFor(
    override: ModelPriceOverride | null
  ): CostView['priceMode'] {
    if (!override) return 'custom_token_price';
    if (typeof override.discount_percent === 'number') return 'discount';
    if (typeof override.prepaid_token_balance === 'number')
      return 'prepaid_tokens';
    if (typeof override.prepaid_credit_balance_usd === 'number')
      return 'prepaid_credit';
    const hasTokenPrice =
      typeof override.input_price_per_1k === 'number' ||
      typeof override.output_price_per_1k === 'number' ||
      typeof override.price_per_1k === 'number';
    if (!hasTokenPrice && typeof override.request_price === 'number') {
      return 'fixed_request_price';
    }
    return 'custom_token_price';
  }

  /**
   * Delete one override after the reader confirmed it. The list and the
   * pricing context are re-read afterwards, so what is on screen is what the
   * account now has rather than what this view guessed.
   */
  private async removeOverride() {
    if (!this.editPermissions.allows('edit_ai_models')) return;
    const target = this.overrideRemoveTarget;
    if (!target || this.overrideRemoving) return;
    this.overrideRemoving = true;
    this.overrideActionError = null;
    this.overrideRemoved = null;
    try {
      await deleteModelPriceOverride(target.id);
      this.overrideRemoveTarget = null;
      this.overrideRemoved = target;
      await this.loadContext();
    } catch (error) {
      // The row stays on screen: nothing was removed, and saying so where the
      // reader clicked beats a page-level banner.
      this.overrideActionError =
        error instanceof Error
          ? error.message
          : 'Failed to remove price override';
    } finally {
      this.overrideRemoving = false;
    }
  }

  private async savePriceOverride() {
    if (!this.editPermissions.allows('edit_ai_models')) return;
    this.priceFormError = null;
    if (!this.priceModelAlias) {
      this.priceFormError = 'Enter a model alias for the price override.';
      return;
    }
    const input = this.priceInput !== '' ? Number(this.priceInput) : null;
    const output = this.priceOutput !== '' ? Number(this.priceOutput) : null;
    const pricePer1k = this.pricePer1k !== '' ? Number(this.pricePer1k) : null;
    const requestPrice =
      this.requestPrice !== '' ? Number(this.requestPrice) : null;
    const discountPercent =
      this.discountPercent !== '' ? Number(this.discountPercent) : null;
    const prepaidTokens =
      this.prepaidTokens !== '' ? Number(this.prepaidTokens) : null;
    const prepaidCredit =
      this.prepaidCredit !== '' ? Number(this.prepaidCredit) : null;
    const hasPricing =
      input !== null ||
      output !== null ||
      pricePer1k !== null ||
      requestPrice !== null ||
      discountPercent !== null ||
      prepaidTokens !== null ||
      prepaidCredit !== null;
    if (!hasPricing) {
      this.priceFormError =
        'Enter at least one pricing, discount, or prepaid value.';
      return;
    }
    const currency = (this.priceCurrency || 'USD').toUpperCase();
    const fxRate = this.priceFxRate !== '' ? Number(this.priceFxRate) : null;
    if (currency !== 'USD' && (!fxRate || fxRate <= 0)) {
      this.priceFormError =
        'Non-USD overrides need an FX rate to USD so costs can be recorded in USD.';
      return;
    }
    this.saving = true;
    this.error = null;
    const editing = this.priceEditOverride;
    try {
      const payload: ModelPriceOverrideCreate = {
        // Editing keeps the fields this dialog does not show: the cache rates,
        // the effective window and the notes an override was created with are
        // not the operator's to lose by touching an input price. The model id
        // is the exception: retyped to another alias, the row is about another
        // model, and a stale id would link the table to the wrong page.
        ai_model_id:
          editing && editing.model_alias === this.priceModelAlias
            ? editing.ai_model_id
            : null,
        provider_name: this.priceProvider || null,
        model_alias: this.priceModelAlias,
        currency,
        fx_rate_to_usd: currency !== 'USD' ? fxRate : null,
        input_price_per_1k: input,
        output_price_per_1k: output,
        cache_read_input_price_per_1k:
          editing?.cache_read_input_price_per_1k ?? null,
        cache_creation_input_price_per_1k:
          editing?.cache_creation_input_price_per_1k ?? null,
        price_per_1k: pricePer1k,
        request_price: requestPrice,
        discount_percent: discountPercent,
        prepaid_token_balance: prepaidTokens,
        prepaid_credit_balance_usd: prepaidCredit,
        effective_from: editing?.effective_from ?? null,
        effective_until: editing?.effective_until ?? null,
        is_active: editing ? editing.is_active : true,
        notes: editing?.notes ?? null,
      };
      if (editing) {
        await updateModelPriceOverride(editing.id, payload);
      } else {
        await createModelPriceOverride(payload);
      }
      this.priceEditOverride = null;
      this.priceModelAlias = '';
      this.priceProvider = '';
      this.priceInput = '';
      this.priceOutput = '';
      this.pricePer1k = '';
      this.requestPrice = '';
      this.discountPercent = '';
      this.prepaidTokens = '';
      this.prepaidCredit = '';
      await this.load();
    } catch (error) {
      // Said inside the dialog the reader is standing in: a page-level banner
      // behind a modal is a message nobody reads.
      this.priceFormError =
        error instanceof Error
          ? error.message
          : 'Failed to save price override';
    } finally {
      this.saving = false;
    }
  }

  private renderMetrics() {
    const summary = this.summary;
    const projectedPeriodCost = this.getProjectedPeriodCost();
    return html`
      <div class="metric-grid" role="region" aria-label="Cost summary metrics">
        ${
          summary?.subscription_fees
            ? html`<div class="metric-card">
                <div class="metric-label">Total cost</div>
                <div class="metric-value">
                  ${formatUsd(summary.total_cost ?? summary.estimated_cost + summary.subscription_fees.total)}
                </div>
                <div class="metric-detail">
                  ${formatUsd(summary.estimated_cost)} metered +
                  ${formatUsd(summary.subscription_fees.total)} fees
                </div>
              </div>`
            : nothing
        }
        <div class="metric-card">
          <div class="metric-label">
            ${
              summary?.subscription_fees
                ? 'Metered spend'
                : !this.digestPeriod &&
                    (this.renderedRange ?? this.selectedRange) === 'this-month'
                  ? 'Month to date'
                  : `$ est. · ${this.rangeChipLabel()}`
            }
          </div>
          <div class="metric-value">
            ${html`<span title=${formatUsdExact(summary?.estimated_cost)}>${formatUsd(summary?.estimated_cost)}</span>`}
          </div>
          <div class="metric-detail">
            ${this.spendComparisonDetail()}
            ${summary?.subscription_fees ? 'Budgets apply to metered spend.' : nothing}
          </div>
        </div>
        <div class="metric-card">
          <div class="metric-label">Requests · ${this.rangeChipLabel()}</div>
          <div
            class="metric-value"
            title=${this.formatNumber(summary?.total_requests)}
          >
            ${this.formatCompactNumber(summary?.total_requests)}
          </div>
          <div class="metric-detail">
            ${this.formatCompactNumber(summary?.successful_requests)} succeeded
          </div>
        </div>
        <div class="metric-card">
          <div class="metric-label">Tokens · ${this.rangeChipLabel()}</div>
          <div
            class="metric-value"
            title=${this.formatNumber(summary?.token_usage.total_tokens)}
          >
            ${this.formatCompactNumber(summary?.token_usage.total_tokens)}
          </div>
          <!-- In and out, and how much of the input the cache served. -->
          <div class="metric-detail">
            <token-figures
              .usage=${summary?.token_usage || null}
              expanded
            ></token-figures>
          </div>
        </div>
        ${
          projectedPeriodCost !== null
            ? html`
                <div class="metric-card">
                  <div class="metric-label">${this.projectedPeriodLabel()}</div>
                  <div class="metric-value">
                    ${html`<span title=${formatUsdExact(projectedPeriodCost)}>${formatUsd(projectedPeriodCost)}</span>`}
                  </div>
                  <div class="metric-detail">
                    ${this.projectedPeriodComparisonDetail(projectedPeriodCost)}
                  </div>
                </div>
              `
            : nothing
        }
      </div>
    `;
  }

  /**
   * Show fees even when there were no subscription requests in this period.
   */
  private renderSubscriptionUsage() {
    const fees = this.summary?.subscription_fees;
    const block = this.summary?.subscription_usage ?? {
      request_count: 0,
      total_tokens: 0,
      prompt_tokens: 0,
      completion_tokens: 0,
      coverage: null,
      covered_requests: 0,
      api_equivalent_cost: null,
    };
    if (
      !block.request_count &&
      !fees?.by_subscription.length &&
      !fees?.unpriced.length
    )
      return nothing;
    const coverage =
      block.coverage === null || block.coverage === undefined
        ? 'unknown'
        : `${Math.round(block.coverage * 100)}%`;
    return html`
      <div
        class="metric-grid subscription-usage"
        role="region"
        aria-label="Subscription workload"
      >
        <div class="subscription-usage-heading">Subscription workload</div>
        <div class="metric-card">
          <div class="metric-label">Subscription requests</div>
          <div
            class="metric-value"
            title=${this.formatNumber(block.request_count)}
          >
            ${this.formatCompactNumber(block.request_count)}
          </div>
          <div class="metric-detail">$0 marginal API spend</div>
        </div>
        <div class="metric-card">
          <div class="metric-label">Subscription tokens</div>
          <div
            class="metric-value"
            title=${this.formatNumber(block.total_tokens)}
          >
            ${this.formatCompactNumber(block.total_tokens)}
          </div>
          <div class="metric-detail">
            ${this.formatCompactNumber(block.prompt_tokens)} in ·
            ${this.formatCompactNumber(block.completion_tokens)} out
          </div>
        </div>
        <div class="metric-card" data-testid="subscription-api-equivalent">
          <div class="metric-label">API-equivalent cost (estimate)</div>
          <div class="metric-value">
            ${html`<span title=${formatUsdExact(block.api_equivalent_cost)}>${formatUsd(block.api_equivalent_cost)}</span>`}
          </div>
          <div class="metric-detail">
            Coverage ${coverage}: ${this.formatNumber(block.covered_requests)}
            of ${this.formatNumber(block.request_count)} requests carry an
            estimate
          </div>
          ${feeComparison(block.api_equivalent_cost, fees)}
        </div>
        <div class="metric-card" data-testid="subscription-fees">
          <div class="metric-label">Subscription fees</div>
          <div class="metric-value">
            ${fees ? formatUsd(fees.total) : 'Unavailable'}
          </div>
          ${fees ? feeDetails(fees) : nothing}
        </div>
      </div>
    `;
  }

  // A compact inline notice (#1696): one line that does not push the chart
  // down; the individual findings sit behind a disclosure.
  private renderAccountingFindings() {
    if (!this.accountingFindings.length) return nothing;
    const count = this.accountingFindings.length;
    return html`
      <details
        class="accounting-findings"
        role="status"
        aria-label="Accounting health"
      >
        <summary>
          <sl-icon name="exclamation-triangle"></sl-icon>
          ${count} accounting ${count === 1 ? 'check needs' : 'checks need'}
          attention (last 24 hours, not the selected range)
        </summary>
        <ul>
          ${this.accountingFindings.map(
            (check) => html`<li data-check=${check.key}>${check.detail}</li>`
          )}
        </ul>
      </details>
    `;
  }

  /**
   * Say what the person can do about a digest from another account. With
   * multi_account on and a membership in that account, offer to switch and
   * reopen the same link; without the capability, say to sign in to it.
   * The hierarchy client is loaded only on this path, so the open-source
   * bundle never fetches it.
   */
  private async resolveDigestSwitch(accountId: string, generation: number) {
    const prefix = 'This digest belongs to a different account';
    try {
      const features = await getFeatures();
      if (generation !== this.loadGeneration) return;
      if (!hasCapability(features.features, 'multi_account')) {
        this.digestNotice = `${prefix}. Sign in to that account to view it.`;
        return;
      }
      const { getMemberships } = await import('../../hierarchy-api');
      const memberships = await getMemberships();
      if (generation !== this.loadGeneration) return;
      const membership = memberships.find(
        (entry) => entry.account_id.toLowerCase() === accountId
      );
      if (!membership) {
        this.digestNotice = `${prefix}, and you are not a member of it.`;
        return;
      }
      const name = membership.account_name || 'that account';
      this.digestSwitchTarget = { id: membership.account_id, name };
      this.digestNotice = `${prefix}: ${name}.`;
    } catch (error) {
      console.warn('Could not look up the digest account:', error);
    }
  }

  /** Test seam: a real switch reloads the page at the digest link. */
  private navigateAfterSwitch(url: string) {
    window.location.assign(url);
  }

  private async handleDigestSwitch() {
    const target = this.digestSwitchTarget;
    if (!target) return;
    this.digestSwitching = true;
    try {
      const { switchAccount } = await import('../../hierarchy-api');
      // Reloads this same URL in the other account, so the digest opens.
      await switchAccount(target.id, (url) => this.navigateAfterSwitch(url));
    } catch (error) {
      this.digestNotice = `Could not switch to ${target.name}. ${
        error instanceof Error ? error.message : ''
      }`.trim();
      this.digestSwitchTarget = null;
    } finally {
      this.digestSwitching = false;
    }
  }

  private renderDigestNotice() {
    if (!this.digestNotice) return nothing;
    const target = this.digestSwitchTarget;
    return html`<sl-alert
      class="digest-notice"
      open
      variant="warning"
      role="alert"
    >
      <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
      ${this.digestNotice}
      ${
        target
          ? html`<div class="digest-actions">
              <sl-button
                size="small"
                variant="primary"
                ?loading=${this.digestSwitching}
                @click=${() => void this.handleDigestSwitch()}
                >Switch to ${target.name} and open</sl-button
              >
            </div>`
          : nothing
      }
    </sl-alert>`;
  }

  // Warning banner when usage rows carry tokens but no cost (model missing
  // from the price catalog at request time). Repricing re-derives their cost
  // from stored tokens against current prices/overrides (billing flag), and
  // the named models route into the price-override dialog for the models no
  // catalog will ever price.
  private renderUnpricedNotice() {
    const unpricedRequests = this.summary?.unpriced_requests ?? 0;
    if (!unpricedRequests) {
      return this.repriceNotice || this.repriceJobId
        ? html`<sl-alert
            variant=${this.repriceNotice?.startsWith('Reprice finished:') ? 'success' : 'primary'}
            open
            closable
            role="status"
            @sl-after-hide=${() => (this.repriceNotice = null)}
            >${this.renderRepriceStatus()}</sl-alert
          >`
        : nothing;
    }
    const unpricedModels = this.summary?.unpriced_models ?? [];
    // Without billing or price overrides (the open-source server) nothing on
    // this page can price these models, so the banner explains instead of
    // raising an alarm with no action. It waits for the feature flags, so a
    // deployment that can fix it never sees this copy first.
    const explainOnly =
      this.pricingContextReady &&
      !this.billingEnabled &&
      !this.modelPriceOverridesEnabled;
    if (explainOnly) {
      return this.renderUnpricedExplanation(unpricedRequests, unpricedModels);
    }
    return html`
      <sl-alert id="panel-pricing-catalog" variant="warning" open role="alert">
        <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
        ${this.formatNumber(unpricedRequests)}
        request${unpricedRequests === 1 ? '' : 's'}
        (${this.formatNumber(this.summary?.unpriced_tokens)} tokens) in this
        window have no cost estimate, so total spend is understated.
        ${
          unpricedModels.length
            ? html`<div class="unpriced-models">
                These models have historical usage without a cost estimate:
                ${unpricedModels.map(
                  (entry, index) =>
                    html`${index > 0 ? ', ' : ''}<code>${entry.model}</code>
                      (${this.formatNumber(entry.tokens)} tokens)`
                )}.
              </div>`
            : nothing
        }
        ${
          unpricedModels.length && this.modelPriceOverridesEnabled
            ? html`<div>
                Check the prices for these models, then reprice. Set a $0
                override only for models you know are free.
              </div>`
            : nothing
        }
        ${
          this.billingEnabled
            ? html`<sl-tooltip
                content=${!this.editPermissions.allows('manage_budgets') ? 'Requires manage_budgets' : ''}
                ><sl-button
                  size="small"
                  variant="warning"
                  outline
                  .loading=${this.repricing}
                  ?disabled=${!this.editPermissions.allows('manage_budgets') || this.repricePending}
                  @click=${() => void this.handleReprice()}
                  >${isNewConsole() ? 'Apply to past usage' : 'Reprice now'}</sl-button
                ></sl-tooltip
              >`
            : nothing
        }
        ${
          unpricedModels.length && this.modelPriceOverridesEnabled
            ? html`<sl-tooltip
                content=${!this.editPermissions.allows('edit_ai_models') ? 'Requires edit_ai_models' : ''}
                ><sl-button
                  ?disabled=${!this.editPermissions.allows('edit_ai_models')}
                  size="small"
                  variant="warning"
                  outline
                  @click=${() => this.openPriceOverrideForUnpriced()}
                  >Set price override</sl-button
                ></sl-tooltip
              >`
            : nothing
        }
        ${this.renderRepriceStatus()}
      </sl-alert>
    `;
  }

  private renderUnpricedExplanation(
    unpricedRequests: number,
    unpricedModels: NonNullable<CostAnalyticsSummaryResponse['unpriced_models']>
  ) {
    return html`
      <sl-alert
        id="panel-pricing-catalog"
        class="unpriced-explanation"
        variant="neutral"
        open
        role="status"
      >
        <sl-icon slot="icon" name="info-circle"></sl-icon>
        ${this.formatNumber(unpricedRequests)}
        request${unpricedRequests === 1 ? '' : 's'}
        (${this.formatNumber(this.summary?.unpriced_tokens)} tokens) in this
        window used models with no catalog price. Their tokens are counted, but
        they add nothing to estimated spend or to budgets.
        ${
          unpricedModels.length
            ? html`<div class="unpriced-models">
                Models without a price:
                ${unpricedModels.map(
                  (entry, index) =>
                    html`${index > 0 ? ', ' : ''}<code>${entry.model}</code>
                      (${this.formatNumber(entry.tokens)} tokens)`
                )}.
              </div>`
            : nothing
        }
        <div>
          Models outside the public price catalog, such as self-hosted or
          OpenAI-compatible endpoints, can't be priced on this deployment.
        </div>
        <div class="unpriced-links">
          <a href=${consoleHref('/console/ai-models')}>Review models</a>
          <a href=${MODEL_PRICING_DOCS_URL} target="_blank" rel="noopener"
            >How model prices work</a
          >
        </div>
      </sl-alert>
    `;
  }

  // One quiet provenance line: which price snapshot produced the estimates.
  private renderCatalogInfo() {
    const catalog = this.summary?.price_catalog;
    if (!catalog?.fetched_at) return nothing;
    const fetched = parseUTCDate(catalog.fetched_at);
    const ageDays = Math.floor(
      (Date.now() - fetched.getTime()) / (24 * 60 * 60 * 1000)
    );
    // The date is spelled out rather than left in US numeric form, the age is
    // stated in days, and a stale catalog ends in something to click. There is
    // no endpoint that re-downloads the catalog on demand, so the action is
    // the one that actually fixes a wrong price: an override for this account.
    return html`
      <div class="metric-detail">
        Price catalog from
        ${fetched.toLocaleDateString(undefined, {
          month: 'short',
          day: 'numeric',
          year: 'numeric',
        })}
        (${catalog.model_count ?? '?'} models), ${ageDays}
        ${ageDays === 1 ? 'day' : 'days'} old.
        ${
          ageDays > 45 && this.editPermissions.allows('edit_ai_models')
            ? html`<button
                type="button"
                class="catalog-action"
                @click=${() => {
                  this.openPriceOverrideEditor(null);
                }}
              >
                Override a price
              </button>`
            : nothing
        }
      </div>
    `;
  }

  // Toggle sort for a tab: clicking the active column flips direction, a new
  // column selects it (defaulting to descending, the useful order for spend).
  private toggleSort(current: SortState, key: string): SortState {
    if (current.key === key) {
      return { key, dir: current.dir === 'asc' ? 'desc' : 'asc' };
    }
    return { key, dir: 'desc' };
  }

  // Generic comparison-based sort. Numeric columns compare numerically; text
  // columns use locale compare. Returns a new array (does not mutate input).
  private sortRows<T>(
    rows: readonly T[],
    columns: readonly SortColumn<T>[],
    sort: SortState
  ): T[] {
    const column = columns.find((col) => col.key === sort.key) || columns[0];
    if (!column) return [...rows];
    const factor = sort.dir === 'asc' ? 1 : -1;
    return [...rows].sort((a, b) => {
      const av = column.value(a);
      const bv = column.value(b);
      if (column.numeric) {
        return (Number(av) - Number(bv)) * factor;
      }
      return String(av).localeCompare(String(bv)) * factor;
    });
  }

  // Render a clickable, sortable column header with an active-column caret.
  private renderSortableHeader<T>(
    column: SortColumn<T>,
    sort: SortState,
    onSort: (key: string) => void
  ) {
    const active = sort.key === column.key;
    const caret = active
      ? html`<sl-icon
          name=${sort.dir === 'asc' ? 'caret-up-fill' : 'caret-down-fill'}
        ></sl-icon>`
      : nothing;
    return html`
      <th
        scope="col"
        class="sortable"
        role="button"
        tabindex="0"
        aria-sort=${
          active ? (sort.dir === 'asc' ? 'ascending' : 'descending') : 'none'
        }
        @click=${() => onSort(column.key)}
        @keydown=${(event: KeyboardEvent) => {
          if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault();
            onSort(column.key);
          }
        }}
      >
        <span class="sort-header">${column.label} ${caret}</span>
      </th>
    `;
  }

  private getSessionTitle(row: GatewayUsageBySession): string {
    return (
      row.title ||
      row.session_summary ||
      row.session_reference ||
      row.runtime_principal_name ||
      row.runtime_session_id ||
      'Session'
    );
  }

  // Flow rows use complete period aggregates, not the bounded recent-session
  // list. Flow-scoped requests belong to the flow in this mixed table, even
  // when their session also names an agent, so their cost is counted once.
  // Non-flow sessions retain their agent/Other grouping.
  private buildAgentGroups(): AgentGroupRow[] {
    if (this.summary?.attribution) {
      return this.summary.attribution.map((row) => ({
        key: row.key,
        name: row.name,
        agentId: row.agent_id,
        flowId: row.flow_id,
        requests: row.request_count,
        totalTokens: row.token_usage.total_tokens,
        tokenUsage: row.token_usage,
        cost: row.estimated_cost,
      }));
    }
    const sessions = this.summary?.usage_by_session || [];
    const groups = new Map<string, AgentGroupRow>();
    for (const flow of this.summary?.usage_by_flow || []) {
      // The null-flow aggregate includes non-flow agents: it is not a flow
      // row and must not be added again beside their session-based groups.
      if (!flow.flow_id) continue;
      const key = `flow:${flow.flow_id}`;
      groups.set(key, {
        key,
        name: flow.flow_name || flow.flow_id,
        agentId: null,
        flowId: flow.flow_id,
        requests: flow.request_count || 0,
        totalTokens: flow.token_usage?.total_tokens || 0,
        tokenUsage: flow.token_usage || null,
        cost: flow.estimated_cost || 0,
      });
    }
    for (const session of sessions) {
      if (session.flow_id) continue;
      let key: string;
      let name: string;
      let agentId: string | null = null;
      let flowId: string | null = null;
      if (session.agent_id || session.agent_name) {
        agentId = session.agent_id || null;
        name = session.agent_name || session.agent_id || 'Agent';
        key = `agent:${session.agent_id || session.agent_name}`;
      } else if (session.flow_id || session.flow_name) {
        flowId = session.flow_id || null;
        name = session.flow_name || session.flow_id || 'Flow';
        key = `flow:${session.flow_id || session.flow_name}`;
      } else {
        name = 'Other';
        key = 'other';
      }
      const existing = groups.get(key) || {
        key,
        name,
        agentId,
        flowId,
        requests: 0,
        totalTokens: 0,
        tokenUsage: null,
        cost: 0,
      };
      existing.requests += session.request_count || 0;
      existing.totalTokens += session.token_usage?.total_tokens || 0;
      // Counts add, the cache rate is recomputed from them.
      existing.tokenUsage = sumTokenUsage([
        existing.tokenUsage,
        session.token_usage,
      ]);
      existing.cost += session.estimated_cost || 0;
      groups.set(key, existing);
    }
    return [...groups.values()];
  }

  // Group sessions for the Users tab by resolved owner (via agent -> owner map).
  private buildUserGroups(): UserGroupRow[] {
    const sessions = this.summary?.usage_by_session || [];
    const groups = new Map<string, UserGroupRow>();
    for (const session of sessions) {
      const owner = this.resolveSessionOwner(session);
      const existing = groups.get(owner.key) || {
        ...owner,
        requests: 0,
        tokenUsage: null,
        cost: 0,
      };
      existing.requests += session.request_count || 0;
      // Tokens sum through the one helper, so the merged cache rate is
      // recomputed from the merged counts rather than averaged.
      existing.tokenUsage = sumTokenUsage([
        existing.tokenUsage,
        session.token_usage,
      ]);
      existing.cost += session.estimated_cost || 0;
      groups.set(owner.key, existing);
    }
    const fees = this.summary?.subscription_fees;
    for (const user of fees?.by_user ?? []) {
      const row = groups.get(user.user_id) ?? {
        key: user.user_id,
        name: user.name || 'Member',
        requests: 0,
        tokenUsage: null,
        cost: 0,
      };
      groups.set(user.user_id, { ...row, fees: user.amount });
    }
    if (fees?.unassigned)
      groups.set('unassigned-seats', {
        key: 'unassigned-seats',
        name: 'Unassigned seats',
        requests: 0,
        tokenUsage: null,
        cost: 0,
        fees: fees.unassigned,
      });
    return [...groups.values()];
  }

  // Imported usage (issue #123): spend ingested from a provider's own export
  // (e.g. Cursor) rather than metered by the gateway. It is rendered as its
  // own section and never folded into the spend metrics, budgets, or the
  // per-agent/session/tool tabs above, which all describe gateway traffic.
  // Hidden entirely when the window holds no imported events.
  private renderImportedUsage() {
    const imported = this.summary?.imported_usage;
    if (!imported || !imported.event_count) return nothing;
    const columns: SortColumn<ImportedUsageByModel>[] = [
      {
        key: 'model',
        label: 'Model',
        numeric: false,
        value: (r) => r.model_alias || 'Unknown',
      },
      {
        key: 'source',
        label: 'Source',
        numeric: false,
        value: (r) => r.source || 'Unknown',
      },
      {
        key: 'requests',
        label: 'Events',
        numeric: true,
        value: (r) => r.request_count,
      },
      {
        key: 'tokens',
        label: 'Tokens',
        numeric: true,
        value: (r) => r.total_tokens,
      },
      {
        key: 'cost',
        label: 'Imported cost',
        numeric: true,
        value: (r) => r.imported_cost,
      },
      {
        key: 'last_event',
        label: 'Last event',
        numeric: true,
        value: (r) =>
          r.last_event_at ? parseUTCDate(r.last_event_at).getTime() : 0,
      },
    ];
    const rows = this.sortRows(
      imported.usage_by_model || [],
      columns,
      this.importedSort
    );
    return html`
      <sl-card class="analytics-card">
        ${this.renderSectionHeader(
          'box-arrow-in-down',
          'Imported usage',
          html`<sl-badge variant="neutral" pill>Not gateway metered</sl-badge>`
        )}
        <div class="imported-usage-note">
          Usage imported from a provider's own export. It is reported separately
          and is not counted in the spend metrics, budgets, or breakdowns above,
          which cover gateway-metered traffic only.
        </div>
        <div
          class="imported-usage-totals"
          role="region"
          aria-label="Imported usage totals"
        >
          <div>
            <div class="imported-usage-total-label">Imported events</div>
            <div class="imported-usage-total-value">
              ${this.formatNumber(imported.event_count)}
            </div>
          </div>
          <div>
            <div class="imported-usage-total-label">Imported tokens</div>
            <div class="imported-usage-total-value">
              ${this.formatNumber(imported.total_tokens)}
            </div>
          </div>
          <div>
            <div class="imported-usage-total-label">Imported cost</div>
            <div class="imported-usage-total-value">
              ${html`<span title=${formatUsdExact(imported.imported_cost)}>${formatUsd(imported.imported_cost)}</span>`}
            </div>
          </div>
        </div>
        ${
          this.sectionStates.imported !== 'ready'
            ? this.renderSectionState('imported')
            : rows.length
              ? html`<div class="analytics-table-wrap">
                  <div class="table-scroll">
                    <table
                      class="styled-table"
                      aria-label="Imported usage by model"
                    >
                      <thead>
                        <tr>
                          ${columns.map((column) =>
                            this.renderSortableHeader(
                              column,
                              this.importedSort,
                              (key) =>
                                (this.importedSort = this.toggleSort(
                                  this.importedSort,
                                  key
                                ))
                            )
                          )}
                        </tr>
                      </thead>
                      <tbody>
                        ${rows.map(
                          (row) => html`
                            <tr>
                              <td>${row.model_alias || 'Unknown'}</td>
                              <td>${row.source || 'Unknown'}</td>
                              <td>${this.formatNumber(row.request_count)}</td>
                              <td>${this.formatNumber(row.total_tokens)}</td>
                              <td>
                                ${html`<span title=${formatUsdExact(row.imported_cost)}>${formatUsd(row.imported_cost)}</span>`}
                              </td>
                              <td>
                                ${
                                  row.last_event_at
                                    ? parseUTCDate(
                                        row.last_event_at
                                      ).toLocaleString()
                                    : '-'
                                }
                              </td>
                            </tr>
                          `
                        )}
                      </tbody>
                    </table>
                  </div>
                </div>`
              : html`<div class="empty">No per-model imported usage yet.</div>`
        }
        ${this.sectionStates.imported === 'ready' ? this.renderImportedConversations(imported.usage_by_conversation ?? []) : nothing}
      </sl-card>
    `;
  }

  // Per-conversation rollup of imported usage. Subagent conversations
  // (parent_conversation_id) nest under the thread that spawned them.
  // Honesty rails: estimated and reconciled amounts stay in separate
  // columns — they are NEVER added into one number — and a null quantity
  // renders as "not reported", never as 0 or $0.00.
  private renderImportedConversations(rows: ImportedUsageByConversation[]) {
    if (!rows.length) return nothing;
    const threads = this.buildConversationThreads(rows);
    return html`
      <div class="imported-conversations-title">Sessions</div>
      <div class="imported-usage-note">
        Imported usage per session. Subagent sessions are nested under the
        session that spawned them. Estimated amounts (derived from hook or
        transcript data) and reconciled amounts (from a billing export) are
        shown separately and are never summed together.
      </div>
      <div class="analytics-table-wrap">
        <div class="table-scroll">
          <table class="styled-table" aria-label="Imported usage by session">
            <thead>
              <tr>
                <th scope="col">Session</th>
                <th scope="col">Agent</th>
                <th scope="col">Events</th>
                <th scope="col">Tokens</th>
                <th scope="col">Estimated cost</th>
                <th scope="col">Reconciled cost</th>
                <th scope="col">Last event</th>
              </tr>
            </thead>
            <tbody>
              ${threads.map((thread) => this.renderConversationThread(thread))}
            </tbody>
          </table>
        </div>
      </div>
    `;
  }

  // Group conversations into threads. A row nests under its parent only
  // when that parent is itself top-level (one nesting level); a deeper
  // descendant is promoted to top-level instead so no conversation can
  // ever disappear from the table.
  private buildConversationThreads(
    rows: ImportedUsageByConversation[]
  ): ImportedConversationThread[] {
    const byId = new Map(rows.map((row) => [row.conversation_id, row]));
    const hasKnownParent = (row: ImportedUsageByConversation): boolean => {
      const parent = row.parent_conversation_id;
      return !!parent && parent !== row.conversation_id && byId.has(parent);
    };
    const isNested = (row: ImportedUsageByConversation): boolean => {
      if (!hasKnownParent(row)) return false;
      const parent = byId.get(row.parent_conversation_id as string);
      return !!parent && !hasKnownParent(parent);
    };
    const childrenByParent = new Map<string, ImportedUsageByConversation[]>();
    const roots: ImportedUsageByConversation[] = [];
    for (const row of rows) {
      if (isNested(row)) {
        const parentId = row.parent_conversation_id as string;
        const list = childrenByParent.get(parentId) ?? [];
        list.push(row);
        childrenByParent.set(parentId, list);
      } else {
        roots.push(row);
      }
    }
    return roots.map((row) => ({
      row,
      children: childrenByParent.get(row.conversation_id) ?? [],
    }));
  }

  private renderConversationThread(thread: ImportedConversationThread) {
    const { row, children } = thread;
    if (!children.length) return this.renderConversationRow(row, false);
    const all = [row, ...children];
    const totalEvents = all.reduce((sum, r) => sum + (r.event_count || 0), 0);
    // Thread totals keep the two cost bases apart: an estimated total and a
    // reconciled total, never one combined figure.
    const totalTokens = this.sumReported(all.map((r) => r.total_tokens));
    const totalEstimated = this.sumReported(all.map((r) => r.estimated_cost));
    const totalReconciled = this.sumReported(all.map((r) => r.reconciled_cost));
    return html`
      ${this.renderConversationRow(row, false)}
      ${children.map((child) => this.renderConversationRow(child, true))}
      <tr class="conversation-thread-total">
        <td>Thread total (${all.length} sessions)</td>
        <td></td>
        <td>${this.formatNumber(totalEvents)}</td>
        <td>${this.renderReportedNumber(totalTokens)}</td>
        <td>${this.renderReportedCurrency(totalEstimated)}</td>
        <td>${this.renderReportedCurrency(totalReconciled)}</td>
        <td></td>
      </tr>
    `;
  }

  private renderConversationRow(
    row: ImportedUsageByConversation,
    nested: boolean
  ) {
    return html`
      <tr>
        <td class=${nested ? 'conversation-child-cell' : ''}>
          ${
            nested
              ? html`<span class="conversation-child-marker" aria-hidden="true"
                  >&#8627;</span
                >`
              : nothing
          }
          ${this.renderImportedSessionTitle(row)}
        </td>
        <td>
          ${
            row.agent_id
              ? html`<a
                  href=${`/console/agents/${encodeURIComponent(row.agent_id)}`}
                  >${row.agent_name || 'Agent'}</a
                >`
              : row.agent_name || html`<span class="not-reported">n/a</span>`
          }
        </td>
        <td>${this.formatNumber(row.event_count)}</td>
        <td>${this.renderReportedNumber(row.total_tokens)}</td>
        <td>${this.renderReportedCurrency(row.estimated_cost)}</td>
        <td>${this.renderReportedCurrency(row.reconciled_cost)}</td>
        <td>
          ${
            row.last_event_at
              ? parseUTCDate(row.last_event_at).toLocaleString()
              : html`<span class="not-reported">not reported</span>`
          }
        </td>
      </tr>
    `;
  }

  /**
   * The session's title, linked to its page on Sessions when the import
   * registered one, with the source-side id underneath to tell it apart.
   */
  private renderImportedSessionTitle(row: ImportedUsageByConversation) {
    const id = row.session_id || row.conversation_id;
    const title = row.session_title || id;
    return html`<span class="imported-session">
      ${
        row.runtime_session_id
          ? html`<a
              class="imported-session-title"
              href=${consoleHref(`/console/runtime-sessions/${encodeURIComponent(row.runtime_session_id)}`)}
              >${title}</a
            >`
          : html`<span class="imported-session-title">${title}</span>`
      }
      ${
        title !== id
          ? html`<span class="imported-session-id" title=${id}>${id}</span>`
          : nothing
      }
    </span>`;
  }

  // Null-preserving sum: null when every input is null ("not reported"),
  // so a missing value can never be laundered into a fabricated zero.
  private sumReported(values: Array<number | null | undefined>): number | null {
    const reported = values.filter(
      (value): value is number => value !== null && value !== undefined
    );
    if (!reported.length) return null;
    return reported.reduce((sum, value) => sum + value, 0);
  }

  private renderReportedNumber(value?: number | null) {
    return value === null || value === undefined
      ? html`<span class="not-reported">not reported</span>`
      : html`${this.formatNumber(value)}`;
  }

  private renderReportedCurrency(value?: number | null) {
    return value === null || value === undefined
      ? html`<span class="not-reported">not reported</span>`
      : html`${formatUsd(value)}`;
  }

  private savePosition = (): void => {
    this.position.save(this.selectedRange, this.clock, this.digestPeriod);
  };

  private requestLink(scope: RequestScope, count?: number) {
    if (
      this.digestBlocked ||
      !this.requestedPeriod ||
      this.usingSnapshot ||
      (this.loading && this.summary)
    )
      return count === undefined ? nothing : this.formatNumber(count);
    const label =
      count === undefined ? 'Gateway traffic' : this.formatNumber(count);
    const href = investigationHref(
      'gateway',
      this.custom ? 'custom' : this.selectedRange,
      this.clock,
      this.digestPeriod,
      scope,
      this.activeTab
    );
    return html`<a
      class="investigation"
      title="Inspect captured requests in Gateway traffic"
      aria-label=${label + ' · Inspect captured requests in Gateway traffic'}
      href=${href}
      @click=${this.savePosition}
      >${label} →</a
    >`;
  }

  private investigate = (period: DigestPeriod, spike = false): void => {
    this.savePosition();
    this.position.pushPeriod(period);
    if (spike && !['agents', 'models'].includes(this.activeTab))
      replaceListFilters({ tab: 'models' });
    this.readUrlPeriod();
    void this.load();
    this.renderRoot
      .querySelector('.toolbar')
      ?.scrollIntoView({ block: 'start' });
  };

  private updateIssueFlow = (event: CustomEvent<string>): void => {
    replaceListFilters({ flow: event.detail || null, agent: null });
    this.scope = requestScope();
  };

  private renderPicker() {
    const options: Record<string, string> = {
      agents: 'Agents and flows',
      models: 'Models',
      tools: 'Tools',
      sessions: 'Sessions',
      users: 'Users',
      'work-items': 'Work items',
      issues: 'Issues',
    };
    if (this.copilotTabShown) options.copilot = 'Copilot and Claude Code';
    if (this.teamBudgetsEnabled) options.teams = 'Teams';
    if (this.reconciliationEnabled && !this.section)
      options.reconciliation = 'Reconciliation';
    return html`<h2
        data-breakdown
        tabindex="-1"
        aria-label=${'Spend by ' + options[this.activeTab]}
      >
        <sl-select
          aria-label="Spend breakdown"
          size="small"
          hoist
          value=${this.activeTab}
          @sl-change=${(event: Event) => {
            const tab = (event.target as HTMLSelectElement).value;
            this.renderRoot.querySelector('sl-tab-group')?.show(tab);
          }}
        >
          <span slot="prefix">By</span>
          ${Object.entries(options).map(([key, label]) => html`<sl-option value=${key}>${label}</sl-option>`)}
        </sl-select>
      </h2>
      ${
        this.section
          ? nothing
          : html`<sl-button
              size="small"
              @click=${() => this.renderRoot.querySelector('.analytics-card')?.scrollIntoView({ block: 'start' })}
              >View breakdown</sl-button
            >`
      }`;
  }

  private renderBreakdown() {
    return html`
      <sl-card class="analytics-card">
        <div class="main-column-actions">
          <sl-button
            size="small"
            class="expand-main"
            aria-pressed=${this.mainExpanded ? 'true' : 'false'}
            @click=${() => this.setMainExpanded(!this.mainExpanded)}
          >
            <sl-icon
              slot="prefix"
              name=${this.mainExpanded ? 'fullscreen-exit' : 'arrows-angle-expand'}
            ></sl-icon>
            ${this.mainExpanded ? 'Exit full screen' : 'Full screen'}
          </sl-button>
        </div>
        <sl-tab-group
          class=${this.section ? 'chosen-above' : ''}
          @sl-tab-show=${(event: CustomEvent<{ name: string }>) =>
            void this.handleTabShow(event)}
        >
          <sl-tab
            slot="nav"
            panel="agents"
            ?active=${this.activeTab === 'agents'}
            >Agents</sl-tab
          >
          <sl-tab
            slot="nav"
            panel="models"
            ?active=${this.activeTab === 'models'}
            >Models</sl-tab
          >
          <sl-tab slot="nav" panel="tools" ?active=${this.activeTab === 'tools'}
            >Tools</sl-tab
          >
          <sl-tab
            slot="nav"
            panel="sessions"
            ?active=${this.activeTab === 'sessions'}
            >Sessions</sl-tab
          >
          <sl-tab slot="nav" panel="users" ?active=${this.activeTab === 'users'}
            >Users</sl-tab
          >
          <sl-tab
            slot="nav"
            panel="work-items"
            ?active=${this.activeTab === 'work-items'}
            >Work items</sl-tab
          >
          <sl-tab
            slot="nav"
            panel="issues"
            ?active=${this.activeTab === 'issues'}
            >Issues</sl-tab
          >
          ${
            this.copilotTabShown
              ? html`<sl-tab
                  slot="nav"
                  panel="copilot"
                  ?active=${this.activeTab === 'copilot'}
                  >Copilot and Claude Code</sl-tab
                >`
              : nothing
          }
          ${
            this.teamBudgetsEnabled
              ? html`<sl-tab
                  slot="nav"
                  panel="teams"
                  ?active=${this.activeTab === 'teams'}
                  >Teams</sl-tab
                >`
              : nothing
          }
          ${
            this.reconciliationEnabled && !this.section
              ? html`<sl-tab slot="nav" panel="reconciliation"
                  >Reconciliation</sl-tab
                >`
              : nothing
          }
          <sl-tab-panel name="agents" ?active=${this.activeTab === 'agents'}
            >${this.renderTab('agents', () => this.renderAgentsTab())}</sl-tab-panel
          >
          <sl-tab-panel name="models" ?active=${this.activeTab === 'models'}
            >${this.renderTab('models', () => this.renderModelsTab())}</sl-tab-panel
          >
          <sl-tab-panel name="tools" ?active=${this.activeTab === 'tools'}
            >${this.renderTab('tools', () => this.renderToolsTab())}</sl-tab-panel
          >
          <sl-tab-panel name="sessions" ?active=${this.activeTab === 'sessions'}
            >${this.renderTab('sessions', () => this.renderSessionsTab())}</sl-tab-panel
          >
          <sl-tab-panel name="users" ?active=${this.activeTab === 'users'}
            >${this.renderTab('users', () => this.renderUsersTab())}</sl-tab-panel
          >
          <sl-tab-panel
            name="work-items"
            ?active=${this.activeTab === 'work-items'}
            >${this.renderTab(
              'work-items',
              () =>
                html`<work-item-cost-view
                  embedded
                  .period=${this.currentPeriod}
                ></work-item-cost-view>`
            )}</sl-tab-panel
          >
          <sl-tab-panel name="issues" ?active=${this.activeTab === 'issues'}
            >${this.renderTab(
              'issues',
              () =>
                html`<issue-cost-view
                  embedded
                  .flowId=${this.scope.flow ?? ''}
                  @issue-flow-change=${this.updateIssueFlow}
                  .period=${this.currentPeriod}
                ></issue-cost-view>`
            )}</sl-tab-panel
          >
          ${
            this.copilotTabShown
              ? html`<sl-tab-panel
                  name="copilot"
                  ?active=${this.activeTab === 'copilot'}
                  >${this.renderTab('copilot', () => this.renderCopilotTab())}</sl-tab-panel
                >`
              : nothing
          }
          ${
            this.teamBudgetsEnabled
              ? html`<sl-tab-panel
                  name="teams"
                  ?active=${this.activeTab === 'teams'}
                  >${this.renderTab('teams', () => this.renderTeamsTab())}</sl-tab-panel
                >`
              : nothing
          }
          ${
            this.reconciliationEnabled && !this.section
              ? html`<sl-tab-panel
                  name="reconciliation"
                  ?active=${this.activeTab === 'reconciliation'}
                  >${this.renderTab('reconciliation', () => this.renderReconciliationTab())}</sl-tab-panel
                >`
              : nothing
          }
        </sl-tab-group>
      </sl-card>
    `;
  }

  // Drift badge: green when |drift| < 5% of provider cost, amber < 15%, red
  // beyond — matching the product's semantic state colors.
  private renderDriftBadge(row: CostReconciliationRow) {
    if (row.drift_pct === null) {
      return html`<sl-badge variant="neutral">n/a</sl-badge>`;
    }
    const magnitude = Math.abs(row.drift_pct);
    const variant =
      magnitude < 5 ? 'success' : magnitude < 15 ? 'warning' : 'danger';
    return html`<sl-badge variant=${variant}
      >${row.drift_pct > 0 ? '+' : ''}${row.drift_pct.toFixed(1)}%</sl-badge
    >`;
  }

  private renderConnectionSetup() {
    return html`
      <div class="tab-panel-body">
        <sl-alert variant="neutral" open role="status">
          <sl-icon slot="icon" name="link-45deg"></sl-icon>
          Connect a provider's billing API to compare Preloop's estimated spend
          against the amounts the provider actually reports. Requires an
          organization <strong>admin</strong> API key (not an inference key);
          the key is stored encrypted and never shown again.
        </sl-alert>
        <div class="form-grid connection-form">
          <sl-select
            label="Provider"
            .value=${this.connectionProvider}
            @sl-change=${(event: Event) =>
              (this.connectionProvider = (
                event.target as HTMLSelectElement
              ).value)}
          >
            <sl-option value="openai">OpenAI</sl-option>
            <sl-option value="anthropic">Anthropic</sl-option>
          </sl-select>
          <sl-input
            label="Admin API key"
            type="password"
            password-toggle
            .value=${this.connectionAdminKey}
            @sl-input=${(event: Event) =>
              (this.connectionAdminKey = (
                event.target as HTMLInputElement
              ).value)}
          ></sl-input>
          <sl-button
            variant="primary"
            .loading=${this.connectionSaving}
            @click=${() => void this.saveProviderConnection()}
          >
            <sl-icon slot="prefix" name="plus"></sl-icon>
            Connect provider
          </sl-button>
        </div>
      </div>
    `;
  }

  // Imported GitHub Copilot spend. Rendered in its own tab and never merged
  // into the gateway totals above (it is not metered by the gateway).
  private renderTeamsTab() {
    return html`<div class="tab-panel-body">
      <team-budgets-panel
        .readOnly=${!this.editPermissions.allows('manage_budgets')}
        .startDate=${this.currentPeriod?.startDate}
        .endDate=${this.currentPeriod?.endDate}
        @team-budgets-changed=${() => void this.refreshBudgetsAfterTeamChange()}
      ></team-budgets-panel>
    </div>`;
  }

  private async refreshBudgetsAfterTeamChange(): Promise<void> {
    const generation = this.loadGeneration;
    await this.loadTeamNames(generation);
    try {
      const policies = await getBudgetPolicies();
      if (generation === this.loadGeneration) this.budgetPolicies = policies;
    } catch {
      // The health card keeps its last list; the next load refreshes it.
    }
  }

  private modelColumns(): SortColumn<GatewayUsageByModel>[] {
    return [
      {
        key: 'model',
        label: 'Model',
        numeric: false,
        value: (r) => r.model_alias || '',
        cell: (row) =>
          html`<div class="model-name">
              ${row.model_alias || 'Unnamed model'}
            </div>
            <div class="model-provider">
              ${row.provider_name || 'Unknown provider'}
            </div>`,
      },
      {
        key: 'requests',
        label: 'Requests',
        numeric: true,
        value: (r) => r.request_count,
        cell: (r) =>
          r.model_alias
            ? this.requestLink(
                {
                  ...this.scope,
                  model: r.model_alias,
                  provider: r.provider_name ?? undefined,
                },
                r.request_count
              )
            : this.formatNumber(r.request_count),
      },
      {
        key: 'tokens',
        label: 'Tokens',
        numeric: true,
        value: (r) => r.token_usage?.total_tokens ?? 0,
        cell: (r) =>
          html`<token-figures
            .usage=${r.token_usage}
            expanded
            wrap
          ></token-figures>`,
      },
      {
        key: 'cost',
        label: 'Cost',
        numeric: true,
        value: (r) => r.estimated_cost,
        cell: (r) =>
          html`<span title=${formatUsdExact(r.estimated_cost)}
            >${formatUsd(r.estimated_cost)}</span
          >`,
      },
    ];
  }

  private renderModelsTab() {
    const rows = this.summary?.usage_by_model ?? [];
    if (!rows.length) {
      return html`<div class="empty">
        No model-level usage is available for this period.
      </div>`;
    }
    return this.renderSpendTable(
      this.modelTable,
      rows,
      'Spend by model',
      'models'
    );
  }

  private openSpendSetting(destination: string) {
    if (destination === 'outliers') {
      Router.go(SPEND_OUTLIERS_HREF);
      return;
    }
    if (destination === 'imports') {
      this.copilotRevealed = true;
      this.activeTab = 'copilot';
      replaceListFilters({ tab: null });
      void this.loadTab('copilot');
      // The Copilot tab is created in this same update, so the ?active
      // binding alone does not reach sl-tab-group: show() syncs the panels.
      void this.updateComplete.then(() => {
        const group = this.renderRoot.querySelector('sl-tab-group') as
          (HTMLElement & { show?: (panel: string) => void }) | null;
        group?.show?.('copilot');
        group?.scrollIntoView({ behavior: 'smooth', block: 'start' });
      });
      return;
    }
    const target = this.renderRoot.querySelector(
      destination === 'budgets' ? '#panel-budgets' : '#panel-pricing'
    ) as HTMLElement | null;
    target?.scrollIntoView({ behavior: 'smooth', block: 'center' });
    target?.focus({ preventScroll: true });
  }

  private renderSpendSettings() {
    const pricingAvailable =
      this.pricingContextReady && this.modelPriceOverridesEnabled;
    return html`<sl-dropdown class="spend-settings" hoist>
      <sl-button slot="trigger" size="small" caret>
        <sl-icon slot="prefix" name="sliders"></sl-icon>
        Spend settings
      </sl-button>
      <sl-menu
        aria-label="Spend settings"
        @sl-select=${(event: CustomEvent<{ item: { value: string } }>) =>
          this.openSpendSetting(event.detail.item.value)}
      >
        <sl-menu-item value="budgets" ?disabled=${!this.budgetContextReady}
          >Budget limits</sl-menu-item
        >
        <sl-menu-item value="pricing" ?disabled=${!pricingAvailable}
          >Price overrides</sl-menu-item
        >
        <sl-menu-item value="imports">Imports</sl-menu-item>
        <sl-menu-item value="outliers" data-href=${SPEND_OUTLIERS_HREF}
          >Outlier alerts</sl-menu-item
        >
      </sl-menu>
    </sl-dropdown>`;
  }

  private renderCopilotTab() {
    return html`<div class="tab-panel-body">
      <copilot-usage-panel
        .startDate=${this.currentPeriod?.startDate}
        .endDate=${this.currentPeriod?.endDate}
        .keptRange=${this.keptRange}
      ></copilot-usage-panel>
      ${
        this.featureFlags.copilot_seat_activity === true
          ? html`<copilot-activity-panel
              enabled
              .startDate=${this.currentPeriod?.startDate}
              .endDate=${this.currentPeriod?.endDate}
              .keptRange=${this.keptRange}
            ></copilot-activity-panel>`
          : nothing
      }
      <anthropic-usage-panel
        .startDate=${this.currentPeriod?.startDate}
        .endDate=${this.currentPeriod?.endDate}
        .keptRange=${this.keptRange}
      ></anthropic-usage-panel>
    </div>`;
  }

  private renderReconciliationTab() {
    if (this.reconciliationLoading) {
      return html`<div class="loading-state" role="status" aria-busy="true">
        <sl-spinner></sl-spinner>
        <span>Loading reconciliation…</span>
      </div>`;
    }
    const errorAlert = this.reconciliationError
      ? html`<sl-alert variant="danger" open role="alert"
          >${this.reconciliationError}</sl-alert
        >`
      : nothing;
    if (!this.providerConnections.length) {
      return html`${errorAlert}${this.renderConnectionSetup()}`;
    }
    const rows = this.reconciliation?.rows ?? [];
    const totals = this.reconciliation;
    return html`
      <div class="tab-panel-body">
        ${errorAlert}
        <div class="policy-summary-row">
          <span class="policy-summary-label">Connected providers</span>
          <span class="policy-summary-value">
            ${this.providerConnections
              .map(
                (connection) =>
                  `${connection.provider}${
                    connection.last_error ? ' (sync error)' : ''
                  }`
              )
              .join(', ')}
          </span>
          <sl-button
            size="small"
            @click=${async () => {
              for (const connection of this.providerConnections) {
                await syncProviderBillingConnection(connection.id).catch(
                  () => undefined
                );
              }
              forgetKept('imports.reconciliation');
              await this.loadReconciliation();
            }}
          >
            <sl-icon slot="prefix" name="arrow-repeat"></sl-icon>
            Sync now
          </sl-button>
        </div>
        ${
          rows.length
            ? html`
                <div class="analytics-table-wrap">
                  <div class="table-scroll">
                    <table
                      class="styled-table"
                      aria-label="Estimated vs provider-reported spend"
                    >
                      <thead>
                        <tr>
                          <th scope="col">Date</th>
                          <th scope="col">Provider</th>
                          <th scope="col">Preloop estimate</th>
                          <th scope="col">Provider actual</th>
                          <th scope="col">Drift</th>
                        </tr>
                      </thead>
                      <tbody>
                        ${rows.map(
                          (row) => html`
                            <tr>
                              <td>
                                ${parseUTCDate(row.date).toLocaleDateString()}
                              </td>
                              <td>${row.provider}</td>
                              <td>
                                ${html`<span title=${formatUsdExact(row.preloop_cost)}>${formatUsd(row.preloop_cost)}</span>`}
                              </td>
                              <td>
                                ${html`<span title=${formatUsdExact(row.provider_cost)}>${formatUsd(row.provider_cost)}</span>`}
                              </td>
                              <td>${this.renderDriftBadge(row)}</td>
                            </tr>
                          `
                        )}
                      </tbody>
                      ${
                        totals
                          ? html`<tfoot>
                              <tr>
                                <th scope="row" colspan="2">Total</th>
                                <td>
                                  ${html`<span title=${formatUsdExact(totals.total_preloop_cost)}>${formatUsd(totals.total_preloop_cost)}</span>`}
                                </td>
                                <td>
                                  ${html`<span title=${formatUsdExact(totals.total_provider_cost)}>${formatUsd(totals.total_provider_cost)}</span>`}
                                </td>
                                <td>
                                  ${
                                    totals.total_drift_pct !== null
                                      ? `${totals.total_drift_pct > 0 ? '+' : ''}${totals.total_drift_pct.toFixed(1)}%`
                                      : 'n/a'
                                  }
                                </td>
                              </tr>
                            </tfoot>`
                          : nothing
                      }
                    </table>
                  </div>
                </div>
                <div class="metric-detail">
                  Positive drift means the provider reported more spend than
                  Preloop estimated (e.g. traffic outside the gateway or
                  unpriced models). Provider buckets can settle up to 24h late.
                </div>
              `
            : html`<div class="empty">
                No provider billing data in this window yet. Run "Sync now" or
                wait for the daily ingestion.
              </div>`
        }
        ${this.renderConnectionSetup()}
      </div>
    `;
  }

  private spendTable<T extends RowData>(
    listId: string,
    getRowId: (row: T) => string,
    columns: readonly SortColumn<T>[],
    defaultSort: string
  ): ListTable<T> {
    return new ListTable<T>(this, {
      listId,
      url: { prefix: listId },
      getRowId,
      pageSize: 25,
      defaultSorting: [{ id: defaultSort, desc: true }],
      columns: sortColumnsToList(columns),
    });
  }

  /** One Spend tab: the shared toolbar, table and pager. */
  private renderSpendTable<T extends RowData>(
    table: ListTable<T>,
    rows: T[],
    label: string,
    noun: string,
    loading = false
  ) {
    table.data = rows;
    return html`
      ${renderDataTableToolbar({
        table,
        searchPlaceholder: `Search ${noun}`,
        searchLabel: `Search ${label.toLowerCase()}`,
        count: loading
          ? `Loading ${noun}…`
          : `${table.totalRows ?? rows.length} ${noun}`,
      })}
      <div class="analytics-table-wrap">
        <data-table
          ?loading=${loading}
          .skeletonRows=${8}
          .table=${table}
          .rows=${table.rows}
          .stickyHeader=${false}
          label=${label}
          noun=${noun}
        ></data-table>
      </div>
    `;
  }

  private agentColumns(label: 'Agent' | 'Flow'): SortColumn<AgentGroupRow>[] {
    return [
      {
        key: 'name',
        label,
        numeric: false,
        value: (r) => r.name,
        cell: (row) =>
          html`${
            row.agentId && this.editPermissions.allows('view_agents')
              ? html`<a
                  href=${`/console/agents/${encodeURIComponent(row.agentId)}`}
                  >${row.name}</a
                >`
              : row.flowId
                ? html`<a
                    href=${`/console/flows/${encodeURIComponent(row.flowId)}`}
                    >${row.name}</a
                  >`
                : row.name
          }
          ${row.key === 'other' ? html`<small> · Unmatched</small>` : nothing}`,
      },
      {
        key: 'requests',
        label: 'Requests',
        numeric: true,
        value: (r) => r.requests,
        cell: (r) =>
          (r.agentId && this.editPermissions.allows('view_agents')) || r.flowId
            ? this.requestLink(
                {
                  ...this.scope,
                  agent: r.agentId ?? undefined,
                  flow: r.flowId ?? undefined,
                },
                r.requests
              )
            : this.formatNumber(r.requests),
      },
      {
        key: 'tokens',
        label: 'Tokens',
        numeric: true,
        value: (r) => r.totalTokens,
        cell: (r) =>
          html`<token-figures
            .usage=${r.tokenUsage}
            expanded
            wrap
          ></token-figures>`,
      },
      {
        key: 'cost',
        label: 'Cost',
        numeric: true,
        value: (r) => r.cost,
        cell: (r) =>
          html`<span title=${formatUsdExact(r.cost)}
            >${formatUsd(r.cost)}</span
          >`,
      },
    ];
  }

  /** Only server attribution buckets are disjoint. Never export session fallbacks. */
  private exportAttribution(): void {
    const rows = this.summary?.attribution;
    if (!rows?.length || !this.currentPeriod || this.usingSnapshot) return;
    const report = {
      period_start: this.currentPeriod.startDate,
      period_end: this.currentPeriod.endDate,
      attribution: rows.map((row) => ({
        key: row.key,
        name: row.name,
        agent_id: row.agent_id,
        flow_id: row.flow_id,
        unmatched: row.key === 'other',
        request_count: row.request_count,
        estimated_cost_usd: row.estimated_cost,
      })),
    };
    downloadBlob(
      new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' }),
      'preloop-spend-attribution.json'
    );
  }

  private renderAgentsTab() {
    const rows = this.buildAgentGroups();
    const flows = rows.filter((row) => row.flowId);
    const agents = rows.filter((row) => !row.flowId);
    if (!rows.length) {
      return html`<div class="empty">No agent-attributed usage yet.</div>`;
    }
    return html`
      <div class="tab-panel-body">
        ${
          this.summary?.attribution?.length
            ? html`<div class="investigation">
                <sl-button
                  size="small"
                  data-export-attribution
                  @click=${this.exportAttribution}
                  >Export all attribution (JSON)</sl-button
                >
                ${ATTRIBUTION_NOTE}
              </div>`
            : nothing
        }
        ${
          agents.length
            ? html`<h3 class="breakdown-part">Agents</h3>
                ${this.renderSpendTable(this.agentTable, agents, 'Spend by agent', 'agents')}`
            : nothing
        }
        ${
          flows.length
            ? html`<h3 class="breakdown-part">Flows</h3>
                ${this.renderSpendTable(this.flowTable, flows, 'Spend by flow', 'flows')}`
            : nothing
        }
      </div>
    `;
  }

  // Per-definition (per-injection) schema cost for a tool: the whole tool's
  // schema-injection cost amortized across each time its definition was injected
  // into a request. `estimated_schema_cost` is the tool's Total cost (see E).
  private perDefinitionCost(row: GatewayUsageByTool): number {
    return row.estimated_schema_cost / Math.max(row.schema_injections, 1);
  }

  private toolColumns(): SortColumn<GatewayUsageByTool>[] {
    const money = (value: number) =>
      html`<span title=${formatUsdExact(value)}>${formatUsd(value)}</span>`;
    return [
      {
        key: 'tool',
        label: 'Tool',
        numeric: false,
        value: (r) => r.tool_name,
        cell: (row) =>
          html`<div>${row.tool_name}</div>
            ${
              row.server_name
                ? html`<div class="cell-subtitle">${row.server_name}</div>`
                : nothing
            }`,
      },
      {
        key: 'invocations',
        label: 'Invocations',
        numeric: true,
        value: (r) => r.invocation_count,
        cell: (r) => this.formatNumber(r.invocation_count),
      },
      {
        key: 'failed',
        label: 'Failed',
        numeric: true,
        value: (r) => r.failed_invocations,
        cell: (r) => this.formatNumber(r.failed_invocations),
      },
      {
        key: 'schema_tokens',
        label: 'Schema tokens',
        numeric: true,
        value: (r) => r.schema_tokens_total,
        cell: (r) => this.formatNumber(r.schema_tokens_total),
      },
      {
        key: 'total_cost',
        label: 'Total cost',
        numeric: true,
        value: (r) => r.estimated_schema_cost,
        cell: (r) => money(r.estimated_schema_cost),
      },
      {
        key: 'definition_cost',
        label: 'Definition cost',
        numeric: true,
        value: (r) => this.perDefinitionCost(r),
        cell: (r) => money(this.perDefinitionCost(r)),
      },
      {
        key: 'avg_cost',
        label: 'Avg / invocation',
        numeric: true,
        value: (r) => r.avg_cost_per_invocation,
        cell: (r) => money(r.avg_cost_per_invocation),
      },
    ];
  }

  private renderToolsTab() {
    const rows = this.summary?.usage_by_tool || [];
    return html`
      <div class="tab-panel-body">
        ${this.renderToolCostFlagsNotice()}
        ${
          rows.length
            ? this.renderSpendTable(
                this.toolTable,
                rows,
                'Tool schema cost',
                'tools'
              )
            : html`<div class="empty">No tool usage recorded yet.</div>`
        }
      </div>
    `;
  }

  private renderSessionsTab() {
    const pages = this.sessionPages;
    if (pages.error) {
      return html`<div class="empty" role="alert">
        Could not load sessions. ${pages.error}
        <sl-button size="small" @click=${() => void pages.load()}
          >Try again</sl-button
        >
      </div>`;
    }
    const sessions = pages.rows;
    if (pages.loaded && !sessions.length && pages.pageIndex === 0) {
      return html`<div class="empty">No session-attributed usage yet.</div>`;
    }
    this.sessionTable.data = sessions;
    return html`
      <div class="tab-panel-body">
        ${renderDataTableToolbar({
          table: this.sessionTable,
          searchPlaceholder: 'Search this page',
          searchLabel: 'Search the sessions on this page',
          count: pages.countLabel || sessionCountLabel(this.sessionTable),
        })}
        <div class="analytics-table-wrap">
          <data-table
            style="--cell-truncate-max: 10rem"
            .table=${this.sessionTable}
            .rows=${this.sessionTable.rows}
            .loading=${pages.loading}
            label="Session spend"
            noun="sessions"
          ></data-table>
          ${pages.renderPagination()}
        </div>
      </div>
    `;
  }

  private sessionColumns(): Array<ListColumn<GatewayUsageBySession>> {
    const lastActivity = (row: GatewayUsageBySession) =>
      row.last_activity_at || row.last_request_at || '';
    return [
      {
        id: 'session',
        header: 'Session',
        hideable: false,
        firstSort: 'asc',
        // Untitled sessions show their id: one line, the rest on hover.
        truncate: true,
        minWidth: 160,
        value: (row) => this.getSessionTitle(row),
        cell: (row) =>
          row.runtime_session_id
            ? html`<a
                href=${consoleHref(`/console/runtime-sessions?sessionId=${row.runtime_session_id}`)}
                >${this.getSessionTitle(row)}</a
              >`
            : this.getSessionTitle(row),
      },
      {
        id: 'owner',
        header: 'Owner / agent',
        firstSort: 'asc',
        value: (row) => row.agent_name || row.flow_name || '',
        searchText: (row) =>
          [row.agent_name, row.flow_name, row.runtime_principal_name]
            .filter(Boolean)
            .join(' '),
        cell: (row) => this.renderSessionSubjects(row),
      },
      {
        id: 'requests',
        header: 'Requests',
        numeric: true,
        sort: 'number',
        value: (row) => row.request_count,
        searchText: () => '',
        cell: (row) => this.formatNumber(row.request_count),
      },
      {
        id: 'tokens',
        header: 'Tokens',
        numeric: true,
        sort: 'number',
        value: (row) => row.token_usage?.total_tokens || 0,
        searchText: () => '',
        cell: (row) =>
          html`<token-figures
            total-only
            .usage=${row.token_usage || null}
          ></token-figures>`,
      },
      {
        id: 'tokens_detail',
        header: 'Token breakdown',
        group: 'Tokens',
        visible: false,
        searchText: () => '',
        cell: (row) =>
          html`<token-figures
            .usage=${row.token_usage || null}
            expanded
          ></token-figures>`,
      },
      {
        id: 'cost',
        header: 'Cost',
        numeric: true,
        sort: 'number',
        value: (row) => row.estimated_cost,
        searchText: () => '',
        cell: (row) =>
          html`<span title=${formatUsdExact(row.estimated_cost)}
            >${formatUsd(row.estimated_cost)}</span
          >`,
      },
      {
        id: 'last_activity',
        header: 'Last activity',
        sort: 'number',
        value: (row) =>
          lastActivity(row) ? parseUTCDate(lastActivity(row)).getTime() : 0,
        searchText: () => '',
        cell: (row) =>
          lastActivity(row)
            ? parseUTCDate(lastActivity(row)).toLocaleString()
            : '-',
      },
    ];
  }

  private userColumns(): SortColumn<UserGroupRow>[] {
    return [
      {
        key: 'username',
        label: 'User',
        numeric: false,
        value: (r) => r.name,
      },
      {
        key: 'requests',
        label: 'Requests',
        numeric: true,
        value: (r) => r.requests,
        cell: (r) => this.formatNumber(r.requests),
      },
      // Tokens before cost here too: this is a spend table, and the volume
      // is what the money was spent on.
      {
        key: 'tokens',
        label: 'Tokens',
        numeric: true,
        value: (r) => r.tokenUsage?.total_tokens || 0,
        cell: (r) =>
          html`<token-figures
            .usage=${r.tokenUsage}
            expanded
            wrap
          ></token-figures>`,
      },
      {
        key: 'cost',
        label: 'Cost',
        numeric: true,
        value: (r) => r.cost,
        cell: (r) =>
          html`<span title=${formatUsdExact(r.cost)}
            >${formatUsd(r.cost)}</span
          >`,
      },
      {
        key: 'fees',
        label: 'Subscription fees',
        numeric: true,
        value: (r) => r.fees ?? 0,
        cell: (r) => formatUsd(r.fees ?? 0),
      },
    ];
  }

  private renderUsersTab() {
    const rows = this.buildUserGroups();
    if (!rows.length) {
      return html`<div class="empty">No user-attributed usage yet.</div>`;
    }
    return html`
      <div class="tab-panel-body">
        ${
          !this.ownerAttributionAvailable
            ? html`<sl-alert
                variant="neutral"
                open
                class="tools-notice"
                role="status"
              >
                <sl-icon slot="icon" name="info-circle"></sl-icon>
                Owner attribution unavailable: sessions are grouped as
                Unattributed.
              </sl-alert>`
            : nothing
        }
        ${this.renderUserCoverage(rows)}
        ${this.renderSpendTable(this.userTable, rows, 'Spend by user', 'users')}
      </div>
    `;
  }

  /**
   * The Users tab groups the bounded recent-session list, not the whole
   * range, so it says how much of the range it covers instead of passing a
   * partial sum off as the period's per-user spend (cost-settings-3).
   */
  private renderUserCoverage(rows: Array<{ requests: number; cost: number }>) {
    const totalRequests = this.summary?.total_requests || 0;
    const totalCost = this.summary?.estimated_cost || 0;
    const coveredRequests = rows.reduce((sum, row) => sum + row.requests, 0);
    const coveredCost = rows.reduce((sum, row) => sum + row.cost, 0);
    const sessions = this.summary?.usage_by_session?.length || 0;
    const complete =
      coveredRequests >= totalRequests && coveredCost >= totalCost - 0.005;
    const scope = `Grouped from the ${this.formatNumber(sessions)} most recent ${
      sessions === 1 ? 'session' : 'sessions'
    } in ${this.rangeChipLabel()}`;
    return html`<p class="table-scope" data-testid="users-coverage">
      ${
        complete
          ? `${scope}, which cover all of its requests.`
          : `${scope}: ${this.formatNumber(coveredRequests)} of ${this.formatNumber(
              totalRequests
            )} requests and ${formatUsd(coveredCost)} of ${formatUsd(
              totalCost
            )} spend. Older sessions are not counted here.`
      }
    </p>`;
  }

  private renderBudgets() {
    return html`
      <budget-health-card
        id="panel-budgets"
        tabindex="-1"
        .summary=${this.summary}
        .policies=${this.budgetPolicies}
        .teamNames=${this.teamNames}
        .configurable=${this.editPermissions.allows('manage_budgets')}
        .timeRange=${'month'}
        .loadSeries=${true}
        @configure=${() => (this.budgetDialogOpen = true)}
      ></budget-health-card>
    `;
  }

  /**
   * Is this override pricing requests right now? `is_active` is the operator's
   * switch; the effective window is the calendar. A row that is off or out of
   * its window is still worth showing, greyed, because it explains what the
   * account used to pay.
   */
  private overrideStandingOf(
    override: ModelPriceOverride
  ): 'in-force' | 'disabled' | 'expired' | 'pending' {
    if (!override.is_active) return 'disabled';
    const now = Date.now();
    if (
      override.effective_until &&
      parseUTCDate(override.effective_until).getTime() <= now
    ) {
      return 'expired';
    }
    if (
      override.effective_from &&
      parseUTCDate(override.effective_from).getTime() > now
    ) {
      return 'pending';
    }
    return 'in-force';
  }

  private isOverrideInForce(override: ModelPriceOverride): boolean {
    return this.overrideStandingOf(override) === 'in-force';
  }

  /**
   * Why a row is not pricing anything. Switched off, run out, and not started
   * yet are three different answers, and a future-dated override that reads
   * "Inactive" invites somebody to recreate a price that is already coming.
   */
  private overrideStandingLabel(override: ModelPriceOverride): string {
    switch (this.overrideStandingOf(override)) {
      case 'disabled':
        return 'Disabled';
      case 'expired':
        return 'Expired';
      case 'pending':
        return `Starts ${this.formatOverrideDate(override.effective_from)}`;
      default:
        return '';
    }
  }

  /** Active rows first, newest first inside each group. */
  private sortedOverrides(): ModelPriceOverride[] {
    return [...this.pricingOverrides].sort((left, right) => {
      const leftActive = this.isOverrideInForce(left) ? 0 : 1;
      const rightActive = this.isOverrideInForce(right) ? 0 : 1;
      if (leftActive !== rightActive) return leftActive - rightActive;
      return (right.created_at || '').localeCompare(left.created_at || '');
    });
  }

  /** Stored rates are per 1,000 tokens; every price on this page is per 1M. */
  private formatPer1m(value: number | null | undefined) {
    if (typeof value !== 'number') return nothing;
    return html`${formatUsd(value * 1000)}`;
  }

  private formatOverrideDate(value: string | null | undefined): string {
    if (!value) return '';
    const date = parseUTCDate(value);
    if (Number.isNaN(date.getTime())) return '';
    return date.toLocaleDateString(undefined, {
      month: 'short',
      day: 'numeric',
      year: 'numeric',
    });
  }

  /** A one-line summary of what an override charges, for confirm dialogs. */
  private describeOverrideRates(override: ModelPriceOverride): string {
    const parts: string[] = [];
    const per1m = (value: number | null) =>
      typeof value === 'number' ? formatUsd(value * 1000) : null;
    const input = per1m(override.input_price_per_1k);
    const output = per1m(override.output_price_per_1k);
    const cached = per1m(override.cache_read_input_price_per_1k);
    const creation = per1m(override.cache_creation_input_price_per_1k);
    const blended = per1m(override.price_per_1k);
    if (input) parts.push(`input ${input} per 1M`);
    if (output) parts.push(`output ${output} per 1M`);
    if (cached) parts.push(`cached input ${cached} per 1M`);
    if (creation) parts.push(`cache creation ${creation} per 1M`);
    if (blended) parts.push(`blended ${blended} per 1M`);
    if (typeof override.request_price === 'number') {
      parts.push(`${formatUsd(override.request_price)} per request`);
    }
    if (typeof override.discount_percent === 'number') {
      parts.push(`${override.discount_percent}% off list`);
    }
    return parts.length ? parts.join(', ') : 'no rates set';
  }

  private modelPriceHref(id: string): string {
    const href = consoleHref('/console/ai-models/' + encodeURIComponent(id));
    if (!isNewConsole()) return href;
    const back = location.pathname + location.search + location.hash;
    return href + '?' + new URLSearchParams({ pricing: 'edit', back });
  }

  private renderOverrideRow(override: ModelPriceOverride) {
    const inForce = this.isOverrideInForce(override);
    const notes = override.notes || '';
    return html`
      <tr
        class=${inForce ? '' : 'override-inactive'}
        data-override-id=${override.id}
        data-testid="override-row"
      >
        <td>
          ${
            override.ai_model_id
              ? html`<a
                  class="override-model-link"
                  href=${this.modelPriceHref(override.ai_model_id)}
                  >${override.model_alias}</a
                >`
              : html`${override.model_alias}`
          }
          <div class="override-model-meta">
            ${override.provider_name || ''}
            ${
              inForce
                ? nothing
                : html`<sl-badge
                    class="chip"
                    pill
                    variant="neutral"
                    data-testid="override-standing"
                    >${this.overrideStandingLabel(override)}</sl-badge
                  >`
            }
          </div>
        </td>
        <td>${this.formatPer1m(override.input_price_per_1k)}</td>
        <td>${this.formatPer1m(override.output_price_per_1k)}</td>
        <td>${this.formatPer1m(override.cache_read_input_price_per_1k)}</td>
        <td>${this.formatPer1m(override.cache_creation_input_price_per_1k)}</td>
        <td>
          ${
            typeof override.request_price === 'number'
              ? html`<span title=${formatUsdExact(override.request_price)}
                  >${formatUsd(override.request_price)}</span
                >`
              : nothing
          }
        </td>
        <td>${this.formatOverrideDate(override.effective_from)}</td>
        <td>${this.formatOverrideDate(override.effective_until)}</td>
        <td>${this.formatOverrideDate(override.created_at)}</td>
        <td class="override-notes" title=${notes}>
          ${notes.length > 40 ? `${notes.slice(0, 40)}...` : notes}
        </td>
        <td class="override-actions">
          <sl-tooltip
            content=${!this.editPermissions.allows('edit_ai_models') ? 'Requires edit_ai_models' : ''}
            ><sl-button
              ?disabled=${!this.editPermissions.allows('edit_ai_models')}
              size="small"
              data-testid="edit-override"
              @click=${() => this.openPriceOverrideEditor(override)}
              >Edit</sl-button
            ></sl-tooltip
          >
          <sl-tooltip
            content=${!this.editPermissions.allows('edit_ai_models') ? 'Requires edit_ai_models' : ''}
            ><sl-button
              ?disabled=${!this.editPermissions.allows('edit_ai_models')}
              size="small"
              data-testid="remove-override"
              @click=${() => {
                this.overrideActionError = null;
                this.overrideRemoveTarget = override;
              }}
              >Remove</sl-button
            ></sl-tooltip
          >
        </td>
      </tr>
    `;
  }

  private renderOverridesTable() {
    const overrides = this.sortedOverrides();
    if (!overrides.length) {
      return html`<div class="override-empty">
        No price overrides yet. Every model is costed from the provider catalog.
      </div>`;
    }
    return html`
      <div class="analytics-table-wrap">
        <div class="table-scroll">
          <table class="styled-table" aria-label="Price overrides">
            <thead>
              <tr>
                <th scope="col">Model</th>
                <th scope="col">Input / 1M</th>
                <th scope="col">Output / 1M</th>
                <th scope="col">Cached input / 1M</th>
                <th scope="col">Cache creation / 1M</th>
                <th scope="col">Per request</th>
                <th scope="col">Effective from</th>
                <th scope="col">Effective until</th>
                <th scope="col">Created</th>
                <th scope="col">Notes</th>
                <th scope="col">Actions</th>
              </tr>
            </thead>
            <tbody>
              ${overrides.map((override) => this.renderOverrideRow(override))}
            </tbody>
          </table>
        </div>
      </div>
    `;
  }

  /**
   * What is left to do after an override is gone: usage already recorded under
   * it keeps the cost it was given. The reprice control itself lives on the
   * model detail page, so this points there rather than duplicating it.
   */
  private renderOverrideRemovedNotice() {
    const removed = this.overrideRemoved;
    if (!removed) return nothing;
    const usage = (this.summary?.usage_by_model ?? []).find(
      (row) => row.model_alias === removed.model_alias
    );
    return html`
      <div
        class="override-removed-notice"
        role="status"
        data-testid="override-removed-notice"
      >
        Override removed for ${removed.model_alias}. New requests are costed
        from the catalog.
        ${
          usage && usage.request_count > 0
            ? html`<span data-testid="override-reprice-pointer">
                Rows recorded under the override keep the old cost until they
                are repriced.
                ${
                  removed.ai_model_id
                    ? html`<a href=${this.modelPriceHref(removed.ai_model_id)}
                        >Reprice on the model page</a
                      >`
                    : nothing
                }
              </span>`
            : nothing
        }
      </div>
    `;
  }

  private renderPricing() {
    const activeCount = this.pricingOverrides.filter((override) =>
      this.isOverrideInForce(override)
    ).length;
    return html`
      <sl-card id="panel-pricing" tabindex="-1">
        ${this.renderSectionHeader('tags', 'Pricing overrides')}
        <div class="action-card-body">
          <div>
            Use negotiated rates or credits when the default provider estimate
            is not the price your account actually pays.
          </div>
          <div class="policy-summary-row">
            <span class="policy-summary-label">Active overrides</span>
            <span class="policy-summary-value"
              >${this.formatNumber(activeCount)}</span
            >
          </div>
          ${
            this.overrideActionError && !this.overrideRemoveTarget
              ? html`<div
                  class="override-error"
                  role="alert"
                  data-testid="override-action-error"
                >
                  ${this.overrideActionError}
                </div>`
              : nothing
          }
          ${this.renderOverrideRemovedNotice()} ${this.renderOverridesTable()}
          <sl-tooltip
            content=${!this.editPermissions.allows('edit_ai_models') ? 'Requires edit_ai_models' : ''}
            ><sl-button
              ?disabled=${!this.editPermissions.allows('edit_ai_models')}
              variant="primary"
              @click=${() => this.openPriceOverrideEditor(null)}
            >
              <sl-icon slot="prefix" name="plus"></sl-icon>
              Add price override
            </sl-button></sl-tooltip
          >
        </div>
      </sl-card>
    `;
  }

  private renderControls() {
    return html`
      <div class="actions-stack">
        ${this.contextError ? html`<sl-alert variant="warning" open>${this.contextError}<sl-button @click=${() => void this.loadContext()}>Retry</sl-button></sl-alert>` : nothing}
        ${this.contextLoading ? html`<div role="status"><sl-spinner></sl-spinner> Loading cost settings…</div>` : nothing}
        ${this.budgetContextReady ? this.renderBudgets() : nothing}
        ${this.pricingContextReady && this.modelPriceOverridesEnabled ? this.renderPricing() : nothing}
      </div>
    `;
  }

  // Expensive-tool-definition insight, shown inside the Tools tab. When there
  // are flags we keep the richer <tool-cost-flags-panel>; when there are none
  // we degrade to a single-line muted notice rather than a full standalone card.
  private renderToolCostFlagsNotice() {
    // Without the analysis nothing was looked at, so nothing is said.
    if (!flagsToolCosts(this.featureFlags) || this.toolFlagCount === null)
      return nothing;
    if (this.toolFlagCount > 0) {
      return html`
        <div class="tool-cost-flags-section">
          <div
            class="section-title"
            style="margin-bottom: var(--sl-spacing-small);"
          >
            <sl-icon name="exclamation-triangle"></sl-icon>
            <span>Expensive tool definitions</span>
          </div>
          <tool-cost-flags-panel></tool-cost-flags-panel>
        </div>
      `;
    }
    return html`
      <sl-alert variant="neutral" open class="tools-notice" role="status">
        <sl-icon slot="icon" name="info-circle"></sl-icon>
        No expensive tool definitions flagged: your agents' tool schemas look
        efficient. Sort by total cost or schema tokens to spot the priciest
        tools.
      </sl-alert>
    `;
  }

  private renderRemoveOverrideDialog() {
    const target = this.overrideRemoveTarget;
    return html`
      <sl-dialog
        label="Remove price override"
        data-testid="remove-override-dialog"
        ?open=${target !== null}
        @sl-after-hide=${(event: Event) => {
          if (event.target === event.currentTarget) {
            this.overrideRemoveTarget = null;
          }
        }}
      >
        ${
          target
            ? html`
                <p class="dialog-description">
                  Remove the override for
                  ${target.model_alias}${
                    target.provider_name ? ` (${target.provider_name})` : ''
                  }?
                  It charges
                  ${this.describeOverrideRates(target)}${
                    target.effective_from
                      ? `, effective from ${this.formatOverrideDate(
                          target.effective_from
                        )}`
                      : ''
                  }.
                  New requests fall back to the provider catalog, and usage
                  already recorded keeps the cost it was given until it is
                  repriced.
                </p>
                ${
                  this.overrideActionError
                    ? html`<div
                        class="override-error"
                        role="alert"
                        data-testid="override-action-error"
                      >
                        ${this.overrideActionError}
                      </div>`
                    : nothing
                }
              `
            : nothing
        }
        <div slot="footer">
          <sl-button
            data-testid="cancel-remove-override"
            @click=${() => (this.overrideRemoveTarget = null)}
          >
            Cancel
          </sl-button>
          <sl-tooltip
            content=${!this.editPermissions.allows('edit_ai_models') ? 'Requires edit_ai_models' : ''}
            ><sl-button
              ?disabled=${!this.editPermissions.allows('edit_ai_models')}
              variant="danger"
              data-testid="confirm-remove-override"
              .loading=${this.overrideRemoving}
              @click=${() => void this.removeOverride()}
            >
              Remove override
            </sl-button></sl-tooltip
          >
        </div>
      </sl-dialog>
    `;
  }

  private renderPriceOverrideDialog() {
    const editing = this.priceEditOverride !== null;
    return html`
      <sl-dialog
        label=${editing ? 'Edit price override' : 'Add price override'}
        ?open=${this.priceDialogOpen}
        @sl-after-hide=${(event: Event) => {
          if (event.target === event.currentTarget) {
            this.priceDialogOpen = false;
            this.priceEditOverride = null;
          }
        }}
      >
        <p class="dialog-description">
          Override model prices when your Enterprise account has negotiated
          rates, credits, or provider-specific billing terms.
        </p>
        ${
          this.priceFormError
            ? html`<div
                class="override-error"
                role="alert"
                data-testid="override-form-error"
              >
                ${this.priceFormError}
              </div>`
            : nothing
        }
        <div class="form-grid">
          <sl-input
            label="Model alias"
            placeholder="openai/gpt-4o"
            list="cost-model-aliases"
            .value=${this.priceModelAlias}
            @sl-input=${(event: Event) =>
              (this.priceModelAlias = (event.target as HTMLInputElement).value)}
          ></sl-input>
          <datalist id="cost-model-aliases">
            ${this.aiModels.map((model) => {
              const gateway = model.meta_data?.gateway as
                Record<string, unknown> | undefined;
              const alias =
                typeof gateway?.model_alias === 'string'
                  ? gateway.model_alias
                  : model.model_identifier;
              return html`<option value=${alias}></option>`;
            })}
          </datalist>
          <sl-input
            label="Provider"
            placeholder="openai"
            .value=${this.priceProvider}
            @sl-input=${(event: Event) =>
              (this.priceProvider = (event.target as HTMLInputElement).value)}
          ></sl-input>
          <sl-select
            label="Override type"
            .value=${this.priceMode}
            @sl-change=${(event: Event) =>
              (this.priceMode = (event.target as HTMLSelectElement).value as
                | 'custom_token_price'
                | 'fixed_request_price'
                | 'discount'
                | 'prepaid_tokens'
                | 'prepaid_credit')}
          >
            <sl-option value="custom_token_price">Custom token price</sl-option>
            <sl-option value="fixed_request_price"
              >Fixed request price / free usage</sl-option
            >
            <sl-option value="discount">Discount off list price</sl-option>
            <sl-option value="prepaid_tokens">Prepaid token balance</sl-option>
            <sl-option value="prepaid_credit">Prepaid dollar credit</sl-option>
          </sl-select>
          ${
            this.priceMode === 'custom_token_price'
              ? html`
                  <sl-input
                    label="Input $ / 1K"
                    type="number"
                    min="0"
                    step="0.0001"
                    .value=${this.priceInput}
                    @sl-input=${(event: Event) =>
                      (this.priceInput = (
                        event.target as HTMLInputElement
                      ).value)}
                  ></sl-input>
                  <sl-input
                    label="Output $ / 1K"
                    type="number"
                    min="0"
                    step="0.0001"
                    .value=${this.priceOutput}
                    @sl-input=${(event: Event) =>
                      (this.priceOutput = (
                        event.target as HTMLInputElement
                      ).value)}
                  ></sl-input>
                  <sl-input
                    label="Blended $ / 1K (optional)"
                    type="number"
                    min="0"
                    step="0.0001"
                    .value=${this.pricePer1k}
                    @sl-input=${(event: Event) =>
                      (this.pricePer1k = (
                        event.target as HTMLInputElement
                      ).value)}
                  ></sl-input>
                `
              : nothing
          }
          ${
            this.priceMode === 'fixed_request_price'
              ? html`
                  <sl-input
                    label="Request price"
                    help-text="Use 0 for free usage."
                    type="number"
                    min="0"
                    step="0.0001"
                    .value=${this.requestPrice}
                    @sl-input=${(event: Event) =>
                      (this.requestPrice = (
                        event.target as HTMLInputElement
                      ).value)}
                  ></sl-input>
                `
              : nothing
          }
          ${
            this.priceMode === 'discount'
              ? html`
                  <sl-input
                    label="Discount percent"
                    type="number"
                    min="0"
                    max="100"
                    step="0.01"
                    .value=${this.discountPercent}
                    @sl-input=${(event: Event) =>
                      (this.discountPercent = (
                        event.target as HTMLInputElement
                      ).value)}
                  ></sl-input>
                `
              : nothing
          }
          ${
            this.priceMode === 'prepaid_tokens'
              ? html`
                  <sl-input
                    label="Prepaid token balance"
                    type="number"
                    min="0"
                    step="1"
                    .value=${this.prepaidTokens}
                    @sl-input=${(event: Event) =>
                      (this.prepaidTokens = (
                        event.target as HTMLInputElement
                      ).value)}
                  ></sl-input>
                `
              : nothing
          }
          ${
            this.priceMode === 'prepaid_credit'
              ? html`
                  <sl-input
                    label="Prepaid credit balance"
                    type="number"
                    min="0"
                    step="0.01"
                    .value=${this.prepaidCredit}
                    @sl-input=${(event: Event) =>
                      (this.prepaidCredit = (
                        event.target as HTMLInputElement
                      ).value)}
                  ></sl-input>
                `
              : nothing
          }
          <sl-input
            label="Currency"
            maxlength="3"
            help-text=${
              this.priceCurrency.toUpperCase() !== 'USD'
                ? 'Non-USD prices are converted to USD when recorded.'
                : ''
            }
            .value=${this.priceCurrency}
            @sl-input=${(event: Event) =>
              (this.priceCurrency = (event.target as HTMLInputElement).value)}
          ></sl-input>
          ${
            this.priceCurrency.toUpperCase() !== 'USD'
              ? html`
                  <sl-input
                    label="FX rate to USD"
                    help-text="How many USD one ${this.priceCurrency.toUpperCase()} is worth (contract rate). Required for non-USD overrides."
                    type="number"
                    min="0"
                    step="0.0001"
                    .value=${this.priceFxRate}
                    @sl-input=${(event: Event) =>
                      (this.priceFxRate = (
                        event.target as HTMLInputElement
                      ).value)}
                  ></sl-input>
                `
              : nothing
          }
        </div>
        <div slot="footer">
          <sl-button
            @click=${() => {
              this.priceDialogOpen = false;
              this.priceEditOverride = null;
            }}
          >
            Cancel
          </sl-button>
          <sl-tooltip
            content=${!this.editPermissions.allows('edit_ai_models') ? 'Requires edit_ai_models' : ''}
            ><sl-button
              ?disabled=${!this.editPermissions.allows('edit_ai_models')}
              variant="primary"
              data-testid="save-override"
              .loading=${this.saving}
              @click=${async () => {
                await this.savePriceOverride();
                if (!this.priceFormError) {
                  this.priceDialogOpen = false;
                }
              }}
            >
              Save override
            </sl-button></sl-tooltip
          >
        </div>
      </sl-dialog>
    `;
  }

  private renderDialogs() {
    return html`
      ${html`
        <sl-dialog
          label="Configure budget limits"
          ?open=${this.budgetDialogOpen}
          @sl-after-hide=${(event: Event) => {
            if (event.target === event.currentTarget) {
              this.budgetDialogOpen = false;
            }
          }}
        >
          ${
            this.budgetDialogOpen
              ? html`
                  <budget-policy-editor
                    .readOnly=${!this.editPermissions.allows('manage_budgets')}
                    billingEnabled
                    @budget-policies-changed=${this.handleBudgetPoliciesChanged}
                  ></budget-policy-editor>
                `
              : nothing
          }
          <div slot="footer">
            <sl-button @click=${() => (this.budgetDialogOpen = false)}>
              Close
            </sl-button>
          </div>
        </sl-dialog>
      `}
      ${
        this.modelPriceOverridesEnabled
          ? html`${this.renderPriceOverrideDialog()}
            ${this.renderRemoveOverrideDialog()}`
          : null
      }
    `;
  }

  private renderToolbar() {
    return html`
      <div class="toolbar ${this.section ? 'page-bar' : ''}">
        ${this.section === 'breakdowns' ? this.renderPicker() : nothing}
        <time-range-select
          size=${this.section ? 'medium' : 'small'}
          ariaLabel="Cost date range"
          .value=${this.digestPeriod ? 'digest' : this.selectedRange}
          .options=${this.digestPeriod ? [{ value: 'digest', label: this.custom ? 'Custom' : 'Digest period' }, ...DATE_RANGE_OPTIONS] : DATE_RANGE_OPTIONS}
          @range-change=${this.handleRangeChange}
        ></time-range-select>
        ${this.requestedPeriod && !this.section ? this.renderPicker() : nothing}
        ${this.requestedPeriod ? customDates(this.investigate) : nothing}
        <span class="range-window" title=${this.rangeWindowTitle()}
          >${this.rangeWindowLabel()}</span
        >
        ${this.section ? nothing : this.renderSpendSettings()}
        ${!this.section || this.section === 'breakdowns' ? this.requestLink(this.scope) : nothing}
        ${this.section === 'breakdowns' ? html`<a href=${SPEND_OUTLIERS_HREF}>Outlier alerts</a>` : nothing}
        ${
          Object.keys(this.scope).length
            ? html`<div class="investigation">
                Gateway request filters ·
                ${Object.entries(this.scope)
                  .map(([key, value]) => key + ' ' + value)
                  .join(' · ')}
                <sl-button
                  size="small"
                  @click=${() => {
                    this.scope = {};
                    replaceListFilters({
                      agent: null,
                      model: null,
                      provider: null,
                      flow: null,
                      flow_id: null,
                    });
                  }}
                  >Clear filters</sl-button
                >
              </div>`
            : nothing
        }
      </div>
    `;
  }

  private renderLoadError() {
    return this.error
      ? html`<sl-alert variant="danger" open role="alert" aria-live="assertive"
          >${this.error}<sl-button @click=${() => void this.load()}
            >Retry</sl-button
          ></sl-alert
        >`
      : nothing;
  }

  render() {
    if (consoleSessionResolving() && !this.breakdownsStarted)
      return html`<view-header headerText="Spend"></view-header>`;
    const params = new URLSearchParams(location.search);
    const run = params.get('flow_execution_id');
    if (isNewConsole() && run && /^[\w-]+$/.test(run))
      return this.renderRunSpend(run);
    if (isNewConsole() && params.has('conversation_id'))
      return html`<conversation-activity
        section="spend"
        .conversation=${params.get('conversation_id')}
      ></conversation-activity>`;
    if (
      location.pathname === '/console/spend/budgets' ||
      (isNewConsole() && consolePanel(location.pathname, params) === 'budgets')
    ) {
      const type = params.get('subject_type');
      const id = params.get('subject_id');
      const scoped =
        type &&
        id &&
        ['managed_agent', 'ai_model', 'team', 'user', 'api_key'].includes(type);
      return html`<div class="page ${isNewConsole() ? 'budgets-page' : ''}">
        <view-header
          headerText="Budgets"
          description=${isNewConsole() ? 'Warnings apply to each period. New priced calls must fit every limit.' : ''}
        >
          ${isNewConsole() && this.editPermissions.allows('manage_budgets') ? html`<sl-button slot="main-column" variant="primary" @click=${() => this.renderRoot.querySelector('budget-policy-editor')?.openEditor()}>Set a budget</sl-button>` : nothing}
        </view-header>
        ${keyed(
          (scoped ? type + '/' + id : 'all') +
            (params.get('dialog') || '') +
            (params.get('policy') || ''),
          html`<budget-policy-editor
            .page=${true}
            .builtin=${this.featureFlags.preloop_agent === true}
            .subjectType=${scoped ? type : undefined}
            .subjectId=${scoped ? id : undefined}
            .readOnly=${!this.editPermissions.allows('manage_budgets')}
            .billingEnabled=${this.billingEnabled}
            @budget-policies-changed=${this.handleBudgetPoliciesChanged}
          ></budget-policy-editor>`
        )}
      </div>`;
    }
    if (isNewConsole()) return this.renderConsoleSpend(params);
    // A slower call never blanks a card that already has an answer: the first
    // load gets the spinner, a range change keeps the previous numbers at 60%
    // with aria-busy until the new ones arrive.
    const hasAnswer = this.summary !== null;
    const updating = this.loading && hasAnswer;
    const showDetails = hasAnswer && !this.usingSnapshot;
    const body = html`
      ${this.activeAccountLabel ? html`<p class="active-account">Active account: ${this.activeAccountLabel}</p>` : nothing}
      ${this.renderDigestNotice()} ${this.renderToolbar()}
      ${this.renderLoadError()}
      ${
        hasAnswer || (this.loading && !this.error)
          ? html`
              <div
                class="results ${updating ? 'is-updating' : ''}"
                aria-busy=${updating ? 'true' : 'false'}
              >
                ${
                  updating
                    ? html`<div role="status" class="refresh-status">
                        <sl-spinner></sl-spinner>
                        <span
                          >${
                            this.usingSnapshot
                              ? 'Showing saved totals while refreshing…'
                              : 'Refreshing cost totals…'
                          }</span
                        >
                      </div>`
                    : nothing
                }
                ${
                  hasAnswer
                    ? html`${this.renderMetrics()}
                      ${this.renderUnpricedNotice()}
                      ${this.currentPeriod ? this.renderAccountingFindings() : nothing}`
                    : html`<sl-card>
                        <div
                          class="loading-state"
                          role="status"
                          aria-live="polite"
                          aria-busy="true"
                        >
                          <sl-spinner></sl-spinner>
                          <span>Loading cost analytics…</span>
                        </div>
                      </sl-card>`
                }
                ${
                  // One element for the whole load: it starts on the window
                  // the page asked for and keeps it when the answer lands.
                  (this.currentPeriod ?? this.requestedPeriod)
                    ? html`<spend-chart
                        .period=${this.currentPeriod ?? this.requestedPeriod}
                        .investigate=${(period: DigestPeriod) => this.investigate(period, true)}
                        .snapshotWindow=${this.snapshotWindow}
                      ></spend-chart>`
                    : nothing
                }
                ${
                  showDetails
                    ? html`
                        ${['subscription', 'pricing', 'imported'].map(
                          (section) =>
                            this.sectionStates[section] &&
                            this.sectionStates[section] !== 'ready'
                              ? this.renderSectionState(section)
                              : nothing
                        )}
                        ${this.renderSubscriptionUsage()}
                        ${this.renderCatalogInfo()}
                      `
                    : nothing
                }
                ${
                  showDetails || (this.loading && this.requestedPeriod)
                    ? html`<div class="column-layout dashboard extra-wide">
                        <div
                          class="main-column ${this.mainExpanded ? 'expanded' : ''}"
                        >
                          ${this.renderBreakdown()}
                          ${showDetails ? this.renderImportedUsage() : nothing}
                        </div>
                        ${
                          showDetails
                            ? html`<div class="side-column">
                                <hosted-allowance compact></hosted-allowance>
                                ${this.renderControls()}
                              </div>`
                            : nothing
                        }
                      </div>`
                    : nothing
                }
              </div>
            `
          : nothing
      }
    `;
    return html`
      <div class="page">
        <view-header
          headerText="Spend"
          description="Estimated gateway spend by attribution. Imported GitHub Copilot and Claude Code usage is separate. Check reconciliation for billed amounts."
        ></view-header>
        <allowance-notice></allowance-notice>
        ${body} ${this.renderDialogs()}
      </div>
    `;
  }

  /**
   * The new console: Spend itself, or the one part of it the address names.
   * Each part loads only what it shows.
   */
  private renderConsoleSpend(params: URLSearchParams) {
    if (this.section) return this.renderSpendPart(this.section, params);
    const canBudget = this.editPermissions.allows('manage_budgets');
    return html`
      <div class="page console-page-body">
        <view-header headerText="Spend" description="Estimated spend in USD.">
          <sl-button
            slot="main-column"
            variant="primary"
            href=${consoleHref('/console/spend/budgets?dialog=set')}
            ?disabled=${!canBudget}
            title=${canBudget ? '' : 'Requires manage_budgets'}
            >Set a budget</sl-button
          >
        </view-header>
        <allowance-notice always></allowance-notice>
        <spend-console .canManageBudgets=${canBudget}></spend-console>
      </div>
    `;
  }

  private renderSpendPart(part: SpendPart, params: URLSearchParams) {
    const [title, description] = SPEND_PARTS[part];
    const updating = this.loading && this.summary !== null;
    const body =
      part === 'pricing'
        ? this.renderPricingPart(params)
        : !this.summary && !(part === 'imports' && this.currentPeriod)
          ? this.error || !this.loading
            ? nothing
            : part === 'breakdowns' && this.activeTab in this.pendingTables
              ? html`<div class="main-column">
                  <sl-card class="analytics-card"
                    ><div class="chosen-above">
                      ${this.renderPendingBreakdown(this.activeTab)}
                    </div></sl-card
                  >
                </div>`
              : html`<div class="loading-state" role="status" aria-busy="true">
                  <sl-spinner></sl-spinner>
                  <span>Loading ${title.toLowerCase()}…</span>
                </div>`
          : html`<div
              class="results ${updating ? 'is-updating' : ''}"
              aria-busy=${updating ? 'true' : 'false'}
            >
              ${part === 'imports' ? this.renderImportsPart() : this.renderBreakdownsPart()}
            </div>`;
    return html`
      <div class="page console-page-body">
        <view-header
          headerText=${title}
          description=${description}
        ></view-header>
        ${this.activeAccountLabel ? html`<p class="active-account">Active account: ${this.activeAccountLabel}</p>` : nothing}
        ${this.renderDigestNotice()}
        ${this.digestBlocked ? nothing : html`${this.renderToolbar()} ${this.renderLoadError()} ${body}`}
        ${this.renderDialogs()}
      </div>
    `;
  }

  /** What the prices are, which ones are missing, and what they change. */
  private renderPricingPart(params: URLSearchParams) {
    const canApply =
      this.editPermissions.allows('manage_budgets') && this.billingEnabled;
    return html`
      ${this.renderContextError()}
      ${
        this.pricingContextReady && !this.modelPriceOverridesEnabled
          ? html`<p>
              This server uses catalog prices only, so a model outside the
              public catalog cannot be priced here.
              <a href=${MODEL_PRICING_DOCS_URL} target="_blank" rel="noopener"
                >How model prices work</a
              >
            </p>`
          : nothing
      }
      <spend-pricing-models
        .usage=${this.sectionStates.models === 'ready' ? (this.summary?.usage_by_model ?? []) : undefined}
        .usageFailed=${this.error !== null || this.sectionStates.models === 'error'}
        .periodStart=${this.currentPeriod?.startDate ?? ''}
        .periodEnd=${this.currentPeriod?.endDate ?? ''}
        .ownModels=${this.ownModels}
        .canSetPrice=${this.modelPriceOverridesEnabled && this.editPermissions.allows('edit_ai_models')}
        .canAccept=${this.editPermissions.allows('manage_agents')}
        .canApplyPast=${canApply}
        .openFirst=${params.get('show') === 'missing'}
        @models-settled=${() => (this.listSettled = true)}
        @price-saved=${() => void this.loadContext()}
        @apply-past=${(event: ApplyPastEvent) => this.pastUsage?.openReprice(event.detail.since)}
      ></spend-pricing-models>
      ${this.sectionStates.models === 'error' ? this.renderSectionState('models') : nothing}
      <div class="after-list" ?hidden=${!this.listSettled}>
        ${this.pricingContextReady && this.modelPriceOverridesEnabled ? this.renderPricing() : nothing}
        ${
          canApply
            ? html`<section class="past-usage">
                <h2>Past usage</h2>
                <p>
                  Prices apply to new requests only. To use them for requests
                  already made, review the change first.
                </p>
                <sl-button
                  size="small"
                  @click=${() => void this.handleReprice()}
                  >Apply to past usage</sl-button
                >
              </section>`
            : nothing
        }
        ${this.renderCatalogInfo()}
        <spend-console
          repriceOnly
          .canManageBudgets=${this.editPermissions.allows('manage_budgets')}
          @past-usage-applied=${() => void this.load()}
        ></spend-console>
      </div>
    `;
  }

  private get pastUsage() {
    return this.renderRoot.querySelector('spend-console');
  }

  private renderContextError() {
    return this.contextError
      ? html`<sl-alert variant="warning" open
          >${this.contextError}<sl-button
            @click=${() => void this.loadContext()}
            >Retry</sl-button
          ></sl-alert
        >`
      : nothing;
  }

  /** The breakdown first: it is what the page is for. Totals follow. */
  private renderBreakdownsPart() {
    const period = this.currentPeriod ?? this.requestedPeriod;
    return html`
      <div class="main-column ${this.mainExpanded ? 'expanded' : ''}">
        ${this.renderBreakdown()}
      </div>
      <div class="after-list" ?hidden=${!this.listSettled}>
        ${this.renderMetrics()}
        ${
          period
            ? html`<spend-chart
                .period=${period}
                .investigate=${(next: DigestPeriod) => this.investigate(next, true)}
                .snapshotWindow=${this.snapshotWindow}
              ></spend-chart>`
            : nothing
        }
        <div class="actions-stack">
          <hosted-allowance compact></hosted-allowance>
          ${this.renderContextError()}
          ${this.budgetContextReady ? this.renderBudgets() : nothing}
        </div>
      </div>
    `;
  }

  /** Usage the gateway did not meter, and what providers say they charged. */
  private renderImportsPart() {
    const pending = ['subscription', 'imported'].filter(
      (section) =>
        this.sectionStates[section] && this.sectionStates[section] !== 'ready'
    );
    return html`
      ${this.currentPeriod ? this.renderAccountingFindings() : nothing}
      ${this.renderContextError()}
      ${
        this.reconciliationEnabled
          ? html`<section class="spend-part">
              <h2>Reconciliation</h2>
              ${this.renderTab('reconciliation', () => this.renderReconciliationTab())}
            </section>`
          : nothing
      }
      <section class="spend-part">
        <h2>Copilot and Claude Code</h2>
        ${this.renderTab('copilot', () => this.renderCopilotTab())}
      </section>
      ${pending.map((section) => this.renderSectionState(section))}
      ${this.renderImportedUsage()} ${this.renderSubscriptionUsage()}
    `;
  }
}
