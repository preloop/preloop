import { consoleHref, legacyConsolePath } from '../../console-route-aliases';
import '@shoelace-style/shoelace/dist/components/visually-hidden/visually-hidden.js';
import { historyStateForNavigation } from '../../utils/in-app-history';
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
import { parseDigestLink, type DigestPeriod } from '../../utils/digest-period';
import { REST_API_PREFIX } from '../../api-path';
import { ConsoleStatus } from '../../controllers/console-status';
import { parseUTCDate } from '../../utils/date';
import { formatUsd, formatUsdExact } from '../../utils/money';
import { billingAttribution } from '../../utils/billing-attribution';
import { LitElement, html, css, nothing, unsafeCSS } from 'lit';
import type { TemplateResult } from 'lit';
import { customElement, state } from 'lit/decorators.js';

import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/progress-bar/progress-bar.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '../../components/view-header.ts';
import '../../components/token-figures.ts';
import '../../components/time-range-select.ts';
import '../../components/history-cutoff-row.ts';
import {
  fetchWithAuth,
  getAccountAgent,
  getAccountDetails,
  getAccountGatewayUsageSearch,
  getAccountGatewayUsageSummary,
  getAccountRateLimitReport,
  getUsageNudges,
  type AnalyticsWindow,
  type GatewayUsageSummaryParams,
} from '../../api';
import type {
  AccountGatewayUsageSearchResponse,
  AccountGatewayUsageSummaryResponse,
  AccountRateLimitReportResponse,
  RateLimitSnapshotItem,
  GatewayBudgetSummary,
  GatewayTokenUsage,
  GatewayUsageSearchResultItem,
  GatewayUsageByDay,
  GatewayUsageByFlow,
  GatewayUsageByModel,
  GatewayUsageBySession,
} from '../../types';
import { SessionPages } from '../../controllers/session-pages';
import '../../table/table-state';
import '../../table/table-pagination';
import consoleStyles from '../../styles/console-styles.css?inline';
import { tableScrollStyles } from '../../styles/table-scroll';
import { totalTokensOf } from '../../components/token-figures';
import {
  ListTable,
  dataTableStyles,
  listTableStyles,
  renderDataTableToolbar,
} from '../../table';
import type { ListColumn } from '../../table';
import '../../table/data-table';
import { sessionCountLabel } from '../../utils/session-count';
import { replaceListFilters } from '../../utils/list-filter-url';
import { shortExecutionId } from '../../utils/execution-subject';
import {
  isHistoryUnavailable,
  requestHistoryUpgrade,
} from '../../utils/history-window';
import { analyticsWindow } from '../../utils/usage-nudges';
import '../../components/capability-extension';
import '../../components/collapsible-section';
import { isNewConsole } from '../../utils/console-preferences';
import {
  type GatewayConsole,
  usageCsvColumns,
  usageCsvLookup,
} from './gateway-console';
import {
  formatTimeRangeWindow,
  normalizeTimeRangeKey,
  resolvePreviousTimeRange,
  resolveTimeRange,
  ceilToMinute,
  timeRangeShortLabel,
  timeRangeComparisonLabel,
  type TimeRangeKey,
} from '../../utils/time-range';

// The page carries one range control, the shared `time-range-select`, with the
// same vocabulary as the Overview and Cost. The window itself comes from
// `utils/time-range`, so "30d" here is the same 30 days Cost and the model
// detail page ask the server for.
const DATE_RANGE_OPTIONS: Array<{ value: TimeRangeKey; label: string }> = [
  { value: 'today', label: 'Today' },
  { value: 'this-week', label: 'This week' },
  { value: 'this-month', label: 'This month' },
  { value: 'last-month', label: 'Last month' },
  { value: 'last-24h', label: '24h' },
  { value: 'last-7', label: '7d' },
  { value: 'last-30', label: '30d' },
  { value: 'last-90', label: '90d' },
  { value: 'last-365', label: '1y' },
  // The window with no bounds. The console lost it when the Filters card
  // went; the shared util has always been able to resolve it.
  { value: 'all', label: 'All time' },
];

/**
 * Default page sizes that keep Gateway traffic within three viewports at
 * 1440x900 (#1585); the pager offers the larger sizes.
 */
export const API_USAGE_SESSION_PAGE = 5;
export const API_USAGE_BREAKDOWN_PAGE = 5;

@customElement('api-usage-view')
export class ApiUsageView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state() private exportingUsage = false;
  /** Coverage headline of the new console, from Gateway traffic. */
  @state() private trafficHeadline = '';

  @state()
  private summary: AccountGatewayUsageSummaryResponse | null = null;

  // The window before the selected one, so spend can say "vs prior 30d"
  // instead of a bare dollar figure.
  @state()
  private previousSummary: AccountGatewayUsageSummaryResponse | null = null;

  @state()
  private searchResults: AccountGatewayUsageSearchResponse | null = null;

  @state()
  private rateLimitReport: AccountRateLimitReportResponse | null = null;

  @state()
  private loading = true;

  @state()
  private error: string | null = null;

  @state()
  private selectedRange: TimeRangeKey = 'last-30';

  /** The plan's analytics window, or null when there is none. */
  @state()
  private historyWindow: AnalyticsWindow | null = null;

  /**
   * Whether the window on screen is one the person picked.
   *
   * The paywall modal follows a user action and nothing else, and
   * `loadSummary()` runs for both the automatic first load and a chosen
   * range. Keeping the answer in a flag means the invariant holds because
   * the code says so, not because today's default range happens to sit
   * inside every plan's window.
   */
  private rangeChosenByUser = false;

  @state()
  private searchQuery = '';

  // The search is its own request against its own card, so it has its own
  // busy flag and its own error rather than blanking the page's numbers.
  @state()
  private searchLoading = false;

  @state()
  private searchError: string | null = null;

  private searchDebounce?: ReturnType<typeof setTimeout>;

  private searchRequestId = 0;
  /** Long lists show their first rows until the reader asks for all. */
  @state() private expandedLists = new Set<'days'>();

  /**
   * Runtime sessions in the period, paged on the server by session (every
   * model row of a session stays on one page) with the total from the
   * server: there is no 250-row window any more. The table sorts and
   * searches the rows of the page it shows.
   */
  readonly sessionPages = new SessionPages(
    this,
    (sessionPage) =>
      getAccountGatewayUsageSummary({
        ...this.rangeParams(),
        includeBreakdown: true,
        breakdowns: ['sessions'],
        sessionPage,
      }),
    // Five sessions a page: each session is one row per model it used, so
    // ten sessions drew about 28 rows and made the page 9 viewports (#1585).
    API_USAGE_SESSION_PAGE
  );

  /** Flow rows, ten a page: the breakdown carries every flow of the period. */
  @state() private flowPage = 0;
  @state() private flowPageSize = API_USAGE_BREAKDOWN_PAGE;

  readonly sessionTable = new ListTable<GatewayUsageBySession>(this, {
    listId: 'api-usage-sessions',
    getRowId: (session) => this.sessionRowId(session),
    pageSize: 0,
    defaultSorting: [{ id: 'last_activity', desc: true }],
    columns: this.sessionColumns(),
  });

  /** Models in the period, most expensive first, paged at ten. */
  readonly modelTable = new ListTable<GatewayUsageByModel>(this, {
    listId: 'api-usage-models',
    getRowId: (model) =>
      `${model.provider_name ?? ''}/${model.model_alias ?? ''}`,
    pageSize: API_USAGE_BREAKDOWN_PAGE,
    pageSizes: [5, 10, 25, 50],
    defaultSorting: [{ id: 'cost', desc: true }],
    url: { prefix: 'models' },
    columns: this.modelColumns(),
  });

  static styles = [
    investigationStyles,
    tableScrollStyles,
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
        --page-top-gap: 0px;
        gap: var(--sl-spacing-medium);
      }

      .console-more > summary {
        cursor: pointer;
        color: var(--console-meta-color);
        font-size: var(--console-text-body);
        padding: var(--sl-spacing-small) 0;
      }

      .console-more[open] > summary {
        margin-bottom: var(--sl-spacing-medium);
      }

      .summary-card,
      .breakdown-card {
        overflow: hidden;
      }

      /* One range control, then what it resolved to, then the search that
         narrows the captured interactions. No Apply: the page answers as the
         controls change. */
      .toolbar {
        display: flex;
        gap: var(--sl-spacing-medium);
        align-items: center;
        flex-wrap: wrap;
      }

      .toolbar time-range-select {
        --time-range-select-width: 140px;
      }

      .csv-guide {
        flex-basis: 100%;
        font-size: var(--sl-font-size-small);
        overflow-wrap: anywhere;
      }

      .csv-guide p {
        max-width: var(--console-reading-width);
      }

      .csv-guide summary {
        cursor: pointer;
        color: var(--console-link-color);
      }

      /* The window the numbers cover, restated beside the control that chose
         it, because the sibling pages used to disagree about "30 days". */
      .range-window {
        overflow-wrap: anywhere;
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
        font-variant-numeric: tabular-nums;
      }

      .usage-search {
        flex: 1 1 260px;
        min-width: 220px;
        margin-left: auto;
      }

      /* Names the search field for assistive tech without a visible label. */
      .usage-search::part(form-control-label) {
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

      .results {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-large);
      }

      /* A range change never blanks answers the page already has: they stay
         readable at 60% until the new ones arrive. A search does the same to
         the one card it changes. */
      .results.is-updating,
      .breakdown-card.is-updating {
        opacity: 0.6;
        pointer-events: none;
      }

      .stats-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
        gap: var(--sl-spacing-medium);
      }

      .stat-card {
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-medium);
        background: var(--sl-color-neutral-0);
      }

      .stat-label {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
        margin-bottom: var(--sl-spacing-2x-small);
      }

      .stat-value {
        font-size: 1.6rem;
        font-weight: 700;
        color: var(--sl-color-neutral-900);
        line-height: 1.2;
      }

      .stat-detail {
        margin-top: var(--sl-spacing-2x-small);
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
      }

      .content-grid {
        display: grid;
        grid-template-columns: minmax(0, 1.5fr) minmax(320px, 1fr);
        gap: var(--sl-spacing-large);
      }

      .stack {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-large);
      }

      .section-header {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: var(--sl-spacing-small);
      }

      .section-title {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
      }

      .section-subtitle {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
      }

      .budget-summary {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-medium);
      }

      .budget-meta {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
        gap: var(--sl-spacing-small);
      }

      .budget-meta-item {
        padding: var(--sl-spacing-small);
        border-radius: var(--sl-border-radius-medium);
        background: var(--sl-color-neutral-50);
        border: 1px solid var(--sl-color-neutral-200);
      }

      .budget-meta-label {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-x-small);
        text-transform: uppercase;
        letter-spacing: 0.04em;
        margin-bottom: 0.2rem;
      }

      .budget-meta-value {
        font-weight: 600;
        color: var(--sl-color-neutral-900);
      }

      .daily-list,
      .breakdown-list {
        display: flex;
        flex-direction: column;
      }

      .daily-row,
      .breakdown-row,
      .breakdown-header {
        display: grid;
        gap: var(--sl-spacing-small);
        align-items: center;
      }

      .daily-row {
        grid-template-columns: minmax(90px, 120px) minmax(0, 1fr) 90px 90px;
        padding: var(--sl-spacing-small) 0;
        border-bottom: 1px solid var(--sl-color-neutral-200);
      }

      .daily-row:last-child,
      .breakdown-row:last-child {
        border-bottom: none;
      }

      .trend-bar {
        height: 10px;
        border-radius: 999px;
        background: var(--sl-color-neutral-100);
        overflow: hidden;
      }

      .trend-bar-fill {
        height: 100%;
        background: linear-gradient(
          90deg,
          var(--sl-color-primary-400),
          var(--sl-color-primary-600)
        );
        border-radius: 999px;
      }

      .breakdown-header,
      .breakdown-row {
        grid-template-columns: minmax(0, 2fr) 90px 100px 90px;
        padding: var(--sl-spacing-small) 0;
        border-bottom: 1px solid var(--sl-color-neutral-200);
      }

      .breakdown-header {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-x-small);
        text-transform: uppercase;
        letter-spacing: 0.04em;
        font-weight: 600;
      }

      .breakdown-primary {
        min-width: 0;
      }

      .breakdown-name {
        font-weight: 600;
        color: var(--sl-color-neutral-900);
        overflow-wrap: anywhere;
      }

      .breakdown-secondary {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
        margin-top: 0.15rem;
      }

      .session-list {
        display: flex;
        flex-direction: column;
      }

      .model-breakdown {
        container-type: inline-size;
      }

      .model-breakdown td.numeric {
        text-align: right;
        font-variant-numeric: tabular-nums;
      }

      .model-breakdown token-figures {
        width: fit-content;
        margin-inline-start: auto;
      }

      /* Keep the cost beside its model when the four columns no longer fit. */
      @container (max-width: 36rem) {
        .model-breakdown :is(table, thead, tbody) {
          display: block;
        }

        .model-breakdown thead tr {
          display: flex;
          justify-content: space-between;
        }

        .model-breakdown th {
          border: 0;
        }

        .model-breakdown .sort-button {
          padding-inline: var(--sl-spacing-2x-small);
          min-height: 44px;
        }

        .model-breakdown tr[data-row] {
          display: grid;
          grid-template-columns: repeat(2, minmax(0, 1fr));
          gap: var(--sl-spacing-2x-small);
          padding-block: var(--sl-spacing-small);
        }

        .model-breakdown td {
          padding: 0;
          border: 0;
          overflow-wrap: anywhere;
        }

        .model-breakdown .model-name {
          grid-row: 1 / 4;
        }

        .model-breakdown .model-cost {
          grid-area: 1 / 2;
        }

        .model-breakdown td[data-label]::before {
          content: attr(data-label) ' ';
          color: var(--sl-color-neutral-600);
          font-size: var(--sl-font-size-small);
        }

        .model-breakdown .model-name sl-button {
          --sl-input-height-small: 44px;
          margin-top: var(--sl-spacing-2x-small);
        }
      }

      /* The flow card sits in the narrow column: tokens get the room of a
         whole row under the name instead of a 100px track. */
      .flow-breakdown .breakdown-header,
      .flow-breakdown .breakdown-row {
        grid-template-columns: minmax(0, 1fr) 70px 80px;
      }

      .flow-breakdown .breakdown-header > :nth-child(3) {
        display: none;
      }

      .flow-breakdown .breakdown-row > :nth-child(3) {
        grid-column: 1 / -1;
        grid-row: 2;
        text-align: left;
      }

      .stat-detail token-figures,
      .model-breakdown token-figures,
      .session-list token-figures {
        display: block;
        white-space: normal;
      }

      /* One provider snapshot per row: name on the left, headroom on the
         right, each with room to wrap. Reusing the four-track breakdown grid
         squeezed the name to zero width in the narrow column, which drew
         provider names one letter per line. */
      .snapshot-row {
        display: flex;
        flex-wrap: wrap;
        justify-content: space-between;
        gap: var(--sl-spacing-2x-small) var(--sl-spacing-medium);
        padding: var(--sl-spacing-small) 0;
        border-bottom: 1px solid var(--sl-color-neutral-200);
      }

      .snapshot-row:last-child {
        border-bottom: none;
      }

      .snapshot-row > * {
        min-width: 10ch;
      }

      .list-more {
        display: flex;
        justify-content: center;
        padding-top: var(--sl-spacing-small);
      }

      .session-primary {
        min-width: 0;
      }

      .session-meta {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-x-small);
        margin-top: 0.2rem;
        overflow-wrap: anywhere;
      }

      .session-meta code {
        font-size: inherit;
      }

      .session-link {
        color: var(--sl-color-primary-700);
        text-decoration: none;
      }

      .session-link:hover {
        text-decoration: underline;
      }

      .search-list {
        max-height: min(60vh, 36rem);
        overflow: auto;
        display: flex;
        flex-direction: column;
      }

      .search-row {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-x-small);
        padding: var(--sl-spacing-medium) 0;
        border-bottom: 1px solid var(--sl-color-neutral-200);
      }

      .search-row:last-child {
        border-bottom: none;
      }

      .search-header {
        display: flex;
        gap: var(--sl-spacing-small);
        justify-content: space-between;
        align-items: flex-start;
      }

      .search-title {
        font-weight: 600;
        color: var(--sl-color-neutral-900);
        overflow-wrap: anywhere;
      }

      .search-meta,
      .search-excerpt {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
        overflow-wrap: anywhere;
      }

      .search-excerpt {
        color: var(--sl-color-neutral-800);
      }

      .cell-numeric {
        text-align: right;
        font-variant-numeric: tabular-nums;
      }

      .empty-state,
      .loading-state {
        text-align: center;
        padding: var(--sl-spacing-x-large);
        color: var(--sl-color-neutral-600);
      }

      .empty-state sl-icon,
      .loading-state sl-spinner {
        font-size: 2rem;
        margin-bottom: var(--sl-spacing-small);
      }

      @media (max-width: 1100px) {
        .content-grid {
          grid-template-columns: 1fr;
        }
      }

      @media (max-width: 720px) {
        .daily-row {
          grid-template-columns: 1fr;
        }

        .breakdown-header {
          display: none;
        }

        .breakdown-row {
          grid-template-columns: 1fr;
          gap: var(--sl-spacing-2x-small);
        }

        .cell-numeric {
          text-align: left;
        }
      }
    `,
  ];

  connectedCallback() {
    super.connectedCallback();

    this.readInvestigation();
    window.addEventListener('popstate', this.restoreRangeFromLocation);
    void this.loadHistoryWindow();
  }

  private clock = ceilToMinute();
  private readonly position = new InvestigationPosition(this);
  @state() private scope: RequestScope = {};
  @state() private period: DigestPeriod | null = null;
  @state() private verified = false;
  private agentPrincipal?: Promise<string>;

  private readInvestigation(chosen = false): void {
    this.position.restore();
    this.clock = investigationClock();
    this.scope = requestScope();
    this.agentPrincipal = undefined;
    this.period = parseDigestLink(location.search).period;
    this.applyRange(this.rangeFromLocation(), chosen);
  }

  private savePosition = (): void => {
    this.position.save(this.selectedRange, this.clock, this.period);
  };

  private investigate = (period: DigestPeriod): void => {
    this.savePosition();
    this.position.pushPeriod(period);
    this.readInvestigation(true);
  };

  private setScope(scope: RequestScope): void {
    this.savePosition();
    history.pushState(historyStateForNavigation('push'), '', location.href);
    replaceListFilters({
      agent: null,
      model: null,
      provider: null,
      flow: null,
      ...scope,
    });
    this.scope = requestScope();
    void this.loadSearchResults();
    this.renderRoot
      .querySelector('.usage-search')
      ?.scrollIntoView({ block: 'center' });
  }

  private rangeFromLocation(): TimeRangeKey {
    const range = normalizeTimeRangeKey(
      new URLSearchParams(window.location.search).get('range')
    );
    return (
      DATE_RANGE_OPTIONS.find((option) => option.value === range)?.value ??
      'last-30'
    );
  }

  private readonly restoreRangeFromLocation = () => {
    if (legacyConsolePath(window.location.pathname) !== '/console/cost/gateway')
      return;
    this.readInvestigation();
  };

  /**
   * How far back this plan shows analytics, so the day list can say where it
   * stops instead of simply stopping. No plugin, no window, no row.
   */
  private async loadHistoryWindow() {
    this.historyWindow = analyticsWindow(await getUsageNudges());
  }

  disconnectedCallback() {
    this.position.stop();
    window.removeEventListener('popstate', this.restoreRangeFromLocation);
    if (this.searchDebounce) {
      clearTimeout(this.searchDebounce);
      this.searchDebounce = undefined;
    }
    super.disconnectedCallback();
    ++this.summaryLoadGeneration;
    ++this.searchRequestId;
  }

  /** The selected window, in the shape the gateway endpoints take. */
  private rangeParams(): GatewayUsageSummaryParams {
    if (this.period) return { ...this.period };
    const range = resolveTimeRange(this.selectedRange, this.clock);
    const params: GatewayUsageSummaryParams = {};

    if (range.startDate) {
      params.startDate = range.startDate;
    }

    if (range.endDate) {
      params.endDate = range.endDate;
    }

    return params;
  }

  private async exportUsage(): Promise<void> {
    if (!this.verified) return;
    this.exportingUsage = true;
    try {
      const range = this.rangeParams();
      const query = new URLSearchParams();
      if (range.startDate) query.set('start_date', range.startDate);
      if (range.endDate) query.set('end_date', range.endDate);
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/account/gateway-usage/export?${query}`
      );
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        throw new Error(
          typeof body.detail === 'string'
            ? body.detail
            : 'Could not export gateway usage.'
        );
      }
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement('a');
      link.href = url;
      link.download = 'preloop-gateway-usage.csv';
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      this.error =
        error instanceof Error
          ? error.message
          : 'Could not export gateway usage.';
    } finally {
      this.exportingUsage = false;
    }
  }

  private summaryLoadGeneration = 0;

  private async loadSummary() {
    const generation = ++this.summaryLoadGeneration;
    this.loading = true;
    this.error = null;

    this.verified = false;
    this.summary = null;
    this.searchResults = null;
    this.searchError = null;
    this.previousSummary = null;
    this.rateLimitReport = null;
    const link = parseDigestLink(location.search);
    if (link.error) {
      this.error = 'Invalid account or date range. Choose a new period.';
      this.loading = false;
      return;
    }
    if (link.accountId) {
      const account = await getAccountDetails().catch(() => null);
      if (generation !== this.summaryLoadGeneration) return;
      if (account?.id?.toLowerCase() !== link.accountId) {
        this.error = 'Cannot verify this digest for the active account.';
        this.loading = false;
        return;
      }
    }
    this.verified = true;
    const previousRange = resolvePreviousTimeRange(
      this.selectedRange,
      this.clock
    );
    // The comparison needs totals only and can arrive after current usage.
    if (!this.period && previousRange.startDate) {
      void getAccountGatewayUsageSummary({
        startDate: previousRange.startDate,
        endDate: previousRange.endDate ?? undefined,
        includeBreakdown: false,
      })
        .catch(() => null)
        .then((summary) => {
          if (generation === this.summaryLoadGeneration)
            this.previousSummary = summary;
        });
    }

    try {
      const params = this.rangeParams();
      void this.loadSearchResults();
      void getAccountRateLimitReport(params)
        .then((report) => {
          if (generation === this.summaryLoadGeneration)
            this.rateLimitReport = report;
        })
        .catch((error: unknown) =>
          console.error('Failed to load rate limit report:', error)
        );
      this.flowPage = 0;
      // Sessions page on their own request, so a busy account's session
      // count never holds up the cards above them.
      void this.sessionPages.reset();
      const summary = await getAccountGatewayUsageSummary({
        ...params,
        includeBreakdown: true,
        breakdowns: ['models', 'flows', 'days'],
      });
      if (generation !== this.summaryLoadGeneration) return;
      this.summary = summary;
    } catch (error) {
      if (generation !== this.summaryLoadGeneration) return;
      console.error('Failed to load account gateway usage summary:', error);
      if (isHistoryUnavailable(error) && this.rangeChosenByUser) {
        // The person picked a window their plan does not show. That is a
        // user action, so it is the one case that may open the modal. The
        // first load of the page is not, however far back it reaches: it
        // says so in the row where the data stops and leaves it there.
        requestHistoryUpgrade();
      }
      this.error =
        error instanceof Error
          ? error.message
          : 'Failed to load gateway usage summary';
      this.summary = null;
      this.rateLimitReport = null;
      this.previousSummary = null;
    } finally {
      if (generation === this.summaryLoadGeneration) this.loading = false;
    }
  }

  private handleRangeChange(event: Event) {
    const value = (event as CustomEvent<{ value: string }>).detail?.value;
    const range = DATE_RANGE_OPTIONS.find(
      (option) => option.value === value
    )?.value;
    if (
      !range ||
      (range === this.selectedRange && !this.period && this.verified)
    )
      return;
    if (this.period) {
      this.savePosition();
      history.pushState(historyStateForNavigation('push'), '', location.href);
    }
    replaceListFilters({
      range,
      as_of: null,
      start_date: null,
      end_date: null,
      account_id: null,
    });
    this.period = null;
    this.clock = ceilToMinute();
    this.applyRange(range, true);
  }

  private applyRange(range: TimeRangeKey, chosenByUser: boolean) {
    this.selectedRange = range;
    this.rangeChosenByUser = chosenByUser;
    // An in-flight search still carries the old window. Bump so its answer
    // cannot overwrite the results this range is about to load.
    clearTimeout(this.searchDebounce);
    this.searchRequestId++;
    this.searchLoading = false;
    void this.loadSummary();
  }

  /**
   * Only the captured interactions depend on the query, so a pause in typing
   * is one request. Reloading the page would cost four (summary with
   * breakdowns, search, the rate-limit report and the comparison window) to
   * change one list.
   */
  private async loadSearchResults() {
    if (!this.verified) return;
    clearTimeout(this.searchDebounce);
    this.searchResults = null;
    this.searchError = null;
    // Two searches can be in flight at once, and the slower one must not
    // overwrite the newer answer.
    const request = ++this.searchRequestId;
    this.searchLoading = true;

    try {
      const { model, provider, agent, flow } = this.scope;
      let runtimePrincipalId: string | undefined;
      if (agent) {
        // Attribution also includes bound sessions. Search only accepts
        // an exact principal, and must never widen on a failed lookup.
        if (!/^[a-zA-Z0-9_-]+$/.test(agent))
          throw new Error('Invalid agent filter.');
        this.agentPrincipal ??= getAccountAgent(agent, {
          lightweight: true,
          include: [],
        }).then(({ agent: identity }) => {
          if (identity?.id !== agent)
            throw new Error('Agent identity unavailable.');
          return identity.session_source_id || identity.id;
        });
        runtimePrincipalId = await this.agentPrincipal;
        if (request !== this.searchRequestId) return;
        if (!runtimePrincipalId)
          throw new Error('No matching runtime principal.');
      }
      const results = await getAccountGatewayUsageSearch({
        modelAlias: model,
        providerName: provider,
        runtimePrincipalId,
        flowId: flow,
        ...this.rangeParams(),
        query: this.searchQuery.trim() || undefined,
        limit: 10,
      });
      if (request !== this.searchRequestId) {
        return;
      }
      this.searchResults = results;
      this.searchError = null;
    } catch (error) {
      console.error('Failed to search captured gateway interactions:', error);
      if (request !== this.searchRequestId) {
        return;
      }
      // A failed search says so where the results would be; the numbers above
      // it are still true and stay on screen.
      this.agentPrincipal = undefined;
      this.searchError =
        error instanceof Error
          ? error.message
          : 'Failed to search captured interactions';
      this.searchResults = null;
    } finally {
      if (request === this.searchRequestId) {
        this.searchLoading = false;
      }
    }
  }

  private handleSearchQueryChange(event: Event) {
    ++this.searchRequestId;
    this.searchLoading = true;
    this.searchResults = null;
    this.searchError = null;
    this.searchQuery = (
      event.target as HTMLInputElement & { value: string }
    ).value;
    // The search hits the server, so a keystroke is not a request: the page
    // waits for a pause in typing.
    if (this.searchDebounce) {
      clearTimeout(this.searchDebounce);
    }
    this.searchDebounce = setTimeout(() => {
      this.searchDebounce = undefined;
      void this.loadSearchResults();
    }, 300);
  }

  /** The short form of the selected range, for stat labels ("$ est. · 30d"). */
  private rangeChipLabel(): string {
    return this.period ? 'Custom' : timeRangeShortLabel(this.selectedRange);
  }

  /**
   * Which days the numbers cover, restated beside the control that chose
   * them. The server's own window wins over the client's preset: what the
   * page prints is what it was actually given.
   */
  private rangeWindowLabel(): string {
    if (this.period) {
      const visible = retainedWindow(
        this.period,
        this.summary ?? this.searchResults
      );
      return `${visible === this.period ? '' : 'Available history · '}${visible.startDate} to ${visible.endDate} (UTC, end exclusive)`;
    }
    const requested = this.rangeParams();
    return formatTimeRangeWindow({
      startDate: this.summary?.period_start ?? requested.startDate,
      endDate: this.summary?.period_end ?? requested.endDate,
    });
  }

  /**
   * A delta in the Overview's form: an arrow, a percentage, and the window it
   * is measured against. A dollar difference alone says nothing about whether
   * spend doubled or moved a percent.
   */
  private spendComparisonDetail(): string {
    if (this.period) return 'Gateway estimate for this interval';
    // "All time" has no window before it to compare against.
    if (this.selectedRange === 'all') {
      return 'All recorded gateway spend';
    }
    const previousLabel =
      this.selectedRange === 'last-month'
        ? 'month before'
        : timeRangeComparisonLabel(this.selectedRange);
    const current = this.summary?.estimated_cost ?? 0;
    const previous = this.previousSummary?.estimated_cost ?? 0;
    if (!previous || previous <= 0) {
      return `No comparison for ${previousLabel}`;
    }
    const change = ((current - previous) / previous) * 100;
    if (Math.abs(change) < 0.5) {
      return `No change vs ${previousLabel}`;
    }
    const arrow = change > 0 ? '\u25b2' : '\u25bc';
    return `${arrow} ${Math.abs(Math.round(change))}% vs ${previousLabel}`;
  }

  private formatNumber(value: number | null | undefined): string {
    return typeof value === 'number' ? value.toLocaleString() : '0';
  }

  /**
   * Counts big enough to lose their shape are compact, as on the Overview and
   * Cost ("821.3M"), with the exact figure kept in a title for anyone who
   * needs every digit.
   */
  private formatCompactNumber(value: number | null | undefined): string {
    const amount = Number(value || 0);
    if (amount < 1000) return String(Math.round(amount));
    return new Intl.NumberFormat(undefined, {
      notation: 'compact',
      maximumFractionDigits: 1,
    }).format(amount);
  }

  private formatPercent(value: number): string {
    return `${value.toFixed(1)}%`;
  }

  private formatDateLabel(value: string): string {
    return new Intl.DateTimeFormat(undefined, {
      month: 'short',
      day: 'numeric',
    }).format(parseUTCDate(value));
  }

  private formatDateTimeLabel(value: string): string {
    return new Intl.DateTimeFormat(undefined, {
      month: 'short',
      day: 'numeric',
      year: 'numeric',
      hour: 'numeric',
      minute: '2-digit',
    }).format(parseUTCDate(value));
  }

  private getSessionSourceType(session: GatewayUsageBySession): string | null {
    return (
      session.session_source_type ??
      (session.flow_execution_id ? 'flow_execution' : null)
    );
  }

  private getSessionSourceId(session: GatewayUsageBySession): string | null {
    return (
      session.session_source_id ??
      session.runtime_session_id ??
      session.flow_execution_id ??
      null
    );
  }

  private getSessionLastActivity(
    session: GatewayUsageBySession
  ): string | null {
    return session.last_activity_at ?? session.last_request_at ?? null;
  }

  private getSessionSourceLabel(sourceType: string | null): string {
    if (!sourceType) {
      return 'Runtime session';
    }

    if (sourceType === 'flow_execution') {
      return 'Flow execution';
    }

    return sourceType
      .split(/[_-]+/g)
      .filter(Boolean)
      .map((segment) => segment.charAt(0).toUpperCase() + segment.slice(1))
      .join(' ');
  }

  private getSessionDisplayName(session: GatewayUsageBySession): string {
    return (
      session.runtime_session_name ??
      session.runtime_principal_name ??
      session.flow_name ??
      session.session_reference ??
      (this.getSessionSourceId(session)
        ? `${this.getSessionSourceLabel(this.getSessionSourceType(session))} ${this.getSessionSourceId(session)}`
        : null) ??
      'Unnamed runtime session'
    );
  }

  private isFlowBackedSession(session: GatewayUsageBySession): boolean {
    return (
      this.getSessionSourceType(session) === 'flow_execution' &&
      Boolean(this.getSessionSourceId(session))
    );
  }

  /**
   * A run id is a link, not a paragraph: a uuid shows its first 8 characters
   * with the whole id in the title. An id that is already a short handle (a
   * codex run key) is left alone, because truncating it would lose meaning.
   */
  private shortSourceId(id: string): string {
    return /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(
      id
    )
      ? shortExecutionId(id)
      : id;
  }

  private getRuntimeSessionHref(session: GatewayUsageBySession): string | null {
    return session.runtime_session_id
      ? consoleHref(
          `/console/runtime-sessions?sessionId=${session.runtime_session_id}`
        )
      : null;
  }

  private getSuccessRate(summary: AccountGatewayUsageSummaryResponse): number {
    if (summary.total_requests === 0) {
      return 0;
    }

    return (summary.successful_requests / summary.total_requests) * 100;
  }

  private getBudgetLimit(budget: GatewayBudgetSummary): number | null {
    return budget.soft_limit_usd ?? budget.monthly_limit_usd;
  }

  private getBudgetProgress(budget: GatewayBudgetSummary): number {
    const limit = this.getBudgetLimit(budget);
    if (!limit || limit <= 0) {
      return 0;
    }

    return Math.min((budget.current_spend_usd / limit) * 100, 100);
  }

  private renderStatCard(
    label: string,
    value: string | ReturnType<typeof html>,
    detail: unknown,
    icon: string,
    exact?: string
  ) {
    return html`
      <div class="stat-card">
        <div class="stat-label">
          <sl-icon name=${icon}></sl-icon>
          <span>${label}</span>
        </div>
        <div class="stat-value" title=${exact ?? nothing}>${value}</div>
        <div class="stat-detail">${detail}</div>
      </div>
    `;
  }

  private renderBudgetCard(summary: AccountGatewayUsageSummaryResponse) {
    const budget = summary.budget;
    const limit = this.getBudgetLimit(budget);
    const progress = this.getBudgetProgress(budget);

    return html`
      <sl-card class="summary-card">
        <div slot="header" class="section-header">
          <div class="section-title">
            <sl-icon name="cash-stack"></sl-icon>
            <span>Budget snapshot</span>
          </div>
          ${
            budget.hard_limit_exceeded
              ? html`<sl-badge class="chip" pill variant="danger"
                  >Hard limit exceeded</sl-badge
                >`
              : budget.soft_limit_exceeded
                ? html`<sl-badge class="chip" pill variant="warning"
                    >Soft limit exceeded</sl-badge
                  >`
                : html`<sl-badge class="chip" pill variant="success"
                    >Within limits</sl-badge
                  >`
          }
        </div>

        <div class="budget-summary">
          <div class="budget-meta">
            <div class="budget-meta-item">
              <div class="budget-meta-label">Current Spend</div>
              <div class="budget-meta-value">
                ${html`<span title=${formatUsdExact(budget.current_spend_usd)}>${formatUsd(budget.current_spend_usd)}</span>`}
              </div>
            </div>
            <div class="budget-meta-item">
              <div class="budget-meta-label">Soft Limit</div>
              <div class="budget-meta-value">
                ${
                  budget.soft_limit_usd === null
                    ? 'Not set'
                    : html`<span title=${formatUsdExact(budget.soft_limit_usd)}
                        >${formatUsd(budget.soft_limit_usd)}</span
                      >`
                }
              </div>
            </div>
            <div class="budget-meta-item">
              <div class="budget-meta-label">Monthly Limit</div>
              <div class="budget-meta-value">
                ${
                  budget.monthly_limit_usd === null
                    ? 'Not set'
                    : html`<span
                        title=${formatUsdExact(budget.monthly_limit_usd)}
                        >${formatUsd(budget.monthly_limit_usd)}</span
                      >`
                }
              </div>
            </div>
          </div>

          ${
            limit
              ? html`
                  <div>
                    <div class="section-subtitle">
                      ${this.formatPercent(progress)} of
                      ${budget.soft_limit_usd !== null ? 'soft' : 'monthly'}
                      limit used
                    </div>
                    <sl-progress-bar
                      value=${progress}
                      style="margin-top: var(--sl-spacing-small);"
                    ></sl-progress-bar>
                  </div>
                `
              : html`
                  <div class="section-subtitle">
                    No account limit is configured yet, but gateway usage is
                    being tracked.
                  </div>
                `
          }
        </div>
      </sl-card>
    `;
  }

  private formatBlockedDuration(blockedMs: number): string {
    if (blockedMs <= 0) {
      return '0s';
    }
    const totalSeconds = Math.round(blockedMs / 1000);
    if (totalSeconds < 60) {
      return `${totalSeconds}s`;
    }
    const minutes = Math.floor(totalSeconds / 60);
    const seconds = totalSeconds % 60;
    return seconds > 0 ? `${minutes}m ${seconds}s` : `${minutes}m`;
  }

  private describeSnapshotHeadroom(snapshot: RateLimitSnapshotItem): string {
    const data = snapshot.rate_limit;
    const parts: string[] = [];
    if (typeof data.requests_remaining === 'number') {
      const limit =
        typeof data.requests_limit === 'number'
          ? ` / ${this.formatNumber(data.requests_limit)}`
          : '';
      parts.push(
        `${this.formatNumber(data.requests_remaining)}${limit} requests left`
      );
    }
    if (typeof data.tokens_remaining === 'number') {
      const limit =
        typeof data.tokens_limit === 'number'
          ? ` / ${this.formatNumber(data.tokens_limit)}`
          : '';
      parts.push(
        `${this.formatNumber(data.tokens_remaining)}${limit} tokens left`
      );
    }
    if (parts.length === 0) {
      const headerCount = Object.keys(data.headers ?? {}).length;
      parts.push(
        `${headerCount} rate-limit header${headerCount === 1 ? '' : 's'} captured`
      );
    }
    return parts.join(' · ');
  }

  private renderRateLimitCard(report: AccountRateLimitReportResponse) {
    const totals = report.totals;
    const snapshots = report.latest_snapshots;
    const hasHits = totals.rate_limited_requests > 0;

    return html`
      <sl-card class="breakdown-card">
        <div slot="header" class="section-header">
          <div class="section-title">
            <sl-icon name="speedometer2"></sl-icon>
            <span>Rate limits and headroom</span>
          </div>
          ${
            hasHits
              ? html`<sl-badge class="chip" pill variant="warning">
                  ${this.formatNumber(totals.rate_limited_requests)}
                  hit${totals.rate_limited_requests === 1 ? '' : 's'}
                </sl-badge>`
              : html`<sl-badge class="chip" pill variant="success"
                  >No 429s</sl-badge
                >`
          }
        </div>

        <div class="budget-summary">
          <div class="budget-meta">
            <div class="budget-meta-item">
              <div class="budget-meta-label">Rate-Limited Requests</div>
              <div class="budget-meta-value">
                ${this.formatNumber(totals.rate_limited_requests)}
              </div>
            </div>
            <div class="budget-meta-item">
              <div class="budget-meta-label">Time Blocked</div>
              <div class="budget-meta-value">
                ${this.formatBlockedDuration(totals.blocked_ms)}
              </div>
            </div>
            <div class="budget-meta-item">
              <div class="budget-meta-label">Last Hit</div>
              <div class="budget-meta-value">
                ${
                  totals.last_rate_limited_at
                    ? this.formatDateTimeLabel(totals.last_rate_limited_at)
                    : 'Never'
                }
              </div>
            </div>
          </div>

          ${
            hasHits
              ? html`
                  <div class="section-subtitle">
                    ${this.formatNumber(totals.quota_exhausted_count)} quota
                    exhausted · ${this.formatNumber(totals.transient_count)}
                    transient overload
                  </div>
                `
              : ''
          }
          ${
            snapshots.length > 0
              ? html`
                  <collapsible-section
                    heading="provider headroom snapshots"
                    storage-key="api-usage:snapshots"
                  >
                    <div class="breakdown-list">
                      ${snapshots.map(
                        (snapshot) => html`
                          <div class="snapshot-row">
                            <div class="breakdown-primary">
                              <div class="breakdown-name">
                                ${snapshot.model_alias || 'Unknown model'}
                              </div>
                              <div class="breakdown-secondary">
                                ${snapshot.provider_name || 'Unknown provider'}
                                ${
                                  snapshot.upstream_credential_type === 'oauth'
                                    ? html`· subscription`
                                    : ''
                                }
                              </div>
                            </div>
                            <div class="breakdown-secondary">
                              ${this.describeSnapshotHeadroom(snapshot)}
                              <br />
                              observed
                              ${this.formatDateTimeLabel(snapshot.observed_at)}
                            </div>
                          </div>
                        `
                      )}
                    </div>
                  </collapsible-section>
                `
              : html`
                  <div class="section-subtitle">
                    No rate-limit headers observed from providers yet.
                  </div>
                `
          }
          <div class="section-subtitle">
            All figures are read directly from provider response headers. Time
            blocked sums provider Retry-After hints on 429s.
          </div>
        </div>
      </sl-card>
    `;
  }

  /**
   * The first `limit` rows of a long list, plus a toggle to show the rest.
   * Only the daily bars use it now: they read as a chart, not a table.
   * Models and sessions are on the shared data table.
   */
  private windowed<T>(
    key: 'days',
    rows: T[],
    limit: number
  ): { visible: T[]; toggle: unknown } {
    if (rows.length <= limit) return { visible: rows, toggle: nothing };
    const expanded = this.expandedLists.has(key);
    const toggle = html`<div class="list-more">
      <sl-button
        size="small"
        variant="text"
        data-list-toggle=${key}
        @click=${() => {
          const next = new Set(this.expandedLists);
          if (expanded) next.delete(key);
          else next.add(key);
          this.expandedLists = next;
        }}
        >${expanded ? `Show top ${limit}` : `Show all ${rows.length}`}</sl-button
      >
    </div>`;
    return { visible: expanded ? rows : rows.slice(0, limit), toggle };
  }

  private renderDailyUsage(days: GatewayUsageByDay[]) {
    if (days.length === 0) {
      return html`
        <div class="empty-state">
          <sl-icon name="bar-chart"></sl-icon>
          <div>No gateway activity recorded for the selected period.</div>
        </div>
      `;
    }

    const maxRequests = Math.max(...days.map((day) => day.request_count), 1);
    // Days run oldest first; the collapsed list keeps the most recent ones.
    const expanded = this.expandedLists.has('days');
    const { toggle } = this.windowed('days', days, 14);
    const visible = expanded ? days : days.slice(-14);

    return html`
      <div class="daily-list">
        <!-- Days run oldest first, so the plan's cutoff belongs above the
             first row: that is where the missing history would have been. -->
        <history-cutoff-row
          .days=${this.historyWindow?.days ?? null}
          .unlocksAtPlanName=${this.historyWindow?.unlocks_at_plan_name ?? null}
          .unlocksAtPlan=${this.historyWindow?.unlocks_at_plan ?? null}
        ></history-cutoff-row>
        ${visible.map(
          (day) => html`
            <div class="daily-row">
              <div>${this.formatDateLabel(day.date)}</div>
              <div class="trend-bar">
                <div
                  class="trend-bar-fill"
                  style=${`width: ${(day.request_count / maxRequests) * 100}%`}
                ></div>
              </div>
              <div class="cell-numeric">
                ${this.formatNumber(day.request_count)} req
              </div>
              <div class="cell-numeric">
                ${html`<span title=${formatUsdExact(day.estimated_cost)}>${formatUsd(day.estimated_cost)}</span>`}
              </div>
            </div>
          `
        )}
      </div>
      ${toggle}
    `;
  }

  private renderModelBreakdown(models?: GatewayUsageByModel[]) {
    if (!models?.length) {
      return html`
        <div class="empty-state">
          <sl-icon name="cpu"></sl-icon>
          <div>No model-level usage is available for this period.</div>
        </div>
      `;
    }
    this.modelTable.data = models;
    return html`<data-table
      class="model-breakdown"
      .table=${this.modelTable}
      .rows=${this.modelTable.rows}
      .stickyHeader=${false}
      .columnPicker=${false}
      label="Usage by model"
      noun="models"
    ></data-table>`;
  }

  private renderModelCost(model: GatewayUsageByModel): TemplateResult | string {
    const amount = model.estimated_cost;
    const unpriced = model.unpriced_request_count ?? 0;
    if (model.request_count === 0) return 'No requests';

    // The summary also returns zero for an empty sum. Only the separate
    // zero count confirms a measured zero, even when some requests failed.
    const measuredZero = (model.zero_priced_request_count ?? 0) > 0;
    if (!Number.isFinite(amount) || (amount === 0 && !measuredZero)) {
      return unpriced > 0 ? 'Unpriced' : 'Unknown';
    }

    return html`<span title=${formatUsdExact(amount)}
        >${formatUsd(amount)}</span
      >
      ${
        unpriced > 0
          ? html`<div class="breakdown-secondary">
              Partial · ${this.formatNumber(unpriced)} unpriced
            </div>`
          : nothing
      }`;
  }

  private modelColumns(): Array<ListColumn<GatewayUsageByModel>> {
    return [
      {
        id: 'model',
        header: 'Model',
        cellClass: 'model-name',
        hideable: false,
        firstSort: 'asc',
        value: (model) => model.model_alias || '',
        searchText: (model) =>
          `${model.model_alias ?? ''} ${model.provider_name ?? ''}`,
        cell: (model) =>
          html`<div class="breakdown-primary">
            <div class="breakdown-name">
              ${model.model_alias || 'Unnamed model'}
            </div>
            <div class="breakdown-secondary">
              ${model.provider_name || 'Unknown provider'}
            </div>
            ${model.model_alias ? html`<sl-button size="small" @click=${() => this.setScope({ ...this.scope, model: model.model_alias!, provider: model.provider_name ?? undefined })}>Captured requests<sl-visually-hidden> for ${model.model_alias}${model.provider_name ? ' · ' + model.provider_name : ''}</sl-visually-hidden></sl-button>` : nothing}
          </div>`,
      },
      {
        id: 'requests',
        header: 'Requests',
        cellLabel: 'Requests',
        numeric: true,
        sort: 'number',
        value: (model) => model.request_count,
        cell: (model) => this.formatNumber(model.request_count),
      },
      {
        id: 'tokens',
        header: 'Tokens',
        numeric: true,
        sort: 'number',
        value: (model) => totalTokensOf(model.token_usage),
        cell: (model) =>
          html`<token-figures
            .usage=${model.token_usage}
            expanded
            wrap
          ></token-figures>`,
      },
      {
        id: 'cost',
        header: 'Cost',
        cellClass: 'model-cost',
        numeric: true,
        sort: 'number',
        value: (model) => model.estimated_cost,
        cell: (model) => this.renderModelCost(model),
      },
    ];
  }

  private renderFlowBreakdown(flows: GatewayUsageByFlow[]) {
    if (flows.length === 0) {
      return html`
        <div class="empty-state">
          <sl-icon name="diagram-3"></sl-icon>
          <div>No flow-level breakdown is available for this period.</div>
        </div>
      `;
    }

    const sortedFlows = [...flows].sort(
      (left, right) =>
        right.request_count - left.request_count ||
        right.estimated_cost - left.estimated_cost
    );

    const lastPage = Math.max(
      0,
      Math.ceil(sortedFlows.length / this.flowPageSize) - 1
    );
    const page = Math.min(this.flowPage, lastPage);
    const pageFlows = sortedFlows.slice(
      page * this.flowPageSize,
      (page + 1) * this.flowPageSize
    );

    return html`
      <div class="breakdown-list flow-breakdown">
        <div class="breakdown-header">
          <div>Flow</div>
          <div class="cell-numeric">Requests</div>
          <div class="cell-numeric">Tokens</div>
          <div class="cell-numeric">Cost</div>
        </div>
        ${pageFlows.map(
          (flow) => html`
            <div class="breakdown-row">
              <div class="breakdown-primary">
                <div class="breakdown-name">
                  ${flow.flow_name || 'Unnamed flow'}
                </div>
                <div class="breakdown-secondary">
                  ${flow.flow_id || 'No flow id'}
                </div>
              </div>
              <div class="cell-numeric">
                ${this.formatNumber(flow.request_count)}
              </div>
              <div class="cell-numeric">
                <token-figures
                  .usage=${flow.token_usage}
                  expanded
                ></token-figures>
              </div>
              <div class="cell-numeric">
                ${html`<span title=${formatUsdExact(flow.estimated_cost)}>${formatUsd(flow.estimated_cost)}</span>`}
              </div>
            </div>
          `
        )}
      </div>
      <table-pagination
        class="flow-pager"
        page-index=${page}
        page-size=${this.flowPageSize}
        .pageSizes=${[5, 10, 25, 50]}
        .total=${sortedFlows.length}
        page-rows=${pageFlows.length}
        noun="flows"
        @page-change=${(event: CustomEvent<{ pageIndex: number }>) =>
          (this.flowPage = event.detail.pageIndex)}
        @page-size-change=${(event: CustomEvent<{ pageSize: number }>) => {
          this.flowPageSize = event.detail.pageSize;
          this.flowPage = 0;
        }}
      ></table-pagination>
    `;
  }

  private renderSessionBreakdown() {
    const pages = this.sessionPages;
    if (pages.error) {
      return html`<table-state
        kind="error"
        heading="Could not load sessions"
        message=${pages.error}
      >
        <sl-button size="small" @click=${() => void pages.load()}>
          Try again
        </sl-button>
      </table-state>`;
    }
    const sessions = pages.rows;
    if (pages.loaded && sessions.length === 0 && pages.pageIndex === 0) {
      return html`
        <div class="empty-state">
          <sl-icon name="collection"></sl-icon>
          <div>No runtime session usage is available for this period.</div>
        </div>
      `;
    }
    this.sessionTable.data = sessions;
    return html`
      ${renderDataTableToolbar({
        table: this.sessionTable,
        searchPlaceholder: 'Search this page',
        searchLabel: 'Search the runtime sessions on this page',
        count: pages.countLabel || sessionCountLabel(this.sessionTable),
      })}
      <data-table
        class="session-list"
        .table=${this.sessionTable}
        .rows=${this.sessionTable.rows}
        .stickyHeader=${false}
        .loading=${pages.loading}
        label="Recent runtime sessions"
        noun="sessions"
      ></data-table>
      ${pages.renderPagination()}
    `;
  }

  /**
   * Stable across refreshes and unique per row. The summary returns one row
   * per (session, model, provider), so the model slice is part of the id.
   */
  private sessionRowId(session: GatewayUsageBySession): string {
    const record = session as unknown as Record<string, unknown>;
    const sessionId =
      record.runtime_session_id ??
      record.session_id ??
      `${this.getSessionSourceType(session)}:${this.getSessionSourceId(session)}`;
    return `${sessionId}:${session.model_alias ?? ''}:${session.provider_name ?? ''}`;
  }

  private renderSessionIdentity(session: GatewayUsageBySession) {
    const sourceType = this.getSessionSourceType(session);
    const sourceId = this.getSessionSourceId(session);
    const flowBacked = this.isFlowBackedSession(session);
    const sessionHref = this.getRuntimeSessionHref(session);
    return html`<div class="session-primary">
      <div class="breakdown-name">
        ${
          sessionHref
            ? html`<a class="session-link" href=${sessionHref}
                >${this.getSessionDisplayName(session)}</a
              >`
            : this.getSessionDisplayName(session)
        }
      </div>
      <div class="breakdown-secondary">
        ${session.model_alias || 'Unknown model'}
        ${session.provider_name ? `\u00b7 ${session.provider_name}` : ''}
      </div>
      ${
        session.claude_seat_email
          ? html`<div class="session-meta" data-funding="claude-seat">
              Claude subscription · ${session.claude_seat_email}
            </div>`
          : sourceId
            ? html`
                <div class="session-meta">
                  ${
                    flowBacked
                      ? html`Flow execution:
                          <a
                            class="session-link"
                            href=${consoleHref(`/console/flows/executions/${sourceId}`)}
                            title=${sourceId}
                            >${this.shortSourceId(sourceId)}</a
                          >`
                      : html`${this.getSessionSourceLabel(sourceType)}
                          <code title=${sourceId}
                            >${this.shortSourceId(sourceId)}</code
                          >`
                  }
                </div>
              `
            : ''
      }
    </div>`;
  }

  private sessionColumns(): Array<ListColumn<GatewayUsageBySession>> {
    const lastActivity = (session: GatewayUsageBySession) => {
      const value = this.getSessionLastActivity(session);
      return value ? parseUTCDate(value).getTime() : 0;
    };
    return [
      {
        id: 'session',
        header: 'Runtime session',
        hideable: false,
        width: 320,
        firstSort: 'asc',
        value: (session) => this.getSessionDisplayName(session),
        searchText: (session) =>
          [
            this.getSessionDisplayName(session),
            session.model_alias,
            session.provider_name,
            this.getSessionSourceId(session),
            this.getSessionSourceLabel(this.getSessionSourceType(session)),
            session.claude_seat_email,
          ]
            .filter(Boolean)
            .join(' '),
        cellClass: 'session-cell',
        cell: (session) => this.renderSessionIdentity(session),
      },
      {
        id: 'requests',
        header: 'Requests',
        numeric: true,
        sort: 'number',
        value: (session) => session.request_count,
        searchText: () => '',
        cellTitle: (session) => this.formatNumber(session.request_count),
        cell: (session) => this.formatCompactNumber(session.request_count),
      },
      {
        id: 'tokens',
        header: 'Tokens',
        numeric: true,
        sort: 'number',
        value: (session) => totalTokensOf(session.token_usage),
        searchText: () => '',
        cell: (session) =>
          html`<token-figures
            total-only
            .usage=${session.token_usage}
          ></token-figures>`,
      },
      {
        id: 'tokens_detail',
        header: 'Token breakdown',
        group: 'Tokens',
        visible: false,
        searchText: () => '',
        cell: (session) =>
          html`<token-figures
            .usage=${session.token_usage}
            expanded
          ></token-figures>`,
      },
      {
        id: 'cost',
        header: 'Cost',
        numeric: true,
        sort: 'number',
        value: (session) => session.estimated_cost,
        searchText: () => '',
        cell: (session) =>
          html`<span title=${formatUsdExact(session.estimated_cost)}
            >${formatUsd(session.estimated_cost)}</span
          >`,
      },
      {
        id: 'last_activity',
        header: 'Last activity',
        sort: 'number',
        value: lastActivity,
        searchText: () => '',
        cell: (session) => {
          const value = this.getSessionLastActivity(session);
          return value ? this.formatDateTimeLabel(value) : 'Unknown';
        },
      },
    ];
  }

  private renderSearchResults(
    results: AccountGatewayUsageSearchResponse | null
  ) {
    if (this.searchError) {
      return html`
        <div class="empty-state" role="alert">
          <sl-icon name="exclamation-triangle"></sl-icon>
          <div>${this.searchError}</div>
        </div>
      `;
    }

    if (this.searchLoading && !results) {
      return html`<div class="empty-state" role="status">
        <sl-spinner></sl-spinner>
        <div>Loading captured interactions…</div>
      </div>`;
    }

    if (!results || results.items.length === 0) {
      return html`
        <div class="empty-state">
          <sl-icon name="search"></sl-icon>
          <div>
            ${
              this.searchQuery.trim() || Object.keys(this.scope).length
                ? 'No captured gateway interactions matched this search.'
                : 'No captured gateway interactions are available yet.'
            }
          </div>
        </div>
      `;
    }

    return html`
      <div class="search-list">
        ${results.items.map((item) => this.renderSearchResult(item))}
      </div>
    `;
  }

  private renderSearchResult(item: GatewayUsageSearchResultItem) {
    const sourceLabel = this.getSessionSourceLabel(item.session_source_type);

    return html`
      <div class="search-row">
        <div class="search-header">
          <div>
            <div class="search-title">
              ${item.model_alias || 'Unknown model'}
              ${item.provider_name ? html`· ${item.provider_name}` : ''}
            </div>
            <div class="search-meta">
              ${item.method} ${item.endpoint} · ${sourceLabel}
              ${
                item.session_reference
                  ? html` · Session <code>${item.session_reference}</code>`
                  : ''
              }
            </div>
          </div>
          <sl-badge
            class="chip"
            pill
            variant=${item.outcome === 'error' ? 'danger' : 'success'}
          >
            ${
              item.error_class === 'upstream_policy_refusal'
                ? 'Provider policy refusal'
                : item.outcome
            }
          </sl-badge>
        </div>
        <div class="search-meta">${billingAttribution(item.meta_data)}</div>
        <div class="search-excerpt">${item.excerpt}</div>
        <div class="search-meta">
          ${this.formatDateTimeLabel(item.timestamp)} ·
          <token-figures .usage=${item.token_usage}></token-figures> ·
          ${html`<span title=${formatUsdExact(item.estimated_cost)}>${formatUsd(item.estimated_cost)}</span>`}
          est. ${item.flow_name ? html` · ${item.flow_name}` : ''}
          ${
            item.runtime_principal_name
              ? html` · Principal ${item.runtime_principal_name}`
              : ''
          }
        </div>
      </div>
    `;
  }

  private renderSummary(summary: AccountGatewayUsageSummaryResponse) {
    const successRate = this.getSuccessRate(summary);
    const tokenUsage: GatewayTokenUsage = summary.token_usage;
    const range = this.rangeChipLabel();

    return html`
      <div class="stats-grid" role="region" aria-label="Gateway usage totals">
        ${this.renderStatCard(
          `Requests \u00b7 ${range}`,
          this.formatCompactNumber(summary.total_requests),
          `${this.formatNumber(summary.successful_requests)} succeeded, ${this.formatNumber(summary.failed_requests)} failed`,
          'activity',
          this.formatNumber(summary.total_requests)
        )}
        ${this.renderStatCard(
          `$ est. \u00b7 ${range}`,
          html`<span title=${formatUsdExact(summary.estimated_cost)}
            >${formatUsd(summary.estimated_cost)}</span
          >`,
          this.spendComparisonDetail(),
          'cash'
        )}
        ${this.renderStatCard(
          `Tokens \u00b7 ${range}`,
          this.formatCompactNumber(tokenUsage.total_tokens),
          html`<token-figures
            .usage=${tokenUsage}
            expanded
            wrap
          ></token-figures>`,
          'cpu',
          this.formatNumber(tokenUsage.total_tokens)
        )}
        ${this.renderStatCard(
          `Success rate \u00b7 ${range}`,
          this.formatPercent(successRate),
          `${this.formatNumber(summary.failed_requests)} failed`,
          'check2-circle'
        )}
      </div>
    `;
  }

  private renderSpendLink() {
    if (!this.verified) return nothing;
    if (this.selectedRange === 'all' && !this.period)
      return html`<span class="investigation"
        >Choose a bounded period to open Spend.</span
      >`;
    const params = new URLSearchParams(location.search);
    const href = investigationHref(
      'spend',
      params.get('range') === 'custom' ? 'custom' : this.selectedRange,
      this.clock,
      this.period,
      this.scope,
      params.get('tab') || (this.scope.model ? 'models' : 'agents')
    );
    return html`<a
      class="investigation"
      @click=${this.savePosition}
      href=${href}
      >Attributed spend →</a
    >`;
  }

  render() {
    const body = html`
      <div class="toolbar">
        <time-range-select
          ariaLabel="Gateway usage range"
          .value=${this.period ? 'custom' : this.selectedRange}
          .options=${this.period ? [{ value: 'custom', label: 'Custom' }, ...DATE_RANGE_OPTIONS] : DATE_RANGE_OPTIONS}
          @range-change=${this.handleRangeChange}
        ></time-range-select>
        ${this.verified ? customDates(this.investigate) : nothing}
        <span class="range-window">${this.rangeWindowLabel()}</span>
        <sl-button
          ?disabled=${!this.verified}
          data-export-usage
          ?loading=${this.exportingUsage}
          @click=${this.exportUsage}
          title="Export account usage without message content"
          >Export usage</sl-button
        >
        ${this.renderSpendLink()}
        <sl-input
          ?disabled=${!this.verified}
          class="usage-search"
          label="Search captured interactions"
          placeholder="Search prompts, outputs, or metadata"
          clearable
          .value=${this.searchQuery}
          @sl-input=${this.handleSearchQueryChange}
          @sl-clear=${this.handleSearchQueryChange}
        >
          <sl-icon name="search" slot="prefix"></sl-icon>
        </sl-input>
        ${
          this.verified
            ? html`<details class="csv-guide">
                <summary>Find a refused request in the usage CSV</summary>
                <p>
                  Export up to 10,000 account requests within your available
                  history.
                  ${
                    this.selectedRange === 'all' && !this.period
                      ? 'All time defaults to the last 30 days for export.'
                      : 'The selected date range applies.'
                  }
                  Search and table filters do not apply. Message content and key
                  material are never included.
                </p>
                <p>Captured interaction search excludes private reviews.</p>
                ${usageCsvLookup} ${usageCsvColumns}
              </details>`
            : nothing
        }
      </div>

      ${
        this.error
          ? html`
              <sl-alert variant="danger" open>
                <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
                ${this.error}
              </sl-alert>
            `
          : ''
      }
      ${
        this.verified
          ? html`
              ${
                Object.keys(this.scope).length
                  ? html`<div class="investigation">
                      Requests only ·
                      ${Object.entries(this.scope)
                        .map(([key, value]) => key + ' ' + value)
                        .join(' · ')}
                      ${this.scope.agent ? ' · Exact runtime principal only. Session attribution may differ.' : ''}
                      <sl-button size="small" @click=${() => this.setScope({})}
                        >Clear filters</sl-button
                      >
                    </div>`
                  : nothing
              }
              <sl-card
                class="breakdown-card ${
                  this.searchLoading ? 'is-updating' : ''
                }"
                aria-busy=${this.searchLoading ? 'true' : 'false'}
              >
                <div slot="header" class="section-header">
                  <div class="section-title">
                    <sl-icon name="search"></sl-icon>
                    <span>Captured interactions</span>
                  </div>
                  <span class="section-subtitle">
                    ${
                      this.searchQuery.trim() || Object.keys(this.scope).length
                        ? 'Up to 10 indexed matches · estimates only'
                        : 'Up to 10 recent indexed requests'
                    }
                  </span>
                </div>
                ${
                  this.searchQuery.trim() || Object.keys(this.scope).length
                    ? this.renderSearchResults(this.searchResults)
                    : html`<collapsible-section
                        class="interactions-section"
                        heading="recent interactions"
                        storage-key="api-usage:interactions"
                        >${this.renderSearchResults(
                          this.searchResults
                        )}</collapsible-section
                      >`
                }
              </sl-card>
            `
          : nothing
      }
      ${
        this.loading && !this.summary
          ? html`
              <sl-card>
                <div
                  class="loading-state"
                  role="status"
                  aria-live="polite"
                  aria-busy="true"
                >
                  <sl-spinner></sl-spinner>
                  <div>Loading gateway usage summary…</div>
                </div>
              </sl-card>
            `
          : this.summary
            ? html`
                <div
                  class="results ${this.loading ? 'is-updating' : ''}"
                  aria-busy=${this.loading ? 'true' : 'false'}
                >
                  ${this.renderSummary(this.summary)}
                  <!-- The per-subaccount rollup sits below the KPIs so it
                         never pushes them down the page (#1696). -->
                  ${
                    !this.period
                      ? html`<capability-extension
                          name="usage-rollup"
                          .context=${{ range: this.selectedRange }}
                        ></capability-extension>`
                      : nothing
                  }

                  <sl-card class="breakdown-card">
                    <div slot="header" class="section-header">
                      <div class="section-title">
                        <sl-icon name="collection"></sl-icon>
                        <span>Recent runtime sessions</span>
                      </div>
                      <span class="section-subtitle">
                        Recent gateway activity grouped by runtime session
                      </span>
                    </div>
                    <collapsible-section
                      class="sessions-section"
                      heading="runtime session usage"
                      storage-key="api-usage:sessions"
                      >${this.renderSessionBreakdown()}</collapsible-section
                    >
                  </sl-card>

                  <sl-card class="breakdown-card">
                    <div slot="header" class="section-header">
                      <div class="section-title">
                        <sl-icon name="cpu"></sl-icon>
                        <span>Usage by model</span>
                      </div>
                      <span class="section-subtitle">
                        Top models by cost and volume
                      </span>
                    </div>
                    ${this.renderModelBreakdown(this.summary.usage_by_model)}
                  </sl-card>

                  <div class="content-grid">
                    <div class="stack">
                      <sl-card class="breakdown-card">
                        <div slot="header" class="section-header">
                          <div class="section-title">
                            <sl-icon name="bar-chart"></sl-icon>
                            <span>Daily activity</span>
                          </div>
                          <span class="section-subtitle">
                            Requests and spend over time
                          </span>
                        </div>
                        <collapsible-section
                          class="days-section"
                          heading="daily activity"
                          storage-key="api-usage:days"
                          >${this.renderDailyUsage(
                            this.summary.requests_by_day
                          )}</collapsible-section
                        >
                      </sl-card>
                    </div>

                    <div class="stack">
                      ${this.renderBudgetCard(this.summary)}
                      ${
                        this.rateLimitReport
                          ? this.renderRateLimitCard(this.rateLimitReport)
                          : ''
                      }

                      <sl-card class="breakdown-card">
                        <div slot="header" class="section-header">
                          <div class="section-title">
                            <sl-icon name="diagram-3"></sl-icon>
                            <span>Usage by flow</span>
                          </div>
                          <span class="section-subtitle">
                            Flow-level gateway consumption
                          </span>
                        </div>
                        <collapsible-section
                          class="flows-section"
                          heading="usage by flow"
                          storage-key="api-usage:flows"
                          >${this.renderFlowBreakdown(
                            this.summary.usage_by_flow
                          )}</collapsible-section
                        >
                      </sl-card>
                    </div>
                  </div>
                </div>
              `
            : html`
                <sl-card>
                  <div class="empty-state">
                    <sl-icon name="inbox"></sl-icon>
                    <div>No gateway usage summary is available yet.</div>
                  </div>
                </sl-card>
              `
      }
    `;
    if (isNewConsole())
      return html`<div class="page console-page-body">
        <view-header
          headerText="Gateway traffic"
          description=${this.trafficHeadline || 'Model requests, results and cost.'}
        >
          <sl-button
            slot="main-column"
            variant="primary"
            data-export-usage
            @click=${() =>
              this.renderRoot
                .querySelector<GatewayConsole>('gateway-console')
                ?.openExport()}
            >Export usage</sl-button
          >
        </view-header>
        <gateway-console
          @traffic-headline=${(event: CustomEvent<string>) =>
            (this.trafficHeadline = event.detail)}
        ></gateway-console>
        <details class="console-more">
          <summary>
            More: usage by model, sessions, daily activity, limits and flows
          </summary>
          ${body}
        </details>
      </div>`;
    return html`
      <div class="page">
        <view-header
          headerText="Gateway traffic"
          description="Gateway totals and CSV cover all requests in the period. Costs are estimates. Search filters only captured interactions."
        ></view-header>
        ${body}
      </div>
    `;
  }
}
