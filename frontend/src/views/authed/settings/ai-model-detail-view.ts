import { pageFrameStyles } from '../../../styles/page-frame';
import { disclose } from '../../../console-motion';
import { ActivityRefresh } from '../../../utils/activity-refresh';
import {
  SectionRefused,
  type ConsoleReadCache,
} from '../../../console-read-cache';
import {
  consoleSessionReady,
  consoleSessionResolving,
  currentConsoleSession,
} from '../../../console-session';
import { subscribeConsolePreferences } from '../../../utils/console-preferences';
import { hasPermission } from '../../../permissions';
import { keyed } from 'lit/directives/keyed.js';
import { modelStyles } from '../../../styles/model-console';
import { modelAccess } from '../../../components/model-access';
import { ceilToMinute, normalizeTimeRangeKey } from '../../../utils/time-range';
import { replaceListFilters } from '../../../utils/list-filter-url';
import { sessionTitle } from '../../../utils/session-title';
import { sessionHref, openSessionWindow } from '../../../utils/session-window';
import { formatCurrencyAmountExact } from '../../../utils/money';
import {
  failureMarker,
  invalidateModels,
  readFailureCounts,
  readModel,
  readPrice,
  priceQuery,
  returnToCase,
  sameModelId,
} from '../model-data';
import { reviewDefaultRemoval } from '../default-model';
import { ModelActivity } from '../model-activity';
import { ModelDetailSpend } from '../model-detail-spend';
import '../model-history';
import '../../../components/console-windowed-list';
import '@shoelace-style/shoelace/dist/components/divider/divider.js';
import { SessionCostAccess } from '../../../controllers/session-cost-access';
import { isNewConsole } from '../../../utils/console-preferences';
import { consoleHref, legacyConsolePath } from '../../../console-route-aliases';
import {
  modelFailureShareText,
  modelHealthLabel,
  modelHealthVariant,
} from '../../../utils/model-health';
import { formatCount, formatCountExact } from '../../../utils/count-format';
import { ConsoleStatus } from '../../../controllers/console-status';
import { parseUTCDate } from '../../../utils/date';
import { formatUsd, formatUsdExact } from '../../../utils/money';
import {
  canReadModelSpend,
  modelSpendRefused,
  renderModelSpend,
} from '../../../utils/model-spend';
import '@shoelace-style/shoelace/dist/components/tooltip/tooltip.js';
import { EditPermissions } from '../../../controllers/edit-permissions';
import { gatewayAliasForModel } from '../../../utils/model-allowlist';
import { LitElement, html, css, unsafeCSS, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { Router } from '../../../router';
import {
  consumersSentence,
  disabledSentence,
  enabledFlows,
  flowCountsLabel,
  refusalSentence,
} from '../../../utils/model-consumers';

import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import '../../../components/view-header.ts';
import { formatProviderLookupSummary } from '../../../components/reprice-job-status';
import '../../../components/time-range-select.ts';
import '../../../components/resource-actions.ts';
import '../../../components/budget-policy-editor.ts';
import '../../../components/preloop-session-observer.ts';
import '../../../components/add-ai-model-modal';
import {
  createModelPriceOverride,
  deleteAIModel,
  ModelInUseError,
  deleteModelPriceOverride,
  dismissAttentionItem,
  getAttentionDismissals,
  restoreAttentionItem,
  DISMISSALS_UNSUPPORTED,
  type AttentionDismissal,
  extractErrorMessage,
  fetchAIModelPricingFromProvider,
  fetchWithAuth,
  ApiError,
  onApiCachesInvalidated,
  getAIModel,
  getAIModelGatewayUsageSearch,
  getAIModelGatewayUsageSummary,
  getAIModelRuntimeSessions,
  getAIModelUsedBy,
  getAIModelOwnerFlowUse,
  setAIModelOwnerFlowUse,
  type AIModelOwnerFlowUse,
  getFeatures,
  repriceCost,
  updateAIModel,
  updateModelPriceOverride,
  type GatewayUsageSummaryParams,
} from '../../../api';
import type {
  AIModel,
  AIModelGatewayUsageSearchResponse,
  AIModelPriceQuote,
  AIModelPricingResponse,
  AIModelGatewayUsageSummaryResponse,
  GatewayUsageByDay,
  GatewayUsageSearchResultItem,
  AIModelRuntimeSessionListResponse,
  AIModelUsedByResponse,
  RuntimeSessionSummary,
} from '../../../types';
import { unifiedWebSocketManager } from '../../../services/unified-websocket-manager';
import consoleStyles from '../../../styles/console-styles.css?inline';
import {
  markerSinceLabel,
  withFailuresSinceMarker,
  modelAttentionState,
  unpricedAttentionState,
  type ModelAttentionState,
  type UnpricedAttentionState,
  type UnpricedDismissReason,
} from '../../../utils/model-attention';
import { UNPRICED_MODEL_FIX_HINT } from '../../../utils/attention';
import {
  formatTimeRangeWindow,
  resolveTimeRange,
  type TimeRangeKey,
} from '../../../utils/time-range';
import { consoleDialogStyles } from '../../../styles/console-dialog';
import '../../../components/capability-extension';

/** A realtime sign-in this soon after a load started repeats that load. */
const RECONNECT_RELOAD_GRACE_MS = 3000;

// The one range control, with the same vocabulary as the Overview, Cost and
// API usage, and the window resolved by the same shared math so "30d" means
// the same 30 days on all four pages.
const DATE_RANGE_OPTIONS: Array<{ value: TimeRangeKey; label: string }> = [
  { value: 'last-24h', label: '24h' },
  { value: 'last-7', label: '7d' },
  { value: 'last-30', label: '30d' },
  { value: 'last-365', label: '1y' },
  // The window with no bounds, kept from the Filters card this toolbar
  // replaced: the shared util resolves it to no start and no end.
  { value: 'all', label: 'All time' },
];

type PriceField =
  'input' | 'output' | 'cachedInput' | 'request' | 'effectiveFrom';

interface PriceTarget {
  cache?: ConsoleReadCache;
  id: string;
  alias: string;
  gatewayAlias: string;
  modelAlias?: string;
  owner?: string | null;
  identifier: string;
  provider: string | null;
  currency: string;
  overrideId: string | null;
}

/** How a price got its numbers, said in the words the console uses elsewhere. */
const PRICING_SOURCE_LABEL: Record<string, string> = {
  override: 'Account override',
  model_config: 'Set on this model',
  catalog: 'Provider catalog',
  none: 'No price',
};

/** Stored overrides are per 1,000 tokens; providers publish per 1,000,000. */
const PER_1K_TO_PER_1M = 1000;

/** Guide section on pinning an OpenRouter upstream for structured results. */
const STRUCTURED_RESULTS_DOCS_HREF =
  'https://docs.preloop.ai/guide/providers/openrouter/#structured-results-and-upstream-providers';

/** Whether a model's traffic terminates at OpenRouter. */
export function isOpenRouterRouted(model: {
  provider_name?: string | null;
  api_endpoint?: string | null;
}): boolean {
  if ((model.provider_name || '').toLowerCase() === 'openrouter') return true;
  try {
    const host = new URL(model.api_endpoint || '').hostname;
    return host === 'openrouter.ai' || host.endsWith('.openrouter.ai');
  } catch {
    return false;
  }
}

/**
 * Whether a saved OpenRouter provider preference selects the upstream:
 * `only`, or `order` with fallbacks off.
 */
export function pinsUpstreamProvider(routing: unknown): boolean {
  if (!routing || typeof routing !== 'object') return false;
  const value = routing as Record<string, unknown>;
  if (Array.isArray(value.only) && value.only.length > 0) return true;
  return (
    Array.isArray(value.order) &&
    value.order.length > 0 &&
    value.allow_fallbacks === false
  );
}

// The New cache keeps the counters, never a placeholder monetary value.
type UsageDay = Omit<GatewayUsageByDay, 'estimated_cost'> & {
  estimated_cost?: number | null;
};
type UsageSummary = Omit<
  AIModelGatewayUsageSummaryResponse,
  'estimated_cost' | 'requests_by_day'
> & {
  estimated_cost?: number | null;
  requests_by_day: UsageDay[];
};
type RecentRequest = Pick<
  GatewayUsageSearchResultItem,
  | 'flow_name'
  | 'endpoint'
  | 'outcome'
  | 'timestamp'
  | 'unpriced'
  | 'flow_execution_id'
  | 'runtime_session_id'
>;
type RecentSession = Pick<
  RuntimeSessionSummary,
  | 'id'
  | 'agent_id'
  | 'agent_name'
  | 'agent_href'
  | 'flow_id'
  | 'flow_name'
  | 'flow_href'
> & { name: string };

@customElement('ai-model-detail-view')
export class AIModelDetailView extends LitElement {
  private readonly sessionCosts = new SessionCostAccess(this);
  private readonly accessibilityStatus = new ConsoleStatus(this);
  private readonly editPermissions = new EditPermissions(this);
  @property({ type: String })
  modelId = '';

  @state()
  private model: AIModel | null = null;

  @state()
  private summary: UsageSummary | null = null;
  @state() private spendWithheld = true;
  private unsubscribeModelUsage?: () => void;

  private resetModelUsage(): void {
    ++this.loadGeneration;
    ++this.interactionsRequestId;
    this.spendWithheld = true;
    this.summary = null;
    this.interactions = null;
  }

  /**
   * Failures this account has acknowledged, read with the same call the
   * Overview and the inbox use so all three pages agree about which model is
   * still asking for a person.
   */
  @state()
  private dismissals: AttentionDismissal[] = [];

  /** False against a server without the endpoint: no controls, no errors. */
  @state()
  private dismissalsSupported = false;

  @state()
  private dismissBusy = false;

  @state()
  private dismissError: string | null = null;

  @state()
  private sessions: AIModelRuntimeSessionListResponse | null = null;
  @state() private sessionsLoading = false;
  /** Configured consumers; null while loading or after an error. */
  @state() private usedBy: AIModelUsedByResponse | null = null;
  @state() private usedByError: string | null = null;
  /** Owner opt-in for flows on a subscription model; null until loaded. */
  @state() private ownerFlowUse: AIModelOwnerFlowUse | null = null;
  @state() private ownerFlowUseSaving = false;
  @state() private ownerFlowUseError: string | null = null;
  @state() private sessionsError: string | null = null;
  @state() private summaryLoading = false;

  @state()
  private selectedSessionId: string | null = null;

  @state()
  private interactions: AIModelGatewayUsageSearchResponse | null = null;

  @state()
  private loading = true;

  /**
   * A reload the operator asked for (a new range, a new search) dims the
   * answers it is about to replace instead of blanking the page; the 250 ms
   * realtime refresh does neither, because a page that dims itself twice a
   * second is unreadable.
   */
  @state()
  private updating = false;

  @state()
  private error: string | null = null;

  @state()
  private selectedRange: TimeRangeKey = 'last-7';

  @state()
  private interactionQuery = '';

  // The interaction search is one request against one card, so it carries its
  // own busy flag and its own error instead of reloading the page.
  @state()
  private interactionsLoading = false;

  @state()
  private interactionsError: string | null = null;

  @state()
  private validationPrompt =
    'Welcome to Preloop. Reply with a short acknowledgement.';

  @state()
  private validationResponse = '';

  @state()
  private validationError: string | null = null;

  @state()
  private validationInFlight = false;

  @state()
  private gatewayEnableInFlight = false;

  @state()
  private pricing: AIModelPricingResponse | null = null;

  @state()
  private pricingEditOpen = false;

  @state()
  private pricingSaving = false;

  @state()
  private pricingFetching = false;

  @state()
  private pricingError: string | null = null;

  @state()
  private pricingNotice: string | null = null;

  /** True while the confirm dialog for dropping the override is open. */
  @state()
  private overrideRemoveOpen = false;

  @state()
  private overrideRemoving = false;

  /**
   * The effective date of the price just saved, or null when nothing was
   * saved this visit. A new price only costs new requests, so the card
   * offers to recost what is already recorded rather than doing it quietly.
   */
  @state()
  private repriceSince: string | null = null;

  @state()
  private repricing = false;

  @state()
  private repriceJobId: string | null = null;

  @state()
  private repricePending = false;

  @state()
  private repriceNotice: string | null = null;

  @state()
  private repriceError: string | null = null;

  /** The form's own values, in USD per million tokens, as typed. */
  @state()
  private priceDraft: Record<PriceField, string> = {
    input: '',
    output: '',
    cachedInput: '',
    request: '',
    effectiveFrom: '',
  };

  @state()
  private priceOverridesEnabled = false;

  @state()
  private isEditModalOpen = false;

  @state()
  private isDeleteConfirmOpen = false;
  /** The server's refusal of the delete; confirming again forces. */
  private deleteRefusal: ModelInUseError | null = null;

  /** Set when the URL asked for the price editor before the price arrived. */
  private pendingPricingEdit = false;

  private initialized = false;
  private unsubscribeRealtime?: () => void;
  private readonly liveReads = new ActivityRefresh(
    () => void this.loadData({ preserveLoadingState: true })
  );
  /** When the last load started, for the realtime sign-in check. */
  private lastLoadStartedAt = 0;
  private refreshInFlight = false;
  private loadGeneration = 0;
  /**
   * A reload asked for while another is in flight is not dropped: the latest
   * one is queued and runs when the in-flight call settles. Otherwise the
   * range control could name a window whose data was never fetched, which the
   * 250 ms realtime refresh made easy to hit.
   */
  private pendingReload: {
    preserveLoadingState?: boolean;
    markUpdating?: boolean;
  } | null = null;
  private interactionSearchDebounce?: ReturnType<typeof setTimeout>;
  private interactionsRequestId = 0;

  static styles = [
    consoleDialogStyles,
    unsafeCSS(consoleStyles),
    css`
      .used-by-list {
        list-style: none;
        margin: 0;
        padding: 0;
      }
      .used-by-list li {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 8px;
        padding: 8px 0;
        border-bottom: 1px solid var(--console-hairline);
      }
      .used-by-list li:last-child {
        border-bottom: 0;
      }
      .used-by-list a {
        color: var(--console-link-color);
      }
      .used-by-empty {
        margin: 0;
      }
      .observed {
        margin-top: var(--sl-spacing-large);
      }
      .observed-title {
        font-size: var(--console-text-body);
        font-weight: 600;
      }
      :host {
        display: block;
      }

      .page,
      .stack,
      .results,
      .daily-list,
      .session-list,
      .interaction-list {
        display: flex;
        flex-direction: column;
      }

      .model-settings {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-large);
      }

      .model-settings .section-title {
        margin: 0;
      }

      .page,
      .stack,
      .results {
        gap: var(--sl-spacing-large);
      }

      /* A range change never blanks answers the page already has: they stay
         readable at 60% until the new ones arrive, the way API usage and Cost
         behave. Only the very first load shows a spinner, and a search dims
         only the card it changes. */
      .results.is-updating,
      sl-card.is-updating {
        opacity: 0.6;
        pointer-events: none;
      }

      .price-grid {
        display: grid;
        gap: var(--sl-spacing-medium);
        grid-template-columns: repeat(4, minmax(0, 1fr));
      }

      .price-cell-label {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
      }

      .price-cell-value {
        font-size: var(--sl-font-size-large);
        font-variant-numeric: tabular-nums;
        font-weight: 600;
      }

      .price-cell-value.unknown {
        color: var(--console-meta-color);
        font-weight: 400;
      }

      .price-cell-unit {
        color: var(--console-meta-color);
        font-size: var(--sl-font-size-x-small);
      }

      .price-actions {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        margin-top: var(--sl-spacing-medium);
      }

      .price-form {
        border-top: 1px solid var(--sl-color-neutral-200);
        margin-top: var(--sl-spacing-medium);
        padding-top: var(--sl-spacing-medium);
      }

      .price-form-grid {
        display: grid;
        gap: var(--sl-spacing-small);
        grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
        margin-bottom: var(--sl-spacing-small);
      }

      .price-notice,
      .price-error {
        font-size: var(--sl-font-size-small);
        margin-top: var(--sl-spacing-small);
      }

      .price-notice {
        color: var(--sl-color-neutral-700);
      }

      .price-error {
        color: var(--sl-color-danger-700);
      }

      .reprice-offer {
        border-top: 1px solid
          var(--console-hairline, var(--sl-color-neutral-200));
        margin-top: var(--sl-spacing-medium);
        padding-top: var(--sl-spacing-medium);
      }

      .reprice-offer sl-button {
        margin-top: var(--sl-spacing-small);
      }

      .interaction-toolbar {
        display: flex;
        gap: var(--sl-spacing-medium);
        flex-wrap: wrap;
        align-items: end;
      }

      .interaction-toolbar sl-input {
        min-width: 280px;
      }

      /* One range control, the window it resolved to, and the search that
         narrows the captured interactions. No Apply: the page answers as the
         controls change. */
      .toolbar {
        display: flex;
        gap: var(--sl-spacing-medium);
        align-items: center;
        flex-wrap: wrap;
      }

      .toolbar time-range-select {
        --time-range-select-width: 110px;
      }

      /* The window the numbers cover, restated beside the control that chose
         it, because the sibling usage pages used to disagree about "30 days". */
      .range-window {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
        font-variant-numeric: tabular-nums;
      }

      .interaction-search {
        flex: 1 1 260px;
        min-width: 220px;
        margin-left: auto;
      }

      /* Names the search field for assistive tech without a visible label. */
      .interaction-search::part(form-control-label) {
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

      .meta-line,
      .session-meta,
      .interaction-meta,
      .interaction-excerpt,
      .stat-detail {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
        overflow-wrap: anywhere;
      }

      .model-heading {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: var(--sl-spacing-medium);
        flex-wrap: wrap;
      }

      .model-title {
        font-size: 1.2rem;
        font-weight: 700;
        color: var(--sl-color-neutral-900);
      }

      .badge-row,
      .model-metadata {
        display: flex;
        gap: var(--sl-spacing-small);
        flex-wrap: wrap;
      }

      .metadata-stack,
      .validation-stack {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-small);
      }

      [data-model-route] {
        overflow-wrap: anywhere;
      }

      .validation-toolbar {
        display: flex;
        gap: var(--sl-spacing-small);
        align-items: center;
        flex-wrap: wrap;
      }

      .validation-output {
        white-space: pre-wrap;
        font-family: var(--sl-font-mono);
        font-size: var(--sl-font-size-small);
        background: var(--sl-color-neutral-50);
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-medium);
      }

      /* One hairline row of facts on the card surface. Nothing inside a card
         gets a filled box of its own (DESIGN.md "Depth limit: two"); what
         separates the facts is a hairline. */
      .summary-strip {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
        gap: var(--sl-spacing-medium);
        border-bottom: 1px solid var(--console-hairline);
        padding-bottom: var(--sl-spacing-medium);
        /* Clips the rule of whichever stat starts a row: see below. */
        overflow: hidden;
      }

      /* The separator lives in the gap to the stat's left, not on its border:
         a border follows DOM order, and once this grid wraps the first stat of
         the second row would keep a rule with nothing beside it. A rule in the
         gap falls outside the grid's box for a row's first stat and is
         clipped. */
      .stat-item {
        position: relative;
      }

      .stat-item::before {
        content: '';
        position: absolute;
        top: 0;
        bottom: 0;
        left: calc(-1 * var(--sl-spacing-medium) / 2);
        border-left: 1px solid var(--console-hairline);
      }

      .stat-label {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
        margin-bottom: var(--sl-spacing-2x-small);
      }

      .stat-value {
        font-size: 1.5rem;
        line-height: 1.2;
        font-weight: 700;
        color: var(--sl-color-neutral-900);
      }

      .daily-row,
      .session-row {
        display: grid;
        gap: var(--sl-spacing-small);
        align-items: center;
        padding: var(--sl-spacing-small) 0;
        border-bottom: 1px solid var(--sl-color-neutral-200);
      }

      .daily-row {
        grid-template-columns: minmax(110px, 140px) minmax(0, 1fr) 90px 120px;
      }

      .session-row {
        grid-template-columns: minmax(0, 2fr) 90px 120px 100px 170px;
      }

      .daily-row:last-child,
      .session-row:last-child,
      .interaction-row:last-child {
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

      .session-primary {
        min-width: 0;
      }

      .session-title,
      .interaction-title {
        font-weight: 600;
        color: var(--sl-color-neutral-900);
        overflow-wrap: anywhere;
      }

      .session-link {
        color: var(--sl-color-primary-700);
        text-decoration: none;
      }

      .session-link:hover {
        text-decoration: underline;
      }

      .interaction-row {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-x-small);
        padding: var(--sl-spacing-medium) 0;
        border-bottom: 1px solid var(--sl-color-neutral-200);
      }

      .interaction-header {
        display: flex;
        align-items: flex-start;
        justify-content: space-between;
        gap: var(--sl-spacing-small);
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

      @media (max-width: 720px) {
        .interaction-search {
          margin-left: 0;
          width: 100%;
        }

        .daily-row,
        .session-row {
          grid-template-columns: 1fr;
        }

        .price-grid {
          grid-template-columns: repeat(2, minmax(0, 1fr));
        }

        .cell-numeric {
          text-align: left;
        }
      }
    `,
    modelStyles,
    css`
      .new-model .panel {
        padding: var(--sl-spacing-medium) var(--sl-spacing-large);
      }
      .new-model a {
        color: var(--console-link-color);
      }
      .new-model .model-tabs a {
        color: var(--console-meta-color);
      }
      .new-model .model-tabs a[aria-current] {
        color: inherit;
      }
      .new-model .line a {
        display: inline-flex;
        align-items: center;
        min-height: var(--target);
        flex-shrink: 0;
        max-width: 60%;
      }
      .new-model console-windowed-list {
        --console-list-height: 26rem;
      }
      .new-model .price-form-grid {
        grid-template-columns: repeat(auto-fit, minmax(min(13rem, 100%), 1fr));
      }
      .new-model sl-input {
        min-width: 0;
      }
      .new-model sl-card {
        width: 100%;
      }
    `,
    pageFrameStyles,
  ];
  private renderModelDialogs() {
    return html`
      <add-ai-model-modal
        ?model-only=${this.redesigned}
        ?open=${this.isEditModalOpen}
        .model=${this.model}
        @model-updated=${this.handleModelUpdated}
        @close-modal=${this.closeEditModal}
      ></add-ai-model-modal>
      <sl-dialog
        label="Delete model"
        .open=${this.isDeleteConfirmOpen}
        @sl-hide=${() => (this.isDeleteConfirmOpen = false)}
      >
        Are you sure you want to delete the model "${this.model?.name}"?
        ${this.renderDeleteConsumers()}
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
            @click=${this.confirmDelete}
            >${this.deleteRefusal ? 'Delete anyway' : 'Delete'}</sl-button
          ></sl-tooltip
        >
      </sl-dialog>
    `;
  }
  private renderMetadata() {
    return this.model
      ? html`<div class="metadata-stack">
          <div class="model-metadata">
            <span><strong>Name:</strong> ${this.model.name}</span>
            <span>
              <strong>Identifier:</strong>
              <code>${this.model.model_identifier}</code>
            </span>
            <span>
              <strong>Updated:</strong>
              ${
                // "Unknown" on a model that was never edited
                // reads as a lookup that failed.
                this.model.updated_at
                  ? this.formatDateTime(this.model.updated_at)
                  : 'Never'
              }
            </span>
          </div>
          <div class="model-metadata">
            <span>
              <strong>Gateway:</strong>
              ${
                this.model.model_kind === 'llm'
                  ? this.gatewayEnabled
                    ? 'Enabled'
                    : 'Disabled'
                  : 'Not used for audio fallback'
              }
            </span>
            ${
              this.gatewayModelAlias
                ? html`
                    <span>
                      <strong>Gateway alias:</strong>
                      <code>${this.gatewayModelAlias}</code>
                    </span>
                  `
                : ''
            }
            <span>
              <strong>Upstream credentials:</strong>
              ${this.model.has_api_key ? 'Configured' : 'Missing'}
            </span>
            ${this.renderCredentialLifetime()}
            ${
              this.managedAgentDisplayName
                ? html`
                    <span>
                      <strong>Managed agent:</strong>
                      ${
                        this.managedAgentId
                          ? html`
                              <a
                                class="session-link"
                                href=${`/console/agents/${encodeURIComponent(this.managedAgentId)}`}
                              >
                                ${this.managedAgentDisplayName}
                              </a>
                            `
                          : this.managedAgentDisplayName
                      }
                    </span>
                  `
                : ''
            }
            ${
              this.managedAgentRuntimePrincipalId
                ? html`
                    <span>
                      <strong>Runtime principal:</strong>
                      <code>${this.managedAgentRuntimePrincipalId}</code>
                    </span>
                  `
                : ''
            }
          </div>
          ${this.renderModelRoute()}
        </div> `
      : nothing;
  }

  protected willUpdate(): void {
    this.toggleAttribute('data-model-console', this.redesigned);
    if (this.priceTarget) this.activePriceTarget(this.priceTarget);
    // In Classic the profile can resolve after the independent price read.
    if (!this.redesigned && this.pendingPricingEdit && this.canEditPrice) {
      this.pendingPricingEdit = false;
      this.openPriceEditor();
    }
  }

  private get redesigned(): boolean {
    return !!currentConsoleSession()?.enabled && isNewConsole();
  }
  private allowed(permission: string): boolean {
    const session = currentConsoleSession();
    return !!session && hasPermission(session.permissions, permission);
  }
  @state() private tab = 'pricing';
  @state() private priceIssue = '';
  @state() private ownerReview?: boolean;
  @state() private cachedTitle = '';
  @state() private denied = false;
  private activity?: ModelActivity;
  private requests?: ModelActivity;
  private detailSpend?: ModelDetailSpend;
  @state() private usageMarker?: { key: string; count: number };
  @state() private recentRequests: RecentRequest[] = [];
  @state() private recentSessions: RecentSession[] = [];
  private controller?: AbortController;
  private release?: () => void;
  private unsubscribePreferences?: () => void;
  private historyVersion = 0;
  private defaultReview?: AbortController;
  private openDefaultRemoval = (): void => {
    const model = this.model;
    if (!model) return;
    this.defaultReview?.abort();
    this.defaultReview = new AbortController();
    void reviewDefaultRemoval(
      { id: model.id, name: model.name, kind: model.model_kind || 'llm' },
      this.defaultReview.signal,
      () => {
        this.invalidate();
        if (this.isConnected && sameModelId(this.modelId, model.id))
          void this.loadData();
      }
    );
  };
  private resetDetail(): void {
    this.defaultReview?.abort();
    this.discardPriceEditor();
    this.priceRead?.abort();
    this.refreshInFlight = false;
    this.pendingReload = null;
    this.updating = false;
    ++this.loadGeneration;
    this.controller?.abort();
    this.controller = undefined;
    this.release?.();
    this.activity?.disconnect();
    // The next model does not wait out the rest of this one's slow read.
    this.liveReads.reset();
    this.requests?.disconnect();
    this.activity = this.requests = undefined;
    this.detailSpend = undefined;
    this.usageMarker = undefined;
    this.recentRequests = [];
    this.recentSessions = [];
    clearTimeout(this.interactionSearchDebounce);
    this.interactionSearchDebounce = undefined;
    this.model =
      this.summary =
      this.pricing =
      this.interactions =
      this.sessions =
        null;
    this.ownerFlowUse = this.usedBy = null;
    this.cachedTitle =
      this.priceIssue =
      this.interactionQuery =
      this.validationResponse =
        '';
    this.repriceSince = this.validationError = null;
    this.priceOverridesEnabled = false;
    this.deleteRefusal = null;
    this.ownerReview = undefined;
    this.isDeleteConfirmOpen =
      this.isEditModalOpen =
      this.overrideRemoveOpen =
        false;
    this.dismissals = [];
  }
  private readRoute(search: string): void {
    const params = new URLSearchParams(search);
    const tab = params.get('tab');
    this.tab =
      !params.has('pricing') && (tab === 'activity' || tab === 'usage')
        ? tab
        : 'pricing';
    this.selectedRange =
      normalizeTimeRangeKey(params.get('range')) || 'last-30';
    this.pendingPricingEdit = params.get('pricing') === 'edit';
  }
  private showActivity(): void {
    this.requests?.disconnect();
    this.activity?.disconnect();
    this.activity = this.requests = undefined;
    const cache = currentConsoleSession()?.cache;
    if (!cache || this.tab !== 'activity') return;
    const { startDate, endDate } = resolveTimeRange(
      this.selectedRange,
      ceilToMinute()
    );
    const dates = {
      startDate: startDate ?? undefined,
      endDate: endDate ?? undefined,
    };
    const list = (sessions: boolean) =>
      new ModelActivity(
        cache,
        this.modelId,
        sessions,
        this.selectedRange,
        dates,
        sessions ? '' : this.interactionQuery.trim(),
        () => this.requestUpdate(),
        this.detailSpend
      );
    if (this.allowed('view_runtime_sessions')) this.activity = list(true);
    if (this.allowed('view_others_work')) this.requests = list(false);
  }

  private invalidate(): void {
    const session = currentConsoleSession();
    if (session?.enabled) invalidateModels(session.cache);
  }

  private async readDetailModel(
    id: string,
    signal: AbortSignal
  ): Promise<AIModel> {
    const model = await readModel<AIModel>(
      '/' + encodeURIComponent(id),
      signal
    );
    if (!sameModelId(model?.id, id))
      throw new SectionRefused('Could not load this model.');
    return model;
  }

  /** Cache only the title, tariffs and counters. No spend or captured text. */
  private async loadDetail(): Promise<void> {
    const cache = currentConsoleSession()?.cache;
    if (!cache || !this.allowed('view_ai_models')) {
      this.usageMarker = undefined;
      this.denied = true;
      return;
    }
    const id = this.modelId;
    const generation = ++this.loadGeneration;
    const current = () => generation === this.loadGeneration && !cache.disposed;
    this.controller?.abort();
    const spend = new ModelDetailSpend(cache, () => this.requestUpdate());
    this.detailSpend = spend;
    this.showActivity();
    this.controller = new AbortController();
    const signal = this.controller.signal;
    this.lastLoadStartedAt = Date.now();
    this.denied = false;
    this.error = null;
    this.sessionsError = this.interactionsError = null;
    this.summaryLoading = this.loading = true;
    const path = '/' + encodeURIComponent(id);
    const { startDate, endDate } = resolveTimeRange(
      this.selectedRange,
      ceilToMinute()
    );
    const dates = {
      startDate: startDate ?? undefined,
      endDate: endDate ?? undefined,
    };
    const params = new URLSearchParams({ include_reviews: 'true' });
    if (dates.startDate) params.set('start_date', dates.startDate);
    if (dates.endDate) params.set('end_date', dates.endDate);
    const title = cache.read(
      { resource: 'model.title', filters: { id } },
      async (s) => {
        const model = await this.readDetailModel(id, s);
        if (current()) this.model = model;
        return model.name;
      },
      signal
    );
    this.cachedTitle = title.hit?.value || '';
    const priceSignal = this.startPriceRead();
    const price = cache.read(
      priceQuery(id),
      (s) => readPrice(id, s),
      priceSignal
    );
    if (price.hit && sameModelId(price.hit.value.ai_model_id, id))
      this.pricing = price.hit.value;
    const summary = cache.read(
      {
        resource: 'model.usage',
        filters: { id, projection: 2 },
        range: this.selectedRange,
      },
      async (s) => {
        const value = await readModel<AIModelGatewayUsageSummaryResponse>(
          path + '/summary?' + params,
          s
        );
        s.throwIfAborted();
        if (!sameModelId(value.ai_model_id, id))
          throw new SectionRefused('Unexpected model usage.');
        spend.observe(value, [
          ...value.requests_by_day,
          ...(value.usage_by_session ?? []),
        ]);
        const snapshot: UsageSummary = {
          ai_model_id: value.ai_model_id,
          model_name: value.model_name,
          provider_name: value.provider_name,
          model_identifier: value.model_identifier,
          period_start: value.period_start,
          period_end: value.period_end,
          total_requests: value.total_requests,
          successful_requests: value.successful_requests,
          failed_requests: value.failed_requests,
          failed_requests_since: value.failed_requests_since,
          last_failure_at: value.last_failure_at,
          last_failure_alias: value.last_failure_alias,
          alias_failures: value.alias_failures,
          token_usage: value.token_usage,
          unpriced_requests: value.unpriced_requests,
          review_runs: value.review_runs,
          usage_by_session: [],
          requests_by_day: value.requests_by_day.map((day) => {
            const counters = {
              date: day.date,
              request_count: day.request_count,
              total_tokens: day.total_tokens,
            };
            spend.record(counters, day, value);
            return counters;
          }),
        };
        // Bind period amounts to this load of the detail view.
        spend.record(this, value, value);
        spend.explain(value);
        return snapshot;
      },
      signal
    );
    this.summary = summary.hit?.value ?? null;
    const capabilities = getFeatures()
      .then(
        (f) =>
          (f.features as Record<string, unknown>)?.model_price_overrides ===
          true
      )
      .catch(() => false);
    const ready = title.refresh
      .then(async (name) => {
        if (!current()) return;
        this.cachedTitle = name;
        if (!this.model) {
          const fresh = await this.readDetailModel(id, signal);
          if (!current()) return;
          this.model = fresh;
        }
        if (!current()) return;
        this.loading = false;
        void this.loadUsedBy(id);
        void this.loadOwnerFlowUse(id);
      })
      .catch((error: unknown) => {
        if (current()) {
          if (error instanceof SectionRefused) {
            this.model = null;
            this.cachedTitle = '';
          }
          this.error = 'Could not load this model.';
          this.loading = false;
        }
      });
    const rates = price.refresh
      .then((p) => {
        if (!current() || priceSignal.aborted) return;
        this.pricing = p;
        this.priceIssue = '';
      })
      .catch((error: unknown) => {
        if (!current() || priceSignal.aborted) return;
        if (error instanceof SectionRefused) this.pricing = null;
        this.priceIssue =
          'Could not load this model’s price.' +
          (this.pricing && price.hit
            ? ' Showing the result from ' +
              this.formatDateTime(new Date(price.hit.savedAt).toISOString()) +
              '.'
            : '');
      });
    void Promise.all([ready, rates, capabilities]).then(([, , enabled]) => {
      if (!current() || priceSignal.aborted) return;
      this.priceOverridesEnabled = enabled;
      if (
        this.pendingPricingEdit &&
        !this.pricingEditOpen &&
        this.pricing &&
        !this.priceIssue &&
        this.canEditPrice
      ) {
        this.pendingPricingEdit = false;
        this.openPriceEditor();
      }
    });
    const usage = summary.refresh
      .then((s) => {
        if (!current()) return;
        this.summary = s;
        return s;
      })
      .catch((error: unknown) => {
        if (current()) {
          this.usageMarker = undefined;
          if (error instanceof SectionRefused) this.summary = null;
          this.error =
            'Could not load usage.' +
            (this.summary && summary.hit
              ? ' Showing the result from ' +
                this.formatDateTime(
                  new Date(summary.hit.savedAt).toISOString()
                ) +
                '.'
              : '');
        }
      })
      .finally(() => {
        if (current()) this.summaryLoading = false;
      });
    const dismissals =
      this.tab === 'usage' &&
      getAttentionDismissals(signal)
        .catch(() => DISMISSALS_UNSUPPORTED)
        .then((d) => {
          if (!current()) return;
          this.dismissalsSupported = d !== DISMISSALS_UNSUPPORTED;
          this.dismissals = d === DISMISSALS_UNSUPPORTED ? [] : d;
        });
    this.recentRequests = [];
    this.recentSessions = [];
    if (this.allowed('view_others_work'))
      void getAIModelGatewayUsageSearch(id, { ...dates, limit: 3 })
        .then((r) => {
          if (!current()) return;
          spend.observe(r, r.items);
          this.recentRequests = r.items.slice(0, 3).map((row) => {
            const item = {
              flow_name: row.flow_name,
              endpoint: row.endpoint,
              outcome: row.outcome,
              timestamp: row.timestamp,
              unpriced: row.unpriced,
              flow_execution_id: row.flow_execution_id,
              runtime_session_id: row.runtime_session_id,
            };
            spend.record(item, row, r);
            return item;
          });
        })
        .catch(() => {
          if (current())
            this.interactionsError = 'Recent requests unavailable.';
        });
    if (this.allowed('view_runtime_sessions'))
      void getAIModelRuntimeSessions(id, { ...dates, limit: 10, status: 'all' })
        .then((r) => {
          if (!current()) return;
          spend.observe(r, r.items);
          this.recentSessions = r.items.map((row) => ({
            id: row.id,
            name: sessionTitle(row),
            agent_id: row.agent_id,
            agent_name: row.agent_name,
            agent_href: row.agent_href,
            flow_id: row.flow_id,
            flow_name: row.flow_name,
            flow_href: row.flow_href,
          }));
        })
        .catch(() => {
          if (current()) this.sessionsError = 'Recent sessions unavailable.';
        });
    const [period] = await Promise.all([usage, dismissals, ready, rates]);
    if (!current()) return;
    if (!period || !this.model || this.error || this.tab !== 'usage') {
      this.usageMarker = undefined;
      return;
    }
    const state = this.attentionState;
    const marker = failureMarker(period.ai_model_id, this.selectedRange, state);
    // Keep an exact match on screen while the split loads. The summary and
    // the count settle independently and only the former belongs in the cache.
    if (this.usageMarker?.key !== marker?.key) this.usageMarker = undefined;
    if (!marker) return;
    const count =
      state.failuresSinceMarker ??
      (
        await readFailureCounts(period, [marker.pair], signal, () =>
          spend.observe({ cost_withheld: true })
        )
      )[period.ai_model_id];
    if (current())
      this.usageMarker =
        typeof count === 'number' ? { key: marker.key, count } : undefined;
  }

  private tabLink(tab: string): string {
    const url = new URL(location.href);
    url.searchParams.set('tab', tab);
    url.searchParams.delete('pricing');
    url.searchParams.set('range', this.selectedRange);
    return url.pathname + url.search;
  }

  private renderRates() {
    const p = this.pricing;
    const source = p ? PRICING_SOURCE_LABEL[p.source] : '';
    const rate = (
      label: string,
      value: number | null | undefined,
      unit = 'per 1M tokens'
    ) =>
      html`<div class="line">
        <div>
          ${label}
          <div class="muted">
            ${p?.currency || 'USD'} ${unit} ·
            ${value == null ? 'No price' : source}
          </div>
        </div>
        ${!p && !this.priceIssue ? html`<span class="sketch"></span>` : value == null ? 'Unknown' : formatCurrencyAmountExact(value, p?.currency)}
      </div>`;
    return html`<section class="sheet">
      <h2>
        Pricing
        ${this.canEditPrice && p?.fetch_supported ? html`<sl-button variant="text" size="small" data-testid="fetch-price" ?loading=${this.pricingFetching} ?disabled=${this.pricingSaving} @click=${this.fetchProviderPrice}>Fetch from provider</sl-button>` : nothing}
      </h2>
      ${this.priceIssue ? html`<div class="line" role="alert">${this.priceIssue}<sl-button size="small" @click=${() => this.loadData()}>Retry</sl-button></div>` : nothing}
      ${this.pricingNotice ? html`<div class="line" role="status">${this.pricingNotice}</div>` : nothing}
      ${this.pricingError ? html`<div class="line error" role="alert">${this.pricingError}</div>` : nothing}
      ${this.pricingEditOpen && this.canEditPrice ? html`<div class="line"><div>Review ${p?.currency} prices. Changes start at local midnight on the selected date. Past estimates stay as recorded.${this.renderPriceForm()}</div></div>` : nothing}
      ${rate('Input', p?.price.input_per_1m)}
      ${rate('Output', p?.price.output_per_1m)}
      ${rate('Cached input', p?.price.cached_input_per_1m)}
      ${p?.price.blended_per_1m != null ? rate('Blended', p.price.blended_per_1m) : nothing}
      ${rate('Per request', p?.price.request_price, 'for each request')}
      ${
        p
          ? html`<div class="line">
              <div class="muted">
                ${this.pricingProvenance()}
                ${!this.canEditPrice && !this.loading ? (this.priceOverridesEnabled ? 'You cannot edit the price here. An account admin can review your access.' : 'This account does not have price overrides.') : !p.fetch_supported ? 'This provider does not publish a supported price list.' : nothing}
              </div>
              ${this.canEditPrice && p.override_id ? html`<sl-button size="small" @click=${() => (this.overrideRemoveOpen = true)}>Remove override</sl-button>` : nothing}
            </div>`
          : nothing
      }
      ${
        this.canEditPrice && this.allowed('manage_budgets') && this.repriceSince
          ? keyed(
              this.historyVersion,
              html`<div class="line">
                <model-price-history
                  .since=${this.repriceSince}
                  .hideCost=${this.detailSpend?.withheld ?? true}
                  @history-updated=${() => {
                    this.invalidate();
                    void this.loadData();
                  }}
                ></model-price-history>
              </div>`
            )
          : nothing
      }
    </section>`;
  }
  private renderDetail() {
    const m = this.model,
      s = this.summary;
    const back = this.returnLink();
    const label = this.pricing ? PRICING_SOURCE_LABEL[this.pricing.source] : '';
    const state = s?.failed_requests
      ? 'Attention'
      : s?.successful_requests
        ? 'Healthy'
        : 'Unverified';
    const amount = s && this.detailSpend?.get(this)?.review;
    const review = this.detailSpend?.withheld
      ? 'Withheld'
      : amount == null
        ? 'Unknown'
        : formatUsdExact(amount);
    const check = new URLSearchParams(location.search).has('check');
    const budget =
      '/console/spend/budgets?subject_type=ai_model&subject_id=' +
      encodeURIComponent(this.modelId);
    const open = (label: string, href: string) =>
      html`<sl-menu-item @click=${() => Router.go(href)}
        >${label}</sl-menu-item
      >`;
    if (this.denied)
      return html`<p role="alert">
        You cannot view this model here. <a href="/console/models">Models</a>
      </p>`;
    return html`<div class="new-model">
      <view-header
        .headerText=${m?.name || this.cachedTitle || 'Model'}
        .crumbs=${[back]}
        .description=${[state, label, m?.updated_at ? 'Updated ' + this.formatDate(m.updated_at) : ''].filter(Boolean).join(' · ')}
      >
        ${m?.is_default ? html`<sl-badge slot="meta" class="chip" variant="success" pill>Default</sl-badge>` : nothing}
        <div slot="main-column" class="tools">
          ${
            m
              ? html`<sl-dropdown hoist placement="bottom-end"
                  ><sl-button size="small" slot="trigger" caret>More</sl-button>
                  <sl-menu>
                    ${!m.is_built_in && this.allowed('edit_ai_models') && !m.read_only ? html`<sl-menu-item @click=${this.openEditModal}>Edit model</sl-menu-item>` : nothing}
                    ${m.is_default && !m.is_built_in && this.allowed('edit_ai_models') && !m.read_only ? html`<sl-menu-item @click=${this.openDefaultRemoval}>Remove default</sl-menu-item>` : nothing}
                    <sl-menu-item @click=${() => this.loadData()}
                      >Refresh</sl-menu-item
                    >
                    <sl-divider></sl-divider>
                    ${this.allowed('manage_budgets') ? open('Set a budget', budget + '&dialog=set') : nothing}
                    ${this.allowed('view_cost') ? open('Spend of this model', '/console/spend?' + new URLSearchParams({ range: this.selectedRange, ...(this.gatewayModelAlias ? { model: this.gatewayModelAlias } : {}) })) : nothing}
                    ${open('Providers', '/console/models/providers')}
                    ${this.allowed('view_agents') ? open('Agents', '/console/agents') : nothing}
                    ${this.allowed('view_flows') ? open('Flows', '/console/flows') : nothing}
                    ${!m.is_built_in && this.allowed('delete_ai_models') && !m.read_only ? html`<sl-divider></sl-divider><sl-menu-item variant="danger" @click=${this.openDeleteConfirm}>Delete model</sl-menu-item>` : nothing}
                  </sl-menu></sl-dropdown
                >`
              : nothing
          }
          ${
            this.canEditPrice && this.pricing
              ? html`<sl-button
                  size="small"
                  variant="primary"
                  data-testid="edit-price"
                  ?disabled=${this.pricingEditOpen || !!this.priceIssue}
                  @click=${this.openPriceEditor}
                  >Edit price</sl-button
                >`
              : html`<sl-button
                  size="small"
                  variant="primary"
                  href=${this.tabLink('usage')}
                  >View usage</sl-button
                >`
          }
        </div>
        <nav slot="tabs" class="page-tabs" aria-label="Model sections">
          ${['Pricing', 'Usage', 'Activity'].map((t) => html`<a href=${this.tabLink(t.toLowerCase())} aria-current=${this.tab === t.toLowerCase() ? 'page' : nothing}>${t}</a>`)}
        </nav>
      </view-header>
      ${this.error ? html`<p role="alert">${this.error} <sl-button size="small" @click=${() => this.loadData()}>Retry</sl-button></p>` : nothing}
      ${
        this.tab !== 'pricing'
          ? html`<div class="bar page-bar">
              <time-range-select
                size="medium"
                ariaLabel="Model usage range"
                .value=${this.selectedRange}
                .options=${[...DATE_RANGE_OPTIONS, { value: 'last-90', label: '90d' }]}
                @range-change=${this.handleRangeChange}
              ></time-range-select>
              <span class="muted">${this.rangeWindowLabel()}</span>
            </div>`
          : nothing
      }
      ${
        this.tab === 'activity'
          ? html`${this.activity?.render() ?? 'Session details unavailable.'}
            ${this.requests ? html`<sl-input label="Search captured requests" clearable .value=${this.interactionQuery} @sl-input=${this.handleInteractionQueryChange} @sl-clear=${this.handleInteractionQueryChange}></sl-input>${this.requests.render()}` : html`<p>Captured requests require access to account work.</p>`}`
          : this.tab === 'usage'
            ? html`<section class="sheet">
                  <h2>Usage</h2>
                  <div class="line">
                    <div>
                      Estimated cost per review
                      <div class="muted">
                        ${s?.review_runs == null ? 'Review totals unavailable' : s.review_runs + (s.review_runs === 1 ? ' review run' : ' review runs') + ' in this period'}
                      </div>
                    </div>
                    ${review}
                  </div>
                  ${s?.unpriced_requests ? html`<div class="line">${formatCount(s.unpriced_requests)} unpriced requests excluded from estimates.</div>` : nothing}
                  <div class="panel">${this.renderSummarySection()}</div>
                </section>
                ${this.renderUsedBy()}
                <section class="sheet">
                  <h2>Budgets</h2>
                  <div class="panel">
                    <budget-policy-editor
                      .readOnly=${!this.allowed('manage_budgets')}
                      subjectType="ai_model"
                      .subjectId=${this.modelId}
                    ></budget-policy-editor>
                  </div>
                </section>`
            : html`${this.renderRates()}
              ${
                m
                  ? html`<section class="sheet">
                        <details ?open=${check}>
                          <summary>Gateway validation · ${state}</summary>
                          <div class="panel">
                            <p>
                              Sending a request uses this model’s credentials
                              and may incur charges.
                            </p>
                            ${this.renderGatewayValidation()}
                          </div>
                        </details>
                      </section>
                      <section class="sheet">
                        <h2>
                          Recent cases
                          <a href=${this.tabLink('activity')}>Activity</a>
                        </h2>
                        ${
                          s?.review_runs
                            ? html`<div class="line">
                                <div>
                                  Estimated cost per review
                                  <div class="muted">
                                    ${s.review_runs}
                                    ${s.review_runs === 1 ? 'review' : 'reviews'}
                                    · ${review}
                                  </div>
                                </div>
                                <a href=${this.tabLink('usage')}
                                  >Review usage</a
                                >
                              </div>`
                            : nothing
                        }
                        ${this.recentRequests.map(
                          (item) =>
                            html`<div class="line">
                              <div>
                                ${item.flow_name || item.endpoint}
                                <div class="muted">
                                  ${item.outcome === 'error' ? 'Failed' : 'Succeeded'}
                                  · ${this.formatDateTime(item.timestamp)} ·
                                  ${this.detailSpend?.label(item, item.unpriced)}
                                </div>
                              </div>
                              <a
                                href=${item.flow_execution_id ? '/console/runs/' + encodeURIComponent(item.flow_execution_id) : item.runtime_session_id ? sessionHref(item.runtime_session_id) : this.tabLink('activity')}
                                >Open case</a
                              >
                            </div>`
                        )}
                        ${this.recentSessions.slice(0, 2).map(
                          (row) =>
                            html`<div class="line">
                              <a href=${sessionHref(row.id)}>${row.name}</a>
                              <a
                                href=${sessionHref(row.id)}
                                @click=${(e: MouseEvent) => openSessionWindow(e, currentConsoleSession()!.cache.scope.account, row.id)}
                                >Open in window</a
                              >
                            </div>`
                        )}
                        ${!s?.review_runs && !this.recentSessions.length && !this.recentRequests.length ? html`<div class="line muted">${this.sessionsError || this.interactionsError || 'No visible cases in this period.'}</div>` : nothing}
                      </section>
                      <section class="sheet">
                        <details>
                          <summary>Model details and access</summary>
                          <div class="panel">
                            <capability-extension
                              name="resource-access"
                              .context=${{ kind: 'ai_model', resourceId: m.id, sharedFrom: m.is_shared ? m.owner_name : undefined, readOnly: m.read_only || m.is_shared || m.is_built_in }}
                            ></capability-extension>
                            ${this.renderMetadata()}${this.renderExecutorEligibility()}${this.renderStructuredResultHint()}${this.renderOwnerFlowUse()}
                            ${
                              this.ownerReview !== undefined
                                ? html`${modelAccess(this.gatewayModelAlias, this.ownerReview)}
                                    <p>
                                      ${this.ownerReview ? 'Flows you own can use this subscription’s quota.' : 'Your flows lose access to this subscription.'}
                                    </p>
                                    <sl-button
                                      @click=${() => (this.ownerReview = undefined)}
                                      >Cancel</sl-button
                                    >
                                    <sl-button
                                      @click=${() => {
                                        void this.toggleOwnerFlowUse(
                                          this.ownerReview!
                                        );
                                        this.ownerReview = undefined;
                                      }}
                                      >Confirm change</sl-button
                                    >`
                                : nothing
                            }
                          </div>
                        </details>
                      </section>`
                  : nothing
              }`
      }
      ${this.renderRemoveOverrideDialog()}${this.renderModelDialogs()}
    </div>`;
  }

  onBeforeEnter(location: {
    params: { modelId?: string };
    search?: string;
  }): void {
    const nextModelId = location.params.modelId ?? '';
    const changed = this.modelId !== nextModelId;
    this.modelId = nextModelId;
    if (changed) this.resetDetail();
    if (this.redesigned) {
      this.readRoute(location.search ?? '');
      if (this.initialized) void this.loadData();
      return;
    }

    if (this.initialized) {
      this.pendingPricingEdit =
        new URLSearchParams(location.search).get('pricing') === 'edit';
      if (changed || this.denied) void this.loadData();
      else if (this.pendingPricingEdit) this.requestUpdate();
    }
  }

  connectedCallback(): void {
    super.connectedCallback();
    if (consoleSessionResolving()) {
      void consoleSessionReady().then(() => this.connectDetail());
    } else this.connectDetail();
  }

  private connectDetail(): void {
    if (!this.isConnected || this.initialized) return;
    this.initialized = true;
    this.connectRealtime();
    let redesigned = this.redesigned;
    this.unsubscribePreferences = subscribeConsolePreferences(() => {
      if (redesigned === this.redesigned) return;
      redesigned = this.redesigned;
      this.denied = false;
      this.resetDetail();
      if (this.redesigned) this.readRoute(location.search);
      void this.loadData();
    });
    if (this.redesigned) this.readRoute(location.search);
    this.unsubscribeModelUsage = onApiCachesInvalidated(() => {
      this.resetModelUsage();
      queueMicrotask(() => {
        if (this.isConnected && localStorage.getItem('accessToken'))
          void this.loadData({ preserveLoadingState: true });
      });
    });
    // The attention list links here with ?pricing=edit, so "Set price" lands
    // on the form rather than on a page with a form somewhere down it.
    this.pendingPricingEdit =
      new URLSearchParams(window.location.search).get('pricing') === 'edit';

    if (this.modelId) void this.loadData();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.unsubscribePreferences?.();
    this.resetDetail();
    this.unsubscribeModelUsage?.();
    this.resetModelUsage();
    this.initialized = false;
    this.unsubscribeRealtime?.();
    this.liveReads.reset();
    if (this.interactionSearchDebounce) {
      clearTimeout(this.interactionSearchDebounce);
      this.interactionSearchDebounce = undefined;
    }
  }

  private connectRealtime(): void {
    const scheduleRefresh = this.liveReads.request;
    const unsubscribers = [
      unifiedWebSocketManager.subscribe(
        'gateway_activity',
        scheduleRefresh,
        (message) => sameModelId(message?.payload?.ai_model_id, this.modelId)
      ),
      unifiedWebSocketManager.subscribe(
        'budget_health',
        scheduleRefresh,
        (message) => sameModelId(message?.payload?.ai_model_id, this.modelId)
      ),
      unifiedWebSocketManager.subscribe(
        'runtime_sessions',
        scheduleRefresh,
        (message) => this.shouldRefreshForRuntimeSession(message)
      ),
      // A reconnect may have missed events, so it reloads. The socket's
      // first sign-in arrives while the page's own first load is reading
      // the same state, and reloading then asked for everything twice.
      unifiedWebSocketManager.subscribe(
        'system',
        () => {
          if (Date.now() - this.lastLoadStartedAt < RECONNECT_RELOAD_GRACE_MS)
            return;
          this.liveReads.prompt();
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

  private shouldRefreshForRuntimeSession(message: any): boolean {
    const runtimeSessionId = message?.payload?.runtime_session_id;
    if (!runtimeSessionId) {
      return false;
    }
    if (this.selectedSessionId === runtimeSessionId) {
      return true;
    }
    return (
      this.visibleSessions?.some(
        (session) => session.id === runtimeSessionId
      ) ?? false
    );
  }

  private loadData(
    options: { preserveLoadingState?: boolean; markUpdating?: boolean } = {}
  ): Promise<void> {
    return this.liveReads.run(() => this.readData(options));
  }

  private async readData(
    options: { preserveLoadingState?: boolean; markUpdating?: boolean } = {}
  ): Promise<void> {
    if (!this.modelId) {
      this.error = 'Missing AI model id.';
      this.loading = false;
      return;
    }

    if (this.model && !sameModelId(this.model.id, this.modelId))
      this.resetDetail();
    // Both frames share the shell's lifetime for identity, account and access.
    const cache = currentConsoleSession()?.cache;
    this.release?.();
    this.release = cache?.onDispose(() => {
      this.resetDetail();
      this.denied = true;
    });
    if (this.redesigned) return this.loadDetail();
    if (this.denied && !cache) return;
    this.denied = false;
    if (this.refreshInFlight) {
      this.pendingReload = {
        // The latest caller decides whether a spinner is wanted; a queued
        // request for the dim treatment survives either way.
        preserveLoadingState: options.preserveLoadingState,
        markUpdating:
          options.markUpdating || this.pendingReload?.markUpdating || false,
      };
      // The queued reload reads the range and the query as they are when it
      // runs, so the last answer on screen is the last one asked for.
      if (this.pendingReload.markUpdating) {
        this.updating = true;
      }
      return;
    }
    this.refreshInFlight = true;
    this.lastLoadStartedAt = Date.now();
    const generation = ++this.loadGeneration;
    ++this.interactionsRequestId;
    const modelId = this.modelId;
    const isCurrent = () =>
      generation === this.loadGeneration && modelId === this.modelId;
    const permission = canReadModelSpend().then((allowed) => {
      if (!allowed && isCurrent()) this.spendWithheld = true;
      return allowed;
    });
    if (!sameModelId(this.model?.id, modelId)) {
      this.summary = null;
      this.sessions = null;
      this.interactions = null;
      // Another model's consumers must not show here, nor be subtracted
      // from this model's traffic as "configured".
      this.usedBy = null;
      this.usedByError = null;
      this.ownerFlowUse = null;
      this.ownerFlowUseError = null;
    }
    if (!options.preserveLoadingState) {
      this.loading = true;
    }
    if (options.markUpdating) {
      this.updating = true;
    }
    this.error = null;

    try {
      this.controller = new AbortController();
      const model = await this.readDetailModel(modelId, this.controller.signal);
      if (!isCurrent()) return;
      this.model = model;
      void this.loadUsedBy(modelId);
      void this.loadOwnerFlowUse(modelId);
    } catch (error) {
      if (!isCurrent()) return;
      this.error =
        error instanceof Error ? error.message : 'Failed to fetch AI model';
      this.model = null;
      this.summary = null;
      this.sessions = null;
      this.interactions = null;
      this.loading = false;
      this.updating = false;
      this.refreshInFlight = false;
      this.runPendingReload();
      return;
    }

    this.loading = false;
    this.summaryLoading = true;
    this.sessionsLoading = true;
    this.sessionsError = null;
    // The interactions card waits until the summary is on screen. It is the
    // slower of the two list reads, and it must not hold the page (#1688).
    this.interactionsLoading = true;
    void this.loadPricing();

    try {
      const params = this.buildSummaryParams();
      const summaryLoaded = getAIModelGatewayUsageSummary(this.modelId, params)
        .then(async (summary) => {
          const refused = modelSpendRefused(summary, [
            ...(summary.requests_by_day ?? []),
            ...(summary.usage_by_session ?? []),
          ]);
          const allowed = !refused && (await permission);
          if (!isCurrent()) return;
          // A newly authorized summary cannot revive an earlier search page.
          if (this.spendWithheld && allowed) this.interactions = null;
          this.spendWithheld = !allowed;
          this.summary = summary;
        })
        .catch((error: unknown) => {
          if (!isCurrent()) return;
          this.summary = null;
          this.spendWithheld = true;
          this.error =
            error instanceof Error
              ? error.message
              : 'Could not load usage summary';
        })
        .finally(() => {
          if (isCurrent()) {
            this.summaryLoading = false;
            void this.loadInteractions();
          }
        });
      await Promise.all([
        summaryLoaded,
        getAIModelRuntimeSessions(this.modelId, {
          ...params,
          limit: 10,
          status: 'all',
        })
          .then((sessions) => {
            if (isCurrent()) this.sessions = sessions;
          })
          .catch((error: unknown) => {
            if (!isCurrent()) return;
            this.sessionsError =
              error instanceof Error
                ? error.message
                : 'Could not load model sessions';
            this.sessions = null;
          })
          .finally(() => {
            if (isCurrent()) this.sessionsLoading = false;
          }),
        // A console that cannot read dismissals still has a detail page; it
        // just offers no dismiss control, as it did before.
        getAttentionDismissals()
          .catch(() => DISMISSALS_UNSUPPORTED)
          .then((dismissals) => {
            if (!isCurrent()) return;
            this.dismissalsSupported = dismissals !== DISMISSALS_UNSUPPORTED;
            this.dismissals =
              dismissals === DISMISSALS_UNSUPPORTED ? [] : dismissals;
          }),
      ]);
      if (isCurrent()) await this.loadFailuresSinceMarker();
    } catch (error) {
      if (isCurrent())
        this.error =
          error instanceof Error
            ? error.message
            : 'Failed to fetch AI model observability data';
    } finally {
      if (isCurrent()) {
        this.loading = false;
        this.updating = false;
        this.refreshInFlight = false;
        this.runPendingReload();
      }
    }
  }

  /** Where this model stands, by the rule the Overview and the inbox use. */
  private get attentionState(): ModelAttentionState {
    return modelAttentionState(
      {
        // The alias the failed calls carried, never the alias configured
        // today: a key of our own invention would not match the dismissal the
        // inbox stores for the same failures.
        failureAlias: this.summary?.last_failure_alias,
        modelAlias: this.model?.alias,
        modelId: this.model?.id,
        providerName: this.summary?.provider_name || this.model?.provider_name,
        failedRequests: this.summary?.failed_requests || 0,
        lastFailureAt: this.summary?.last_failure_at,
        failedRequestsSince: this.summary?.failed_requests_since,
        credentialsStatus: this.model?.credentials_status,
        credentialsLastError: this.model?.credentials_last_error,
        credentialsLastErrorCode: this.model?.credentials_last_error_code,
        credentialsLastFailedAt: this.model?.credentials_last_failed_at,
        credentialsLastVerifiedAt: this.model?.credentials_last_verified_at,
        credentialType: this.model?.credential_type,
        aliasFailures: (this.summary?.alias_failures || []).map((group) => ({
          failureAlias: group.alias,
          lastFailureAt: group.last_failure_at,
          failedRequests: group.failed_requests,
          failedRequestsSince: group.failed_requests_since,
        })),
      },
      this.dismissals
    );
  }

  /**
   * Where this model stands on price, by the rule the Models page and the
   * inbox use, and keyed by the alias the gateway records on every request so
   * a marker made here is the marker they read.
   *
   * New summaries report unpriced usage independently. For older replies
   * only infer it from a visible, known amount or a missing tariff.
   */
  private get unpricedState(): UnpricedAttentionState {
    const gatewayAlias = this.getGatewayConfig()?.model_alias;
    return unpricedAttentionState(
      {
        modelAlias:
          (typeof gatewayAlias === 'string' && gatewayAlias.trim()) ||
          this.model?.alias,
        providerName: this.summary?.provider_name || this.model?.provider_name,
        unpricedRequests: this.unpricedRequestsInWindow(),
      },
      this.dismissals
    );
  }

  /** Requests in the window that carry no cost, by the rule above. */
  private unpricedRequestsInWindow(): number {
    if (this.redesigned && this.summary?.unpriced_requests != null)
      return this.summary.unpriced_requests;
    if (typeof this.summary?.unpriced_request_count === 'number')
      return this.summary.unpriced_request_count;
    const requests = this.summary?.total_requests || 0;
    if (requests <= 0) return 0;
    // Before the price loads (or when that request failed) the page says
    // nothing rather than guessing.
    if (!this.pricing) return 0;
    if (this.pricing.source === 'none') return requests;
    // A missing spend decision says nothing about price coverage.
    if (this.redesigned) return 0;
    const price = this.pricing.price || {};
    const priced = [
      price.input_per_1m,
      price.output_per_1m,
      price.cached_input_per_1m,
      price.blended_per_1m,
      price.request_price,
    ].some((value) => typeof value === 'number' && value > 0);
    if (!priced) return 0;
    return !this.spendWithheld && this.summary?.estimated_cost === 0
      ? requests
      : 0;
  }

  /**
   * When an acknowledged failure has been overtaken, ask the API to count
   * only the failures that arrived after the acknowledgement. Rare, so the
   * usual load keeps the requests it already made.
   */
  private async loadFailuresSinceMarker(): Promise<void> {
    const spend = this.detailSpend;
    const state = this.attentionState;
    if (!this.modelId || state.status !== 'failing' || !state.markerFailureAt) {
      return;
    }
    const generation = this.loadGeneration;
    try {
      const split = await getAIModelGatewayUsageSummary(this.modelId, {
        ...this.buildSummaryParams(),
        failedSince: state.markerFailureAt,
      });
      if (generation !== this.loadGeneration) return;
      if (spend !== this.detailSpend) return;
      spend?.observe(split, split.requests_by_day);
      if (
        !this.redesigned &&
        modelSpendRefused(split, [
          ...(split.requests_by_day ?? []),
          ...(split.usage_by_session ?? []),
        ])
      )
        this.spendWithheld = true;
      if (typeof split.failed_requests_since === 'number' && this.summary) {
        this.summary = {
          ...this.summary,
          failed_requests_since: split.failed_requests_since,
        };
      }
    } catch (error) {
      if (
        generation === this.loadGeneration &&
        error instanceof ApiError &&
        [401, 403].includes(error.status)
      )
        this.spendWithheld = true;
      // The page still says Attention; it just cannot add "N failed since".
    }
  }

  /** Run the reload that arrived while the last one was still in flight. */
  private runPendingReload(): void {
    const pending = this.pendingReload;
    if (!pending) {
      return;
    }
    this.pendingReload = null;
    void this.loadData(pending);
  }

  private buildSummaryParams(): GatewayUsageSummaryParams {
    const params: GatewayUsageSummaryParams = {};
    const range = resolveTimeRange(this.selectedRange);

    if (range.startDate) {
      params.startDate = range.startDate;
    }
    if (range.endDate) {
      params.endDate = range.endDate;
    }

    return params;
  }

  private getLocalDateString(date: Date): string {
    const year = date.getFullYear();
    const month = `${date.getMonth() + 1}`.padStart(2, '0');
    const day = `${date.getDate()}`.padStart(2, '0');
    return `${year}-${month}-${day}`;
  }

  private handleRangeChange(event: Event) {
    const value = (event as CustomEvent<{ value: string }>).detail
      ?.value as TimeRangeKey;
    this.changeRange(value);
  }

  private changeRange(value: TimeRangeKey): void {
    if (!value || value === this.selectedRange) {
      return;
    }
    this.selectedRange = value;
    if (this.redesigned) replaceListFilters({ range: value });
    // The numbers on screen stay readable while the new window loads; only a
    // page that has nothing to show yet gets a spinner.
    void this.loadData({ preserveLoadingState: true, markUpdating: true });
  }

  private handleInteractionQueryChange(event: Event) {
    this.interactionQuery = (
      event.target as HTMLInputElement & { value: string }
    ).value;
    // The search runs on the server, so a keystroke is not a request: the
    // page waits for a pause in typing instead of an Apply button.
    if (this.interactionSearchDebounce) {
      clearTimeout(this.interactionSearchDebounce);
    }
    this.interactionSearchDebounce = setTimeout(() => {
      this.interactionSearchDebounce = undefined;
      if (this.redesigned) this.showActivity();
      else void this.loadInteractions();
    }, 300);
  }

  /**
   * Only the captured interactions depend on the query, so a pause in typing
   * is one request. Reloading the page would cost five (the model, its price,
   * the summary, the sessions and the search) to change one list.
   */
  /** Configuration, not traffic: independent of the selected range. */
  private async loadUsedBy(modelId: string): Promise<void> {
    const generation = this.loadGeneration;
    this.usedByError = null;
    try {
      const usedBy = await getAIModelUsedBy(modelId, this.controller?.signal);
      if (generation === this.loadGeneration && modelId === this.modelId)
        this.usedBy = usedBy;
    } catch (error) {
      if (generation !== this.loadGeneration || modelId !== this.modelId)
        return;
      this.usedBy = null;
      this.usedByError =
        error instanceof Error
          ? error.message
          : 'Could not load what uses this model';
    }
  }

  private get visibleSessions():
    readonly (RecentSession | RuntimeSessionSummary)[] | undefined {
    return this.redesigned ? this.recentSessions : this.sessions?.items;
  }

  /**
   * Agents and flows seen calling this model in the loaded sessions that are
   * not configured to use it. Traffic is evidence of use, not of
   * configuration, so these are listed apart and labelled as observed.
   */
  private observedConsumers(): {
    key: string;
    kind: 'Agent' | 'Flow';
    name: string;
    href: string;
  }[] {
    const configured = new Set([
      ...(this.usedBy?.agents || []).map((agent) => `agent:${agent.id}`),
      ...(this.usedBy?.flows || []).map((flow) => `flow:${flow.id}`),
    ]);
    const seen = new Map<
      string,
      { key: string; kind: 'Agent' | 'Flow'; name: string; href: string }
    >();
    const add = (
      key: string,
      kind: 'Agent' | 'Flow',
      name: string,
      href: string
    ) => {
      if (!configured.has(key) && !seen.has(key))
        seen.set(key, { key, kind, name, href });
    };
    for (const session of this.visibleSessions || []) {
      if (session.agent_id)
        add(
          `agent:${session.agent_id}`,
          'Agent',
          session.agent_name || session.agent_id,
          session.agent_href ||
            `/console/agents/${encodeURIComponent(session.agent_id)}`
        );
      if (session.flow_id)
        add(
          `flow:${session.flow_id}`,
          'Flow',
          session.flow_name || session.flow_id,
          session.flow_href ||
            `/console/flows/${encodeURIComponent(session.flow_id)}`
        );
    }
    return [...seen.values()];
  }

  private observedCaption(): string {
    const count = this.visibleSessions?.length ?? 0;
    const sessions =
      count === 1
        ? 'the most recent session'
        : `the ${count} most recent sessions`;
    return `Called this model in ${sessions} (${this.rangeWindowLabel()}) but is not configured to use it.`;
  }

  private async loadOwnerFlowUse(modelId: string): Promise<void> {
    const generation = this.loadGeneration;
    try {
      const state = await getAIModelOwnerFlowUse(modelId);
      if (generation === this.loadGeneration && modelId === this.modelId)
        this.ownerFlowUse = state;
    } catch {
      // Optional card: an older server without the route shows nothing.
      if (generation === this.loadGeneration && modelId === this.modelId)
        this.ownerFlowUse = null;
    }
  }

  private renderExecutorEligibility():
    ReturnType<typeof html> | typeof nothing {
    const entries = this.model?.executor_eligibility;
    if (!entries || Object.keys(entries).length === 0) return nothing;
    const labels: Record<string, string> = {
      hosted: 'Hosted flows',
      private_runner_container: 'Private runner containers',
      private_runner_host: 'Private runner with host profile',
      interactive_agent: 'Interactive agent',
    };
    return html`<div class="metadata-stack" data-executor-eligibility>
      <div class="model-title">Executor eligibility</div>
      <div class="meta-line">
        For your identity and flows you own. Runner availability and provider
        access are checked when you run.
      </div>
      ${Object.entries(entries).map(
        ([kind, entry]) => html`
          <div class="meta-line">
            <strong>${labels[kind] || kind}:</strong>
            ${entry.eligible ? 'Eligible' : 'Not eligible'}
            ${entry.message ? html`<span> — ${entry.message}</span>` : nothing}
          </div>
        `
      )}
    </div>`;
  }

  private async toggleOwnerFlowUse(enabled: boolean): Promise<void> {
    const modelId = this.modelId;
    this.ownerFlowUseSaving = true;
    this.ownerFlowUseError = null;
    try {
      const state = await setAIModelOwnerFlowUse(modelId, enabled);
      if (modelId === this.modelId) {
        this.ownerFlowUse = state;
        const model = await getAIModel(modelId);
        if (modelId === this.modelId) this.model = model;
      }
    } catch (error) {
      if (modelId !== this.modelId) return;
      this.ownerFlowUseError =
        error instanceof Error ? error.message : 'Could not change the setting';
    } finally {
      this.ownerFlowUseSaving = false;
    }
  }

  /**
   * OpenRouter may send each request to a different upstream provider, and
   * structured results depend on which one answers. Shown for an
   * OpenRouter-routed model whose provider preference pins no upstream.
   */
  private renderStructuredResultHint() {
    const model = this.model as any;
    if (!model || !isOpenRouterRouted(model)) return nothing;
    if (pinsUpstreamProvider(model.model_parameters?.provider)) return nothing;
    return html`<sl-alert
      variant="warning"
      open
      data-testid="model-structured-result-hint"
    >
      <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
      Structured results on OpenRouter depend on the upstream provider that
      serves each request. Flows with a result schema on this model can end
      without a usable result when OpenRouter picks a different provider. Set a
      provider preference (only, or order with fallbacks off) to pin one.
      <a
        href=${STRUCTURED_RESULTS_DOCS_HREF}
        target="_blank"
        rel="noopener noreferrer"
        >Structured results and upstream providers</a
      >
    </sl-alert>`;
  }

  /**
   * Subscription owner's opt-in to run their own hosted flows on this
   * subscription. Rendered only for the owner; nobody else can change it.
   */
  private renderOwnerFlowUse() {
    const state = this.ownerFlowUse;
    if (!state?.applicable || !state.can_manage) return nothing;
    const usage = state.usage;
    return html`
      <sl-card data-testid="owner-flow-use">
        <div slot="header" class="model-heading">
          <div class="model-title">Use from my flows</div>
        </div>
        <sl-switch
          ?checked=${state.enabled}
          ?disabled=${this.ownerFlowUseSaving}
          @sl-change=${(event: Event) => {
            const target = event.target as HTMLInputElement;
            if (this.redesigned) {
              this.ownerReview = target.checked;
              target.checked = state.enabled;
            } else void this.toggleOwnerFlowUse(target.checked);
          }}
          >Let flows I own run on this subscription</sl-switch
        >
        <p class="meta-line" data-testid="owner-flow-use-note">
          Hosted runs of your flows use this subscription's quota.
          ${
            (this.model?.provider_name || '').toLowerCase() === 'openai-codex'
              ? 'OpenAI recommends API keys for automation; a private runner is the closer match to its guidance.'
              : "Check your provider's terms for automated use."
          }
          <a
            href="https://docs.preloop.ai/guide/flows/model-routing/#subscription-credentials-and-execution-identity"
            target="_blank"
            rel="noopener"
            >Learn more</a
          >
        </p>
        ${
          state.enabled && usage
            ? html`<p class="meta-line" data-testid="owner-flow-use-usage">
                Used by your flows in the last 30 days:
                ${formatCount(usage.request_count)}
                request${usage.request_count === 1 ? '' : 's'} across
                ${formatCount(usage.execution_count)}
                run${usage.execution_count === 1 ? '' : 's'},
                ${formatCount(usage.total_tokens)} tokens
                (${formatUsd(usage.api_equivalent_cost)} est. at API prices,
                covered by the subscription).
              </p>`
            : nothing
        }
        ${
          this.ownerFlowUseError
            ? html`<p class="meta-line" role="alert">
                ${this.ownerFlowUseError}
              </p>`
            : nothing
        }
      </sl-card>
    `;
  }

  private renderUsedBy() {
    const usedBy = this.usedBy;
    // Until the configured list is known, nothing can be called unconfigured.
    const observed = usedBy ? this.observedConsumers() : [];
    const consumers = usedBy
      ? [
          ...usedBy.agents.map((agent) => ({
            key: `agent:${agent.id}`,
            kind: 'Agent',
            name: agent.name,
            detail: agent.agent_kind,
            href: `/console/agents/${encodeURIComponent(agent.id)}`,
          })),
          ...usedBy.flows.map((flow) => ({
            key: `flow:${flow.id}`,
            kind: 'Flow',
            name: flow.name,
            detail: null,
            href: `/console/flows/${encodeURIComponent(flow.id)}`,
          })),
        ]
      : [];
    if (this.redesigned && usedBy && consumers.length) {
      const links = consumers.map((c) => ({ ...c, id: c.key }));
      return html`<section class="sheet">
        <h2>
          Used by
          <span class="muted"
            >${flowCountsLabel(usedBy.flows)} · ${usedBy.agents.length}
            agents${usedBy.truncated ? ' · More may be configured' : ''}</span
          >
        </h2>
        <console-windowed-list
          records
          label="Configured models"
          .rows=${links}
          .columns=${[{ label: 'Name' }, { label: 'Kind' }]}
          .present=${(c: (typeof links)[number]) => ({ id: c.id, name: c.name, href: c.href, facts: [c.kind], actions: c.detail || c.kind })}
        ></console-windowed-list>
        ${observed.length ? html`<div class="panel">${this.observedCaption()} ${observed.map((c) => html`<a href=${c.href}>${c.name}</a> `)}</div>` : nothing}
      </section>`;
    }
    return html`
      <sl-card class="used-by" data-testid="model-used-by">
        <div slot="header" class="model-heading">
          <div class="model-title">Used by</div>
          ${
            usedBy
              ? html`<div class="meta-line">
                  ${`${usedBy.agents.length} agent${usedBy.agents.length === 1 ? '' : 's'} · ${flowCountsLabel(usedBy.flows)}`}
                </div>`
              : nothing
          }
        </div>
        ${
          this.usedByError
            ? html`<p class="meta-line" role="alert">
                ${this.usedByError}.
                <a
                  href="#"
                  @click=${(event: Event) => {
                    event.preventDefault();
                    void this.loadUsedBy(this.modelId);
                  }}
                  >Retry</a
                >
              </p>`
            : !usedBy
              ? html`<p class="meta-line" role="status">
                  Loading configured agents and flows…
                </p>`
              : consumers.length
                ? html`<ul class="used-by-list">
                    ${consumers.map(
                      (item) =>
                        html`<li>
                          <sl-badge class="chip" variant="neutral" pill
                            >${item.kind}</sl-badge
                          >
                          <a href=${item.href}>${item.name}</a>
                          ${
                            item.detail
                              ? html`<span class="meta-line"
                                  >${item.detail}</span
                                >`
                              : nothing
                          }
                        </li>`
                    )}
                  </ul>`
                : html`<p class="used-by-empty meta-line">
                    No agent or flow is configured to use this model. Pick it in
                    an agent's model settings or a flow's model field.
                  </p>`
        }
        ${
          usedBy?.truncated
            ? html`<p class="meta-line">
                Showing the first results only; more are configured.
              </p>`
            : nothing
        }
        ${
          observed.length
            ? html`<div class="observed" data-testid="model-observed">
                <div class="observed-title">Observed, not configured</div>
                <div class="meta-line">${this.observedCaption()}</div>
                <ul class="used-by-list">
                  ${observed.map(
                    (item) =>
                      html`<li>
                        <sl-badge class="chip" variant="neutral" pill
                          >${item.kind}</sl-badge
                        >
                        <a href=${item.href}>${item.name}</a>
                      </li>`
                  )}
                </ul>
              </div>`
            : nothing
        }
      </sl-card>
    `;
  }

  private async loadInteractions() {
    if (!this.modelId) {
      return;
    }
    // Two searches can be in flight at once, and the slower one must not
    // overwrite the newer answer.
    const request = ++this.interactionsRequestId;
    this.interactionsLoading = true;

    try {
      const permission = canReadModelSpend().then((allowed) => {
        if (!allowed && request === this.interactionsRequestId)
          this.spendWithheld = true;
        return allowed;
      });
      const results = await getAIModelGatewayUsageSearch(this.modelId, {
        ...this.buildSummaryParams(),
        query: this.interactionQuery.trim() || undefined,
        limit: 10,
      });
      const refused =
        modelSpendRefused(results, results.items) || !(await permission);
      if (request !== this.interactionsRequestId) {
        return;
      }
      if (refused) this.spendWithheld = true;
      this.interactions = results;
      this.interactionsError = null;
    } catch (error) {
      console.error('Failed to search captured model interactions:', error);
      if (request !== this.interactionsRequestId) {
        return;
      }
      if (error instanceof ApiError && [401, 403].includes(error.status))
        this.spendWithheld = true;
      this.interactionsError =
        error instanceof Error
          ? error.message
          : 'Failed to search captured interactions';
      this.interactions = null;
    } finally {
      if (request === this.interactionsRequestId) {
        this.interactionsLoading = false;
      }
    }
  }

  /**
   * The range control's own short label ("7d", "30d"), for "failed in 7d";
   * empty for All time, where "in" has no window to name.
   */
  private rangeShortLabel(): string {
    if (this.selectedRange === 'all') return '';
    return (
      DATE_RANGE_OPTIONS.find((option) => option.value === this.selectedRange)
        ?.label || ''
    );
  }

  /**
   * Which days the numbers cover, restated under the control that chose them.
   * The server's own window wins over the client's preset.
   */
  private rangeWindowLabel(): string {
    const requested = resolveTimeRange(this.selectedRange);
    return formatTimeRangeWindow({
      startDate: this.summary?.period_start ?? requested.startDate,
      endDate: this.summary?.period_end ?? requested.endDate,
    });
  }

  /** Compact at 1000 and above, as DESIGN.md "Numbers" says (U-01). */
  private formatNumber(value: number | null | undefined): string {
    return typeof value === 'number' ? formatCount(value) : '0';
  }

  // A return visit needs a fresh read even when the previous visit to the
  // same URL is still in flight. A signal also keeps those GETs independent.
  private priceRead?: AbortController;

  private startPriceRead(): AbortSignal {
    this.priceRead?.abort();
    this.priceRead = new AbortController();
    return this.priceRead.signal;
  }

  private async loadPricing(): Promise<void> {
    const id = this.modelId;
    if (!id || this.denied) return;
    const signal = this.startPriceRead();
    const current = () =>
      !signal.aborted && this.isConnected && this.modelId === id;
    try {
      const [pricing, features] = await Promise.all([
        readPrice(id, signal),
        getFeatures().catch(() => ({ features: {} })),
      ]);
      if (!current()) return;
      this.pricing = pricing;
      this.priceIssue = '';
      this.priceOverridesEnabled =
        ((features.features || {}) as Record<string, unknown>)
          .model_price_overrides === true;
    } catch {
      if (!current()) return;
      if (this.redesigned)
        this.priceIssue = 'Could not confirm the current price.';
      this.pricing = null;
    }
  }

  private get canEditPrice(): boolean {
    const session = currentConsoleSession();
    return (
      !this.denied &&
      !!this.model &&
      sameModelId(this.model.id, this.modelId) &&
      sameModelId(this.pricing?.ai_model_id, this.modelId) &&
      !this.model.is_built_in &&
      (!this.redesigned || (!this.model.read_only && !this.model.is_shared)) &&
      this.priceOverridesEnabled &&
      (!session ||
        (this.allowed('edit_ai_models') && this.allowed('view_ai_models'))) &&
      (this.redesigned || this.editPermissions.allows('edit_ai_models'))
    );
  }

  // Capture the write destination once. The object also identifies this
  // particular opening, even if a later visit has identical model data.
  private priceTarget: PriceTarget | null = null;

  private currentPriceTarget(): PriceTarget | null {
    if (!this.isConnected || !this.canEditPrice || !this.pricing || !this.model)
      return null;
    return {
      cache: currentConsoleSession()?.cache,
      id: this.modelId,
      alias:
        this.pricing.model_alias || this.gatewayModelAlias || this.model.name,
      gatewayAlias: this.gatewayModelAlias,
      modelAlias: this.model.alias,
      owner: this.model.account_id,
      identifier: this.model.model_identifier,
      provider: this.model.provider_name || null,
      currency: this.pricing.currency || 'USD',
      overrideId: this.pricing.override_id || null,
    };
  }

  private matchesPriceTarget(target: PriceTarget): boolean {
    const current = this.currentPriceTarget();
    return (
      !!current &&
      current.cache === target.cache &&
      current.id === target.id &&
      current.alias === target.alias &&
      current.gatewayAlias === target.gatewayAlias &&
      current.modelAlias === target.modelAlias &&
      current.owner === target.owner &&
      current.identifier === target.identifier &&
      current.provider === target.provider &&
      current.currency === target.currency &&
      // The confirmed read after a create can carry a new override id.
      (current.overrideId === target.overrideId ||
        (this.pricingSaving && !this.pricingEditOpen))
    );
  }

  private activePriceTarget(target: PriceTarget): boolean {
    if (this.priceTarget !== target) return false;
    if (this.matchesPriceTarget(target)) return true;
    this.discardPriceEditor();
    return false;
  }

  private discardPriceEditor(): void {
    this.releaseFirstRate?.();
    this.priceTarget = null;
    this.pendingPricingEdit = false;
    this.pricingEditOpen = this.pricingFetching = this.pricingSaving = false;
    this.pricingError = this.pricingNotice = null;
    this.resetPriceDraft();
  }

  /** Fill the form from the price in force, so editing starts from today. */
  private resetPriceDraft(price?: AIModelPricingResponse['price']): void {
    this.priceDraft = {
      input: this.priceInputValue(price?.input_per_1m),
      output: this.priceInputValue(price?.output_per_1m),
      cachedInput: this.priceInputValue(price?.cached_input_per_1m),
      request: this.priceInputValue(price?.request_price),
      effectiveFrom: this.getLocalDateString(new Date()),
    };
  }

  /** Ends the arrival hold of {@link holdFirstRate}, if one is armed. */
  private releaseFirstRate: (() => void) | null = null;

  /**
   * Put focus on the first rate of the price form that just opened, unless
   * the person has since chosen another control. Free are: nothing focused,
   * the control that opened the form, and, for an arrival from a Set price
   * link (no trigger), the page title the frame focuses on arrival.
   */
  private async focusFirstRate(
    trigger: Element | null,
    target: PriceTarget
  ): Promise<void> {
    await this.updateComplete;
    const input = this.renderRoot.querySelector<
      HTMLElement & { updateComplete?: Promise<unknown> }
    >('[data-testid=price-input]');
    if (!input || !this.pricingEditOpen) return;
    await input.updateComplete;
    let active = document.activeElement;
    while (active?.shadowRoot?.activeElement)
      active = active.shadowRoot.activeElement;
    const host = (active?.getRootNode() as ShadowRoot | null)?.host ?? null;
    const free =
      !active ||
      active === document.body ||
      (trigger !== null && (active === trigger || host === trigger)) ||
      (trigger === null && active.localName === 'h1');
    if (
      !free ||
      !input.isConnected ||
      !this.pricingEditOpen ||
      this.priceTarget !== target
    )
      return;
    input.focus();
    if (trigger === null) this.holdFirstRate(input);
  }

  /**
   * On arrival the frame focuses the page title once the title announces
   * itself, which can come after the form took focus. Return that one focus
   * to the first rate. The first key or pointer press ends the hold, so a
   * title the person moves to keeps focus.
   */
  private holdFirstRate(input: HTMLElement): void {
    this.releaseFirstRate?.();
    const header = this.renderRoot.querySelector('view-header');
    if (!header) return;
    const release = (): void => {
      header.removeEventListener('focusin', restore);
      window.removeEventListener('keydown', release, true);
      window.removeEventListener('pointerdown', release, true);
      if (this.releaseFirstRate === release) this.releaseFirstRate = null;
    };
    const restore = (focus: Event): void => {
      const target = focus.composedPath()[0];
      if (!(target instanceof HTMLElement) || target.localName !== 'h1') return;
      release();
      if (input.isConnected && this.pricingEditOpen) input.focus();
    };
    header.addEventListener('focusin', restore);
    window.addEventListener('keydown', release, true);
    window.addEventListener('pointerdown', release, true);
    this.releaseFirstRate = release;
  }

  private priceInputValue(value: number | null | undefined): string {
    return typeof value === 'number' ? String(value) : '';
  }

  private openPriceEditor = (event?: Event): void => {
    const target = this.currentPriceTarget();
    if (
      !target ||
      this.pricingSaving ||
      this.pricingEditOpen ||
      this.priceIssue
    )
      return;
    if (this.redesigned) {
      this.tab = 'pricing';
      this.showActivity();
      replaceListFilters({ tab: 'pricing', pricing: 'edit' });
    }
    this.priceTarget = target;
    this.pricingFetching = false;
    this.resetPriceDraft(this.pricing?.price);
    this.pricingError = null;
    this.pricingNotice = null;
    this.pricingEditOpen = true;
    const trigger = (event?.currentTarget as Element | null) ?? null;
    void this.focusFirstRate(trigger, target);
  };

  /**
   * Close the current price form without writing anything. While a save is in
   * flight the write may already be accepted, so the form stays until it
   * settles rather than suggesting the change was taken back.
   */
  private closePriceEditor = () => {
    if (this.pricingSaving) return;
    const hadFocus = this.priceFormHasFocus();
    if (this.redesigned) replaceListFilters({ pricing: null });
    this.discardPriceEditor();
    if (hadFocus) void this.returnPriceFocus();
  };

  private onPriceFormKeydown = (event: KeyboardEvent) => {
    if (event.key !== 'Escape' || event.defaultPrevented) return;
    event.stopPropagation();
    this.closePriceEditor();
  };

  /** Whether keyboard focus is inside the open price form. */
  private priceFormHasFocus(): boolean {
    const form = this.renderRoot.querySelector('[data-testid=price-form]');
    let active: Element | null = this.shadowRoot?.activeElement ?? null;
    if (!form || !active) return false;
    while (active && !form.contains(active)) {
      const root: Node = active.getRootNode();
      const host: Element | null =
        root instanceof ShadowRoot ? root.host : null;
      if (!host || host === this) return false;
      active = host;
    }
    return !!active;
  }

  /**
   * The form that held focus is gone. Hand focus to the Edit price button
   * that reopens it, unless the person has since put focus somewhere else.
   */
  private async returnPriceFocus(): Promise<void> {
    await this.updateComplete;
    const edit = this.renderRoot.querySelector<
      HTMLElement & { updateComplete?: Promise<unknown>; disabled?: boolean }
    >('[data-testid=edit-price]');
    if (!edit) return;
    await edit.updateComplete;
    const active = document.activeElement;
    const lost =
      !active ||
      active === document.body ||
      (active === this && !this.shadowRoot?.activeElement);
    if (lost && edit.isConnected && !edit.disabled && !this.pricingEditOpen)
      edit.focus();
  }

  private setPriceField(field: PriceField, value: string): void {
    this.priceDraft = { ...this.priceDraft, [field]: value };
  }

  /**
   * Read one typed price. Empty means "say nothing about this", which is not
   * the same as zero, so it comes back as null.
   */
  private parsePrice(value: string): number | null | undefined {
    const text = value.trim();
    if (!text) {
      return null;
    }
    const parsed = Number(text);
    if (!Number.isFinite(parsed) || parsed < 0) {
      return undefined;
    }
    return parsed;
  }

  /** Ask the provider what it charges. The answer fills the form, unsaved. */
  private async fetchProviderPrice(): Promise<void> {
    if (
      this.pricingFetching ||
      this.pricingSaving ||
      !this.pricing?.fetch_supported ||
      this.priceIssue
    )
      return;
    const target = this.priceTarget ?? this.currentPriceTarget();
    if (!target) return;
    this.priceTarget = target;
    if (!this.activePriceTarget(target)) return;
    const draft = this.priceDraft;
    this.pricingFetching = true;
    this.pricingError = null;
    this.pricingNotice = null;
    try {
      const quote: AIModelPriceQuote = await fetchAIModelPricingFromProvider(
        target.id
      );
      if (!this.activePriceTarget(target)) return;
      if (!sameModelId(quote?.ai_model_id, target.id)) {
        this.pricingError =
          'Could not confirm the provider price for this model.';
        return;
      }
      const label =
        this.pricing?.fetch_provider_label ||
        quote.provider_name ||
        'the provider';
      if (this.pricingEditOpen && this.priceDraft !== draft) {
        // The person typed while the provider answered. Their numbers win.
        this.pricingNotice = `${label} lists ${quote.model_key}. Your changes were kept.`;
        return;
      }
      if (!this.pricingEditOpen) {
        this.resetPriceDraft(this.pricing?.price);
        this.pricingEditOpen = true;
      }
      this.priceDraft = {
        ...this.priceDraft,
        input: this.priceInputValue(quote.price.input_per_1m),
        output: this.priceInputValue(quote.price.output_per_1m),
        cachedInput: this.priceInputValue(quote.price.cached_input_per_1m),
        request: this.priceInputValue(quote.price.request_price),
      };
      this.pricingNotice = `${label} lists ${quote.model_key}. Check the numbers and save to use them.`;
    } catch (error) {
      if (!this.activePriceTarget(target)) return;
      this.pricingError =
        error instanceof Error
          ? error.message
          : 'Could not read a price from the provider.';
    } finally {
      if (this.priceTarget === target) {
        this.pricingFetching = false;
        if (!this.pricingEditOpen) this.priceTarget = null;
      }
    }
  }

  /**
   * Save the form as an account price override. An override already in force
   * is updated in place; anything else creates one, so history is not rewritten
   * by accident.
   */
  private async savePrice(
    target: PriceTarget | null = this.priceTarget
  ): Promise<void> {
    if (
      !target ||
      !this.pricingEditOpen ||
      !this.activePriceTarget(target) ||
      this.pricingSaving ||
      this.pricingFetching ||
      this.priceIssue
    )
      return;
    const input = this.parsePrice(this.priceDraft.input);
    const output = this.parsePrice(this.priceDraft.output);
    const cached = this.parsePrice(this.priceDraft.cachedInput);
    const request = this.parsePrice(this.priceDraft.request);
    if (
      input === undefined ||
      output === undefined ||
      cached === undefined ||
      request === undefined
    ) {
      this.pricingError = 'Prices must be zero or more.';
      return;
    }
    if (input === null && output === null && request === null) {
      this.pricingError =
        'Enter at least an input price, an output price or a price per request.';
      return;
    }
    const effectiveFrom = this.priceDraft.effectiveFrom.trim();
    if (!effectiveFrom) {
      this.pricingError = 'Pick the date this price starts.';
      return;
    }
    const effectiveDate = new Date(`${effectiveFrom}T00:00:00`);
    if (Number.isNaN(effectiveDate.getTime())) {
      this.pricingError = 'That is not a date Preloop can read.';
      return;
    }
    const modelAlias = target.alias;
    if (!modelAlias) {
      this.pricingError = 'This model has no gateway alias to price.';
      return;
    }

    const perThousand = (value: number | null): number | null =>
      value === null ? null : value / PER_1K_TO_PER_1M;

    this.pricingSaving = true;
    this.pricingError = null;
    try {
      const payload = {
        ai_model_id: target.id,
        provider_name: target.provider,
        model_alias: modelAlias,
        currency: target.currency,
        input_price_per_1k: perThousand(input),
        output_price_per_1k: perThousand(output),
        cache_read_input_price_per_1k: perThousand(cached),
        cache_creation_input_price_per_1k: null,
        price_per_1k: null,
        request_price: request,
        discount_percent: null,
        prepaid_token_balance: null,
        prepaid_credit_balance_usd: null,
        effective_from: effectiveDate.toISOString(),
        effective_until: null,
        is_active: true,
        notes: null,
      };
      const saved = target.overrideId
        ? await updateModelPriceOverride(target.overrideId, payload)
        : await createModelPriceOverride(payload);
      // Invalidating this cache aborts its pending reads, which may now
      // belong to the next model on a reused view.
      if (!this.activePriceTarget(target)) return;
      this.invalidate();
      if (
        !sameModelId(saved?.ai_model_id, target.id) ||
        saved.model_alias !== target.alias ||
        (target.cache &&
          saved.account_id &&
          saved.account_id !== target.cache.scope.account) ||
        (target.overrideId && saved.id !== target.overrideId)
      ) {
        this.discardPriceEditor();
        this.pricingError =
          'Could not confirm the saved price for this model. Refresh to check the price in force.';
        return;
      }
      this.historyVersion++;
      if (this.redesigned) replaceListFilters({ pricing: null });
      const hadFocus = this.priceFormHasFocus();
      this.releaseFirstRate?.();
      this.pricingEditOpen = false;
      if (hadFocus) void this.returnPriceFocus();
      this.pricingNotice = this.redesigned
        ? 'Price saved. Effective ' +
          this.formatDateTime(effectiveDate.toISOString()) +
          '.'
        : 'Price saved. New requests are costed with it.';
      // Only offer a backfill when the new price already covers some past
      // window. A future effective_from would make start_date > end_date.
      this.repriceSince =
        effectiveDate.getTime() <= Date.now()
          ? effectiveDate.toISOString()
          : null;
      this.repriceNotice = null;
      this.repriceError = null;
      await this.loadPricing();
      if (!this.activePriceTarget(target) || this.priceIssue) return;
      const handoff = this.spendHandoff(this.repriceSince, modelAlias);
      if (handoff) Router.go(handoff);
    } catch (error) {
      if (!this.activePriceTarget(target)) return;
      this.pricingError =
        error instanceof Error ? error.message : 'Failed to save the price.';
    } finally {
      if (this.priceTarget === target) {
        this.pricingSaving = false;
        if (!this.pricingEditOpen) this.priceTarget = null;
      }
    }
  }

  /** What the override in force charges, in one line, for the confirm text. */
  private describeOverrideRates(): string {
    const price = this.pricing?.price;
    const parts: string[] = [];
    if (typeof price?.input_per_1m === 'number') {
      parts.push(`input ${formatUsd(price.input_per_1m)} per 1M`);
    }
    if (typeof price?.output_per_1m === 'number') {
      parts.push(`output ${formatUsd(price.output_per_1m)} per 1M`);
    }
    if (typeof price?.cached_input_per_1m === 'number') {
      parts.push(`cached input ${formatUsd(price.cached_input_per_1m)} per 1M`);
    }
    if (typeof price?.blended_per_1m === 'number') {
      parts.push(`blended ${formatUsd(price.blended_per_1m)} per 1M`);
    }
    if (typeof price?.request_price === 'number') {
      parts.push(`${formatUsd(price.request_price)} per request`);
    }
    return parts.length ? parts.join(', ') : 'no rates';
  }

  /**
   * Where a post-removal reprice would have to start, or null when there is
   * nothing to reprice. Usage recorded under the override starts at its
   * effective date; when that is unknown the visible window is the honest
   * bound. A model with no requests in the window gets no offer.
   */
  private repriceWindowStart(effectiveFrom: string | null): string | null {
    if (!(this.summary?.total_requests || 0)) {
      return null;
    }
    const candidate =
      effectiveFrom && parseUTCDate(effectiveFrom).getTime() <= Date.now()
        ? effectiveFrom
        : (this.summary?.period_start ?? null);
    if (!candidate) {
      return null;
    }
    const time = parseUTCDate(candidate).getTime();
    if (!Number.isFinite(time) || time > Date.now()) {
      return null;
    }
    return new Date(time).toISOString();
  }

  /**
   * Drop the account override so this model is costed from the catalog again,
   * or not at all. Only the override goes: recorded usage keeps the cost it
   * was given, which the notice says and the reprice offer can undo.
   */
  private async removeOverride(): Promise<void> {
    if (!this.canEditPrice) return;
    const overrideId = this.pricing?.override_id;
    if (!overrideId || this.overrideRemoving) {
      return;
    }
    const removedFrom = this.pricing?.effective_from ?? null;
    this.overrideRemoving = true;
    this.pricingError = null;
    this.pricingNotice = null;
    try {
      await deleteModelPriceOverride(overrideId);
      this.invalidate();
      this.historyVersion++;
      this.overrideRemoveOpen = false;
      await this.loadPricing();
      const since = this.repriceWindowStart(removedFrom);
      this.repriceSince = since;
      this.repriceNotice = null;
      this.repriceError = null;
      this.pricingNotice = since
        ? 'Override removed. Rows recorded under it keep the old cost until they are repriced.'
        : 'Override removed. New requests are costed from the provider catalog.';
    } catch (error) {
      // Nothing was removed: the card still shows the override, and says why.
      this.pricingError =
        error instanceof Error
          ? error.message
          : 'Failed to remove the price override.';
    } finally {
      this.overrideRemoving = false;
    }
  }

  private renderRemoveOverrideDialog() {
    const pricing = this.pricing;
    // Rendered only while it is being asked: the card already carries the
    // model's own delete dialog, and one confirm at a time is enough.
    if (!this.overrideRemoveOpen) {
      return '';
    }
    return html`
      <sl-dialog
        label="Remove price override"
        data-testid="remove-override-dialog"
        open
        @sl-after-hide=${(event: Event) => {
          if (event.target === event.currentTarget) {
            this.overrideRemoveOpen = false;
          }
        }}
      >
        <div class="meta-line">
          Remove the price override on
          ${pricing?.model_alias || this.model?.name || 'this model'}? It
          charges
          ${this.describeOverrideRates()}${
            pricing?.effective_from
              ? `, effective from ${this.formatDate(pricing.effective_from)}`
              : ''
          }.
          New requests are costed from the provider catalog, or land unpriced
          when the catalog does not list this model. Usage already recorded
          keeps the cost it was given.
        </div>
        <div slot="footer">
          <sl-button
            data-testid="cancel-remove-override"
            @click=${() => (this.overrideRemoveOpen = false)}
            >Cancel</sl-button
          >
          <sl-button
            variant="danger"
            data-testid="confirm-remove-override"
            ?loading=${this.overrideRemoving}
            @click=${() => void this.removeOverride()}
            >Remove override</sl-button
          >
        </div>
      </sl-dialog>
    `;
  }

  /**
   * Recost usage already recorded, from the date the saved price starts.
   *
   * `only_unpriced: false` because the point is retroactive application: a
   * row that was costed with the old price has a cost, and leaving it alone
   * would make the offer a lie.
   */
  private async applyToPastUsage(): Promise<void> {
    const since = this.repriceSince;
    if (!since || this.repricing || this.repricePending) {
      return;
    }
    this.repricing = true;
    this.repriceJobId = null;
    this.repriceError = null;
    this.repriceNotice = null;
    try {
      const result = await repriceCost({
        start_date: since,
        end_date: new Date().toISOString(),
        only_unpriced: false,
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
        const updated = Number(result.rows_updated || 0).toLocaleString();
        const examined = Number(result.rows_examined || 0).toLocaleString();
        this.repriceNotice = `Repriced ${updated} of ${examined} rows since ${this.formatDate(
          since
        )}.`;
        const providerNotice = formatProviderLookupSummary(
          result.provider_lookup
        );
        if (providerNotice) this.repriceNotice += ` ${providerNotice}`;
      }
    } catch (error) {
      this.repriceError =
        error instanceof Error ? error.message : 'Failed to reprice usage.';
    } finally {
      this.repricing = false;
    }
  }

  private renderRepriceOffer() {
    if (!this.repriceSince || !this.canEditPrice) {
      return '';
    }
    const since = this.formatDate(this.repriceSince);
    return html`
      <div class="reprice-offer" data-testid="reprice-offer">
        <div class="meta-line">
          Repricing recosts every gateway row since ${since} against current
          prices, not this model alone.
        </div>
        <sl-button
          size="small"
          data-testid="apply-past-usage"
          ?loading=${this.repricing}
          ?disabled=${this.repricePending}
          @click=${() => void this.applyToPastUsage()}
          >Apply to past usage since ${since}</sl-button
        >
        ${
          this.repriceJobId
            ? html`<reprice-job-status
                .jobId=${this.repriceJobId}
                @reprice-paused=${() => {
                  this.repricePending = false;
                }}
                @reprice-complete=${() => {
                  this.repricePending = false;
                }}
              ></reprice-job-status>`
            : ''
        }
        ${
          this.repriceNotice
            ? html`<div
                class="price-notice"
                role="status"
                data-testid="reprice-result"
              >
                ${this.repriceNotice}
              </div>`
            : ''
        }
        ${
          this.repriceError
            ? html`<div class="price-error" role="alert">
                ${this.repriceError}
              </div>`
            : ''
        }
      </div>
    `;
  }

  private formatPercent(numerator: number, denominator: number): string {
    if (denominator === 0) {
      return '0.0%';
    }
    return `${((numerator / denominator) * 100).toFixed(1)}%`;
  }

  private formatDateLabel(value: string): string {
    return new Intl.DateTimeFormat(undefined, {
      month: 'short',
      day: 'numeric',
    }).format(parseUTCDate(value));
  }

  private formatDate(value: string | null | undefined): string {
    if (!value) {
      return 'Unknown';
    }
    return new Intl.DateTimeFormat(undefined, {
      month: 'short',
      day: 'numeric',
      year: 'numeric',
    }).format(parseUTCDate(value));
  }

  private formatDateTime(value: string | null | undefined): string {
    if (!value) {
      return 'Unknown';
    }
    return new Intl.DateTimeFormat(undefined, {
      month: 'short',
      day: 'numeric',
      year: 'numeric',
      hour: 'numeric',
      minute: '2-digit',
    }).format(parseUTCDate(value));
  }

  private getSourceLabel(sourceType: string | null | undefined): string {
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

  private getSessionDisplayName(session: RuntimeSessionSummary): string {
    return (
      session.runtime_principal_name ??
      session.flow_name ??
      session.session_reference ??
      `${this.getSourceLabel(session.session_source_type)} ${session.session_source_id}`
    );
  }

  private getGatewayConfig(): {
    enabled?: boolean;
    model_alias?: string;
    url?: string;
  } | null {
    const gateway = this.model?.meta_data?.gateway;
    return gateway && typeof gateway === 'object'
      ? (gateway as { enabled?: boolean; model_alias?: string; url?: string })
      : null;
  }

  private get gatewayModelAlias(): string {
    if (this.model?.model_kind && this.model.model_kind !== 'llm') {
      return '';
    }
    const gatewayAlias = this.getGatewayConfig()?.model_alias?.trim();
    if (gatewayAlias) {
      return gatewayAlias;
    }
    if (!this.model) {
      return '';
    }
    return `${String(this.model.provider_name || '').toLowerCase()}/${this.model.model_identifier}`;
  }

  private get gatewayEnabled(): boolean {
    return Boolean(this.getGatewayConfig()?.enabled);
  }

  private openEditModal = () => {
    if (
      this.model?.is_built_in ||
      !this.editPermissions.allows('edit_ai_models')
    )
      return;
    if (!this.model) {
      return;
    }
    this.isEditModalOpen = true;
  };

  private closeEditModal = () => {
    this.isEditModalOpen = false;
  };

  private async handleModelUpdated() {
    this.invalidate();
    this.closeEditModal();
    await this.loadData({ preserveLoadingState: true });
  }

  private openDeleteConfirm = () => {
    if (this.model?.is_built_in) return;
    if (!this.model) {
      return;
    }
    this.deleteRefusal = null;
    this.isDeleteConfirmOpen = true;
  };

  private async confirmDelete() {
    if (
      this.model?.is_built_in ||
      !this.editPermissions.allows('delete_ai_models')
    )
      return;
    if (!this.model) {
      return;
    }
    try {
      // The server decides what blocks: the first click never forces, and
      // only a confirmation made after its refusal does.
      await deleteAIModel(this.model.id, {
        force: Boolean(this.deleteRefusal),
      });
      this.isDeleteConfirmOpen = false;
      this.deleteRefusal = null;
      this.invalidate();
      Router.go(consoleHref('/console/ai-models'));
    } catch (error) {
      if (error instanceof ModelInUseError && !this.deleteRefusal) {
        this.deleteRefusal = error;
        this.requestUpdate();
        return;
      }
      this.isDeleteConfirmOpen = false;
      this.deleteRefusal = null;
      this.error =
        error instanceof Error ? error.message : 'Failed to delete model';
    }
  }

  private async enableGatewayRouting() {
    if (
      this.model?.is_built_in ||
      !this.editPermissions.allows('edit_ai_models')
    )
      return;
    if (!this.model?.id || !this.model.has_api_key) {
      this.validationError =
        'Add upstream API credentials on this model before enabling gateway routing.';
      return;
    }
    this.gatewayEnableInFlight = true;
    this.validationError = null;
    try {
      const meta: Record<string, unknown> = {
        ...(this.model.meta_data && typeof this.model.meta_data === 'object'
          ? this.model.meta_data
          : {}),
      };
      // Keep whatever the gateway block already carries. `url` in particular
      // is written by `preloop agents onboard` and is the only thing that
      // tells a private or self-hosted runtime where the gateway lives;
      // replacing the block wholesale used to drop it and route the model at
      // whatever default the server guessed.
      const previousGateway =
        meta.gateway &&
        typeof meta.gateway === 'object' &&
        !Array.isArray(meta.gateway)
          ? (meta.gateway as Record<string, unknown>)
          : {};
      meta.gateway = {
        ...previousGateway,
        enabled: true,
        provider_adapter: 'preloop',
        model_alias: gatewayAliasForModel(this.model),
      };
      this.model = await updateAIModel(this.model.id, { meta_data: meta });
      await this.loadData({ preserveLoadingState: true });
    } catch (error) {
      this.validationError =
        error instanceof Error
          ? error.message
          : 'Failed to enable gateway routing';
    } finally {
      this.gatewayEnableInFlight = false;
    }
  }

  private get managedAgentDisplayName(): string | null {
    const value = this.model?.meta_data?.managed_agent_display_name;
    return typeof value === 'string' && value.trim() ? value.trim() : null;
  }

  private get managedAgentId(): string | null {
    const value = this.model?.meta_data?.managed_agent_id;
    return typeof value === 'string' && value.trim() ? value.trim() : null;
  }

  private get managedAgentRuntimePrincipalId(): string | null {
    const value = this.model?.meta_data?.managed_agent_runtime_principal_id;
    return typeof value === 'string' && value.trim() ? value.trim() : null;
  }

  private async runValidationPrompt() {
    if (
      !this.gatewayEnabled ||
      !this.gatewayModelAlias ||
      !this.validationPrompt.trim()
    ) {
      this.validationError =
        'This model is not gateway-enabled or the prompt is empty.';
      return;
    }

    this.validationInFlight = true;
    this.validationError = null;
    this.validationResponse = '';

    try {
      const response = await fetchWithAuth('/openai/v1/responses', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          model: this.gatewayModelAlias,
          input: this.validationPrompt.trim(),
        }),
      });
      const responseData = await response.json().catch(() => ({}));
      if (!response.ok) {
        throw new Error(
          extractErrorMessage(responseData, 'Failed to run model request')
        );
      }
      const outputText = Array.isArray(responseData?.output)
        ? responseData.output
            .flatMap((item: any) =>
              Array.isArray(item?.content)
                ? item.content
                    .map((contentItem: any) =>
                      typeof contentItem?.text === 'string'
                        ? contentItem.text
                        : null
                    )
                    .filter(Boolean)
                : []
            )
            .join('\n')
        : '';
      this.validationResponse =
        outputText ||
        responseData?.output_text ||
        JSON.stringify(responseData, null, 2);
      await this.loadData({ preserveLoadingState: true });
    } catch (error) {
      this.validationError =
        error instanceof Error ? error.message : 'Failed to run model request';
    } finally {
      this.validationInFlight = false;
    }
  }

  private renderStat(
    label: string,
    value: string | ReturnType<typeof html>,
    detail: string
  ) {
    return html`
      <div class="stat-item">
        <div class="stat-label">${label}</div>
        <div class="stat-value">${value}</div>
        <div class="stat-detail">${detail}</div>
      </div>
    `;
  }

  /**
   * The window the usage numbers cover, for the card header. "Sep 5, 2026,
   * 11:59 PM" was rendered as a fourth big number labelled "Tracked Period";
   * a period is context for the other three, not a stat of its own.
   */
  private get trackedPeriodLabel(): string | null {
    if (!this.summary) {
      return null;
    }
    const start = parseUTCDate(this.summary.period_start);
    const end = parseUTCDate(this.summary.period_end);
    if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime())) {
      return null;
    }
    const days = Math.max(
      1,
      Math.round((end.getTime() - start.getTime()) / (24 * 60 * 60 * 1000))
    );
    return `${days} days · ${this.formatDate(this.summary.period_start)} to ${this.formatDate(this.summary.period_end)}`;
  }

  private usageAmount(day?: UsageDay): string | ReturnType<typeof html> {
    const amount = this.detailSpend?.get(day ?? this)?.amount;
    if (this.detailSpend?.withheld) return 'Withheld';
    const zero = this.detailSpend?.zero(day ?? this);
    if (zero) return zero;
    return amount == null
      ? 'Unknown'
      : html`<span title=${formatUsdExact(amount)}>${formatUsd(amount)}</span>`;
  }

  private renderDailyUsage(days: UsageDay[]) {
    if (days.length === 0) {
      return html`
        <div class="empty-state">
          <sl-icon name="bar-chart"></sl-icon>
          <div>No model activity was recorded for the selected period.</div>
        </div>
      `;
    }

    const maxRequests = Math.max(...days.map((day) => day.request_count), 1);

    return html`
      <div class="daily-list">
        ${days.map(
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
                ${this.redesigned ? this.usageAmount(day) : renderModelSpend(day.estimated_cost, this.spendWithheld)}
              </div>
            </div>
          `
        )}
      </div>
    `;
  }

  private renderSessions() {
    if (!this.sessions || this.sessions.items.length === 0) {
      return html`
        <div class="empty-state">
          <sl-icon name="collection"></sl-icon>
          <div>No runtime sessions used this model in the selected period.</div>
        </div>
      `;
    }

    return html`
      <div class="session-list">
        ${this.sessions.items.map(
          (session) => html`
            <div class="session-row">
              <div class="session-primary">
                <div class="session-title">
                  <a
                    class="session-link"
                    href=${consoleHref(`/console/runtime-sessions?sessionId=${session.id}`)}
                  >
                    ${this.getSessionDisplayName(session)}
                  </a>
                </div>
                <div class="session-meta">
                  ${this.getSourceLabel(session.session_source_type)}
                  ${
                    session.session_reference
                      ? html` · Session
                          <code>${session.session_reference}</code>`
                      : ''
                  }
                </div>
                ${
                  session.flow_execution_id
                    ? html`
                        <div class="session-meta">
                          Flow execution
                          <a
                            class="session-link"
                            href=${consoleHref(`/console/flows/executions/${session.flow_execution_id}`)}
                          >
                            ${session.flow_execution_id}
                          </a>
                        </div>
                      `
                    : ''
                }
              </div>
              <div class="cell-numeric">
                ${this.formatNumber(session.total_requests)}
              </div>
              <div class="cell-numeric">
                ${this.formatNumber(session.token_usage.total_tokens)}
              </div>
              <div class="cell-numeric">
                ${this.sessionCosts.figure(session, { cost_withheld: this.spendWithheld })}
              </div>
              <div>
                ${this.formatDateTime(
                  session.last_request_at || session.last_activity_at
                )}
              </div>
            </div>
          `
        )}
      </div>
    `;
  }

  private renderInteraction(
    item: AIModelGatewayUsageSearchResponse['items'][number]
  ) {
    return html`
      <div class="interaction-row">
        <div class="interaction-header">
          <div>
            <div class="interaction-title">${item.method} ${item.endpoint}</div>
            <div class="interaction-meta">
              ${this.formatDateTime(item.timestamp)}
              ${
                item.session_reference
                  ? html` · Session <code>${item.session_reference}</code>`
                  : ''
              }
              ${
                item.runtime_session_id
                  ? html`
                      ·
                      <a
                        class="session-link"
                        href=${consoleHref(`/console/runtime-sessions?sessionId=${item.runtime_session_id}`)}
                      >
                        Open runtime session
                      </a>
                    `
                  : ''
              }
            </div>
          </div>
          <sl-badge
            class="chip"
            pill
            variant=${item.outcome === 'error' ? 'danger' : 'success'}
          >
            ${item.outcome}
          </sl-badge>
        </div>
        <div class="interaction-excerpt">${item.excerpt}</div>
        <div class="interaction-meta">
          ${this.formatNumber(item.token_usage.total_tokens)} tokens ·
          ${renderModelSpend(item.estimated_cost, this.spendWithheld)}
          ${item.flow_name ? html` · ${item.flow_name}` : ''}
          ${
            item.runtime_principal_name
              ? html` · Principal ${item.runtime_principal_name}`
              : ''
          }
        </div>
      </div>
    `;
  }

  private renderInteractions() {
    if (this.interactionsLoading && !this.interactions)
      return html`<p role="status">Loading captured interactions…</p>`;
    if (this.interactionsError) {
      return html`
        <div class="empty-state" role="alert">
          <sl-icon name="exclamation-triangle"></sl-icon>
          <div>${this.interactionsError}</div>
        </div>
      `;
    }

    if (!this.interactions || this.interactions.items.length === 0) {
      return html`
        <div class="empty-state">
          <sl-icon name="search"></sl-icon>
          <div>
            ${
              this.interactionQuery.trim()
                ? 'No captured interactions matched this model search.'
                : 'No captured interactions are available for this model yet.'
            }
          </div>
        </div>
      `;
    }

    return html`
      <div class="interaction-list">
        ${this.interactions.items.map((item) => this.renderInteraction(item))}
      </div>
    `;
  }

  /**
   * The failure line the Models page and the inbox also show, with the same
   * three answers behind the same call, so acknowledging a model here quiets
   * it everywhere. A model with no failures in the window says nothing.
   */
  private renderAttentionLine() {
    let state = this.attentionState;
    let count = state.failuresSinceMarker;
    if (this.redesigned) {
      const marker =
        this.summary &&
        failureMarker(this.summary.ai_model_id, this.selectedRange, state);
      count =
        marker && this.usageMarker?.key === marker.key
          ? this.usageMarker.count
          : null;
      state = withFailuresSinceMarker(state, count);
    }
    const unpriced = this.unpricedState;
    if (state.status === 'quiet' && unpriced.status === 'quiet') {
      return null;
    }
    // One badge for both facts: the page reads Healthy only when every open
    // claim about this model has been answered, and, as on the Models list,
    // not while the window's failures stay at or above the threshold (#1956).
    const flagged =
      state.status === 'failing' || unpriced.status === 'unpriced';
    const label = modelHealthLabel({
      needsAttention: flagged,
      totalRequests: this.summary?.total_requests,
      failedRequests: this.summary?.failed_requests,
    });
    const title = [
      modelFailureShareText(
        this.summary?.failed_requests,
        this.summary?.total_requests,
        this.rangeShortLabel()
      ),
      state.status === 'marked' ? state.markerLabel : '',
      unpriced.status === 'marked' ? unpriced.markerLabel : '',
    ]
      .filter(Boolean)
      .join(' · ');
    return html`
      <div class="badge-row" data-testid="model-attention">
        <sl-badge
          class="status-chip"
          pill
          variant=${modelHealthVariant(label)}
          title=${flagged ? '' : title}
        >
          ${label}
        </sl-badge>
        ${
          count
            ? html`<span class="meta-line" data-testid="since-marker">
                ${this.formatNumber(count)} failed
                ${markerSinceLabel(state.dismissal?.reason)}
              </span>`
            : null
        }
        ${this.renderDismiss(state, unpriced)}
      </div>
      ${this.renderUnpricedLine(unpriced)}
      ${
        state.reasonText
          ? html`<div class="meta-line" data-testid="credentials-error-message">
              ${state.reasonText}
            </div>`
          : null
      }
      ${
        state.remediationText
          ? html`<div class="meta-line" data-testid="credentials-remediation">
              ${state.remediationText}
            </div>`
          : null
      }
      ${
        this.dismissError
          ? html`<div class="meta-line" data-testid="dismiss-error">
              ${this.dismissError}
            </div>`
          : null
      }
    `;
  }

  /**
   * What this model's requests cost nobody knows, and what ends the question
   * for good: a price, then "Apply to past usage" to reprice the window.
   */
  private renderUnpricedLine(unpriced: UnpricedAttentionState) {
    if (unpriced.status === 'quiet') {
      return null;
    }
    if (unpriced.status === 'marked') {
      return html`
        <div class="meta-line" data-testid="unpriced-marker">
          ${unpriced.markerLabel} · ${UNPRICED_MODEL_FIX_HINT}
          ${this.renderRestoreUnpriced(unpriced)}
        </div>
      `;
    }
    return html`
      <div class="meta-line" data-testid="unpriced-attention">
        No price is in force for this model, so
        ${this.formatNumber(unpriced.unpricedRequests)} requests in this window
        carry no cost. ${UNPRICED_MODEL_FIX_HINT}
      </div>
    `;
  }

  private renderRestoreUnpriced(unpriced: UnpricedAttentionState) {
    if (!this.dismissalsSupported || !unpriced.restorable) {
      return null;
    }
    return html`
      <sl-button
        size="small"
        variant="text"
        data-testid="restore-unpriced"
        ?loading=${this.dismissBusy}
        @click=${() => void this.restoreUnpriced(unpriced)}
        >Restore</sl-button
      >
    `;
  }

  /**
   * The same answers as the Models page, written under the same ids: a
   * failure and a missing price are separate claims, so a page that is both
   * failing and unpriced offers both and needs both to read Healthy.
   */
  private renderDismiss(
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
      <sl-dropdown hoist>
        <sl-button
          slot="trigger"
          size="small"
          caret
          data-testid="dismiss-model"
          ?loading=${this.dismissBusy}
          >Dismiss</sl-button
        >
        <sl-menu
          @sl-select=${(event: CustomEvent<{ item: { value: string } }>) =>
            void this.onDismissSelect(state, unpriced, event.detail.item.value)}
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
    `;
  }

  /** One menu, two markers: the value says which claim is being made. */
  private async onDismissSelect(
    state: ModelAttentionState,
    unpriced: UnpricedAttentionState,
    value: string
  ): Promise<void> {
    if (value.startsWith('unpriced-')) {
      await this.dismissUnpriced(
        unpriced,
        value.slice('unpriced-'.length) as UnpricedDismissReason
      );
      return;
    }
    await this.dismissModel(state, value as 'expected' | 'snoozed' | 'fixed');
  }

  private async dismissModel(
    state: ModelAttentionState,
    reason: 'expected' | 'snoozed' | 'fixed'
  ): Promise<void> {
    this.dismissBusy = true;
    this.dismissError = null;
    try {
      await dismissAttentionItem(state.itemId, {
        fingerprint: state.fingerprint,
        reason,
        snooze_days: reason === 'snoozed' ? 7 : undefined,
      });
      await this.loadData({ preserveLoadingState: true });
    } catch {
      this.dismissError = 'Could not dismiss this model. Try again.';
    } finally {
      this.dismissBusy = false;
    }
  }

  /**
   * "This model has no price on purpose." The fingerprint carries no
   * timestamp, so another unpriced request does not undo the statement.
   */
  private async dismissUnpriced(
    unpriced: UnpricedAttentionState,
    reason: UnpricedDismissReason
  ): Promise<void> {
    this.dismissBusy = true;
    this.dismissError = null;
    try {
      await dismissAttentionItem(unpriced.itemId, {
        fingerprint: unpriced.fingerprint,
        reason,
        snooze_days: reason === 'snoozed' ? 7 : undefined,
      });
      await this.loadData({ preserveLoadingState: true });
    } catch {
      this.dismissError =
        'Could not mark those unpriced requests expected. Try again.';
    } finally {
      this.dismissBusy = false;
    }
  }

  /** Undo the statement: the model is counted and flagged again. */
  private async restoreUnpriced(
    unpriced: UnpricedAttentionState
  ): Promise<void> {
    this.dismissBusy = true;
    this.dismissError = null;
    try {
      await restoreAttentionItem(unpriced.itemId);
      await this.loadData({ preserveLoadingState: true });
    } catch {
      this.dismissError = 'Could not restore this model. Try again.';
    } finally {
      this.dismissBusy = false;
    }
  }

  private renderUsageAndSessions() {
    if (
      this.summary?.total_requests === 0 &&
      this.sessions?.items.length === 0 &&
      !this.sessionsError
    ) {
      const allTime = this.selectedRange === 'all';
      return html`<sl-card>
        <div class="model-heading">
          <span role="status"
            >${this.updating ? 'Updating usage and sessions…' : allTime ? 'No requests or sessions recorded for this model.' : 'No requests or sessions in this range.'}</span
          >
          ${allTime ? nothing : html`<sl-button size="small" ?disabled=${this.updating} @click=${() => this.changeRange('all')}>Show all time</sl-button>`}
        </div>
        ${this.renderAttentionLine()}
      </sl-card>`;
    }
    return html`
      <sl-card>
        <div slot="header" class="model-heading">
          <div class="model-title">Usage summary</div>
          ${
            this.trackedPeriodLabel
              ? html`<div class="meta-line">${this.trackedPeriodLabel}</div>`
              : ''
          }
        </div>
        ${this.renderSummarySection()}
      </sl-card>

      <sl-card>
        <div slot="header" class="model-title">Session observer</div>
        <div class="meta-line" style="margin-bottom: 0.75rem;">
          Recent sessions, replay, cost breakdown, and optimization suggestions
          scoped to this model.
        </div>
        ${
          this.sessionsLoading && !this.sessions
            ? html`<p role="status">Loading model sessions…</p>`
            : this.sessionsError
              ? html`<p role="alert">${this.sessionsError}</p>`
              : html` <preloop-session-observer
                  scope="ai_model"
                  .scopeId=${this.modelId}
                  .hideCost=${this.spendWithheld || !this.sessionCosts.allowed}
                  .sessions=${this.sessions?.items || []}
                  layout="embedded"
                  .autoSelect=${false}
                  defaultReplayMode="timeline"
                  .features=${{
                    summaries: true,
                    auditLinks: true,
                  }}
                ></preloop-session-observer>`
        }
      </sl-card>
    `;
  }

  private renderSummarySection() {
    if (this.summaryLoading && !this.summary)
      return html`<p role="status">Loading usage summary…</p>`;
    if (!this.summary) {
      return html`
        <div class="empty-state">
          <sl-icon name="cpu"></sl-icon>
          <div>Model-scoped usage summary is not available yet.</div>
        </div>
      `;
    }

    return html`
      <div class="stack">
        ${this.renderAttentionLine()}
        <!-- A hairline strip, not four filled boxes inside a card
             (DESIGN.md "Depth limit: two"). The tracked period moved into the
             card header: a date-time is not a stat. -->
        <div class="summary-strip">
          ${this.renderStat(
            'Requests',
            html`<span title=${formatCountExact(this.summary.total_requests)}
              >${this.formatNumber(this.summary.total_requests)}</span
            >`,
            `${this.formatNumber(this.summary.successful_requests)} succeeded, ${this.formatNumber(this.summary.failed_requests)} failed`
          )}
          ${this.renderStat(
            '$ est.',
            this.redesigned
              ? this.usageAmount()
              : renderModelSpend(
                  this.summary.estimated_cost,
                  this.spendWithheld
                ),
            `${this.formatPercent(this.summary.successful_requests, this.summary.total_requests)} success rate`
          )}
          ${this.renderStat(
            'Tokens',
            html`<span
              title=${formatCountExact(this.summary.token_usage.total_tokens)}
              >${this.formatNumber(this.summary.token_usage.total_tokens)}</span
            >`,
            `${this.formatNumber(this.summary.token_usage.prompt_tokens)} prompt, ${this.formatNumber(this.summary.token_usage.completion_tokens)} completion`
          )}
        </div>
        <div>
          <div
            class="meta-line"
            style="margin-bottom: var(--sl-spacing-small);"
          >
            Daily requests and spend for this model
          </div>
          ${this.renderDailyUsage(this.summary.requests_by_day)}
        </div>
      </div>
    `;
  }

  /**
   * What this model costs, where that number comes from, and the two ways to
   * change it. Every other page reports spend; this is the only place the
   * price behind it can be read.
   */
  private renderPricingCard() {
    const pricing = this.pricing;
    const price = pricing?.price;
    const source = pricing?.source || 'none';
    const providerLabel =
      pricing?.fetch_provider_label || this.model?.provider_name || 'provider';
    return html`
      <sl-card id="pricing">
        <div slot="header" class="model-heading">
          <div class="model-title">Pricing</div>
          <div class="badge-row">
            <sl-badge
              class="chip"
              pill
              variant=${source === 'none' ? 'warning' : 'neutral'}
            >
              ${PRICING_SOURCE_LABEL[source] || source}
            </sl-badge>
          </div>
        </div>
        ${
          pricing
            ? html`
                <div class="price-grid">
                  ${this.renderPriceCell('Input', price?.input_per_1m)}
                  ${this.renderPriceCell('Output', price?.output_per_1m)}
                  ${this.renderPriceCell(
                    'Cached input',
                    price?.cached_input_per_1m
                  )}
                  ${this.renderPriceCell(
                    'Per request',
                    price?.request_price,
                    true
                  )}
                </div>
                <div class="meta-line">${this.pricingProvenance()}</div>
                <div class="meta-line" data-testid="pricing-history-note">
                  A price applies to new requests. Usage already recorded keeps
                  the cost it was given until it is repriced.
                </div>
              `
            : html`
                <div class="meta-line">
                  Pricing is not available for this model.
                </div>
              `
        }
        ${
          this.pricingNotice
            ? html`<div class="price-notice" role="status">
                ${this.pricingNotice}
              </div>`
            : ''
        }
        ${
          this.pricingError
            ? html`<div class="price-error" role="alert">
                ${this.pricingError}
              </div>`
            : ''
        }
        ${disclose(this.pricingEditOpen, () => this.renderPriceForm())}
        ${this.renderRepriceOffer()}
        <div class="price-actions">
          ${
            this.canEditPrice && !this.pricingEditOpen
              ? html`<sl-button
                  size="small"
                  data-testid="edit-price"
                  @click=${this.openPriceEditor}
                  >Edit price</sl-button
                >`
              : ''
          }
          ${
            // Only a price this account set can be taken back. A catalog price
            // or no price at all has nothing to remove, so nothing is offered.
            this.canEditPrice && source === 'override' && pricing?.override_id
              ? html`<sl-button
                  size="small"
                  data-testid="remove-override"
                  @click=${() => {
                    this.pricingError = null;
                    this.overrideRemoveOpen = true;
                  }}
                  >Remove override</sl-button
                >`
              : ''
          }
          ${
            pricing?.fetch_supported
              ? html`<sl-button
                  size="small"
                  data-testid="fetch-price"
                  ?disabled=${!this.canEditPrice}
                  title=${!this.priceOverridesEnabled ? 'Price overrides are part of Preloop Cloud and Enterprise' : !this.editPermissions.allows('edit_ai_models') ? 'Requires edit_ai_models' : ''}
                  ?loading=${this.pricingFetching}
                  @click=${() => void this.fetchProviderPrice()}
                  >Fetch from provider</sl-button
                >`
              : html`<sl-button
                  size="small"
                  disabled
                  data-testid="fetch-price"
                  title=${`Not offered by ${providerLabel}`}
                  >Not offered by ${providerLabel}</sl-button
                >`
          }
        </div>
        ${
          this.priceOverridesEnabled
            ? ''
            : html`<div class="meta-line">
                Price overrides are part of Preloop Cloud and Enterprise. The
                price above comes from the provider catalog.
              </div>`
        }
        ${this.renderRemoveOverrideDialog()}
      </sl-card>
    `;
  }

  private renderPriceCell(
    label: string,
    value: number | null | undefined,
    perRequest = false
  ) {
    const known = typeof value === 'number';
    return html`
      <div class="price-cell">
        <div class="price-cell-label">${label}</div>
        <div class="price-cell-value ${known ? '' : 'unknown'}">
          ${known ? html`<span title=${formatUsdExact(value as number)}>${formatUsd(value as number)}</span>` : 'Not priced'}
        </div>
        <div class="price-cell-unit">
          ${perRequest ? 'per request' : 'per 1M tokens'}
        </div>
      </div>
    `;
  }

  private pricingProvenance(): string {
    const pricing = this.pricing;
    if (!pricing) {
      return '';
    }
    if (pricing.source === 'none') {
      return 'Nothing prices this model, so its requests are recorded without a cost.';
    }
    const parts: string[] = [];
    if (pricing.source === 'catalog' && pricing.catalog_key) {
      parts.push(`Catalog entry ${pricing.catalog_key}`);
    }
    if (pricing.source === 'override') {
      parts.push('Set by an account price override');
    }
    if (pricing.source === 'model_config') {
      parts.push('Set on the model itself');
    }
    if (pricing.effective_from) {
      parts.push(
        `in force since ${this.formatDateTime(pricing.effective_from)}`
      );
    }
    if (pricing.effective_until) {
      parts.push(`until ${this.formatDateTime(pricing.effective_until)}`);
    }
    return `${parts.join(', ')}.`;
  }

  private renderPriceForm(): ReturnType<typeof html> {
    const target = this.priceTarget;
    const setField =
      (field: PriceField) =>
      (event: Event): void => {
        if (target && this.activePriceTarget(target))
          this.setPriceField(field, (event.target as HTMLInputElement).value);
      };
    return html`
      <div
        class="price-form"
        data-testid="price-form"
        @keydown=${this.onPriceFormKeydown}
      >
        <div class="price-form-grid">
          <sl-input
            label="Input per 1M tokens"
            inputmode="decimal"
            data-testid="price-input"
            value=${this.priceDraft.input}
            @sl-input=${setField('input')}
          ></sl-input>
          <sl-input
            label="Output per 1M tokens"
            inputmode="decimal"
            data-testid="price-output"
            value=${this.priceDraft.output}
            @sl-input=${setField('output')}
          ></sl-input>
          <sl-input
            label="Cached input per 1M tokens"
            inputmode="decimal"
            data-testid="price-cached"
            value=${this.priceDraft.cachedInput}
            @sl-input=${setField('cachedInput')}
          ></sl-input>
          <sl-input
            label="Per request"
            inputmode="decimal"
            data-testid="price-request"
            value=${this.priceDraft.request}
            @sl-input=${setField('request')}
          ></sl-input>
          <sl-input
            type="date"
            label="In force from"
            data-testid="price-effective-from"
            value=${this.priceDraft.effectiveFrom}
            @sl-input=${setField('effectiveFrom')}
          ></sl-input>
        </div>
        <div class="meta-line">
          Leave a field empty to say nothing about it. Empty is not $0.
        </div>
        <div class="price-actions">
          <sl-button
            variant="primary"
            size="small"
            data-testid="save-price"
            ?disabled=${!this.canEditPrice || this.pricingFetching || !!this.priceIssue}
            title=${!this.priceOverridesEnabled ? 'Price overrides are part of Preloop Cloud and Enterprise' : !this.editPermissions.allows('edit_ai_models') ? 'Requires edit_ai_models' : ''}
            ?loading=${this.pricingSaving}
            @click=${() => void this.savePrice(target)}
            >Save price</sl-button
          >
          <sl-button
            size="small"
            data-testid="price-cancel"
            ?disabled=${this.pricingSaving}
            @click=${this.closePriceEditor}
            >Cancel</sl-button
          >
        </div>
      </div>
    `;
  }

  private renderGatewayValidation() {
    const gatewayConfig = this.getGatewayConfig();
    return html`
      <sl-card>
        <div slot="header" class="model-title">Try through the gateway</div>
        <div class="validation-stack">
          <div class="meta-line">
            ${
              this.gatewayEnabled
                ? html`
                    Send a real request through Preloop using
                    <code>${this.gatewayModelAlias}</code>.
                  `
                : 'This model is not currently configured for the Preloop gateway.'
            }
          </div>
          ${
            gatewayConfig?.url
              ? html`
                  <div class="meta-line">
                    Gateway URL: <code>${gatewayConfig.url}</code>
                  </div>
                `
              : ''
          }
          ${
            this.gatewayEnabled
              ? html`
                  <sl-textarea
                    label="Prompt"
                    rows="4"
                    value=${this.validationPrompt}
                    @sl-input=${(event: Event) => {
                      this.validationPrompt = (
                        event.target as HTMLTextAreaElement & { value: string }
                      ).value;
                    }}
                  ></sl-textarea>
                  <div class="validation-toolbar">
                    <sl-button
                      variant="primary"
                      ?loading=${this.validationInFlight}
                      @click=${this.runValidationPrompt}
                    >
                      ${this.redesigned ? 'Send metered request' : 'Send request'}
                    </sl-button>
                  </div>
                `
              : html`
                  <div class="meta-line">
                    ${
                      this.model?.has_api_key && !this.model.is_built_in
                        ? html`
                            ${this.redesigned ? modelAccess(this.gatewayModelAlias, true) : nothing}
                            <sl-tooltip
                              content=${!this.editPermissions.allows('edit_ai_models') ? 'Requires edit_ai_models' : ''}
                              ><sl-button
                                ?disabled=${!this.editPermissions.allows('edit_ai_models')}
                                variant="primary"
                                ?loading=${this.gatewayEnableInFlight}
                                @click=${this.enableGatewayRouting}
                              >
                                Enable Preloop gateway routing
                              </sl-button></sl-tooltip
                            >
                          `
                        : html`
                            Add upstream API credentials
                            <sl-tooltip
                              content=${!this.editPermissions.allows('edit_ai_models') ? 'Requires edit_ai_models' : ''}
                              ><sl-button
                                ?disabled=${!this.editPermissions.allows('edit_ai_models')}
                                variant="text"
                                size="small"
                                @click=${this.openEditModal}
                              >
                                (edit this model)
                              </sl-button></sl-tooltip
                            >
                            before enabling gateway routing.
                          `
                    }
                  </div>
                `
          }
          ${
            this.validationError
              ? html`
                  <sl-alert variant="danger" open>
                    <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
                    ${this.validationError}
                  </sl-alert>
                `
              : null
          }
          ${
            this.validationResponse
              ? html`
                  <div class="validation-output">
                    ${this.validationResponse}
                  </div>
                `
              : null
          }
        </div>
      </sl-card>
    `;
  }

  /**
   * After a price is saved from Spend on the new console, return to the same
   * Spend selection with the Apply to past usage review open. Null when the
   * person did not come from Spend, or the rate only applies from tomorrow.
   */
  private spendHandoff(since: string | null, alias: string): string | null {
    if (!isNewConsole() || !since) return null;
    const back = new URLSearchParams(location.search).get('back');
    if (!back?.startsWith('/console/')) return null;
    const url = new URL(back, location.origin);
    if (
      url.origin !== location.origin ||
      legacyConsolePath(url.pathname) !== '/console/cost/spend'
    )
      return null;
    url.searchParams.set('reprice', since.slice(0, 10));
    url.searchParams.set('reprice_model', alias);
    return consoleHref(url.pathname + url.search + url.hash);
  }

  /** Preserve a permitted return destination, including its filters and anchor. */
  private returnLink(): { href: string; label: string } {
    const target = this.redesigned && returnToCase();
    if (target) {
      const path = legacyConsolePath(new URL(target, location.origin).pathname);
      return {
        href: target,
        label: path === '/console/cost/gateway' ? 'Gateway traffic' : 'Case',
      };
    }
    const back = new URLSearchParams(location.search).get('back');
    if (back?.startsWith('/console/')) {
      const url = new URL(back, location.origin);
      const path = legacyConsolePath(url.pathname);
      if (
        url.origin === location.origin &&
        ['/console/ai-models', '/console/cost/spend'].includes(path)
      )
        return {
          href: consoleHref(url.pathname + url.search + url.hash),
          label:
            url.pathname === '/console/models/providers'
              ? 'Providers'
              : path === '/console/ai-models'
                ? 'Models'
                : 'Spend',
        };
    }
    return { href: consoleHref('/console/ai-models'), label: 'Models' };
  }

  render() {
    if (this.redesigned || this.denied) return this.renderDetail();
    const back = this.returnLink();
    const headerText =
      this.model?.name || (isNewConsole() ? 'Model' : 'AI Model');

    return html`
      <view-header headerText=${headerText} width="extra-wide">
        <div slot="top" style="margin-bottom: var(--sl-spacing-small);">
          <sl-button
            variant="text"
            size="small"
            href=${back.href}
            style="margin-left: -12px;"
          >
            <sl-icon slot="prefix" name="arrow-left"></sl-icon>
            ${'Back to ' + (['Spend', 'Gateway traffic'].includes(back.label) ? back.label : back.label.toLowerCase())}
          </sl-button>
        </div>
        <div
          slot="main-column"
          class="header-actions"
          style="display: flex; flex-wrap: wrap; align-items: center; justify-content: flex-end; gap: var(--sl-spacing-small); min-width: 0;"
        >
          ${
            this.model &&
            sameModelId(this.model.id, this.modelId) &&
            (this.model.account_id || this.model.is_shared)
              ? html` <capability-extension
                  name="resource-access"
                  style="display: contents;"
                  .context=${{
                    kind: 'ai_model',
                    resourceId: this.modelId,
                    sharedFrom: this.model?.is_shared
                      ? this.model?.owner_name
                      : undefined,
                    readOnly:
                      this.model?.read_only ||
                      this.model?.is_shared ||
                      this.model?.is_built_in,
                  }}
                ></capability-extension>`
              : nothing
          }
          <resource-actions
            .collapseOverflow=${false}
            .actions=${[
              {
                id: 'edit',
                label: 'Edit',
                icon: 'pencil',
                onClick: this.openEditModal,
              },
              // Danger outline, last, after a gap: DESIGN.md "Destructive
              // actions". Solid red next to Edit invited the click it should
              // be hardest to make by accident.
              {
                id: 'delete',
                label: 'Delete',
                icon: 'trash',
                variant: 'danger',
                outline: true,
                separated: true,
                onClick: this.openDeleteConfirm,
              },
            ].filter(
              (action) =>
                !this.model?.is_built_in &&
                this.editPermissions.allows(
                  action.id === 'delete' ? 'delete_ai_models' : 'edit_ai_models'
                )
            )}
          ></resource-actions>
        </div>
      </view-header>
      <div class="dashboard extra-wide">
        <div class="main-column">
          <div class="page">
            <div class="toolbar">
              <time-range-select
                ariaLabel="Model usage range"
                .value=${this.selectedRange}
                .options=${DATE_RANGE_OPTIONS}
                @range-change=${this.handleRangeChange}
              ></time-range-select>
              <span class="range-window">${this.rangeWindowLabel()}</span>
              <sl-input
                class="interaction-search"
                label="Search captured interactions"
                placeholder="Search prompts, outputs, or metadata"
                clearable
                .value=${this.interactionQuery}
                @sl-input=${this.handleInteractionQueryChange}
                @sl-clear=${this.handleInteractionQueryChange}
              >
                <sl-icon name="search" slot="prefix"></sl-icon>
              </sl-input>
            </div>

            ${
              this.error
                ? html`
                    <sl-alert variant="danger" open>
                      <sl-icon
                        slot="icon"
                        name="exclamation-triangle"
                      ></sl-icon>
                      ${this.error}
                    </sl-alert>
                  `
                : ''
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
                        <div>Loading AI model observability…</div>
                      </div>
                    </sl-card>
                  `
                : html`
                    <div
                      class="results ${this.updating ? 'is-updating' : ''}"
                      aria-busy=${this.updating ? 'true' : 'false'}
                    >
                      ${this.renderUsageAndSessions()}
                      <!-- The toolbar's search field narrows this list, so
                           the list has to be on the page: before this it was
                           fetched on every load and never rendered. -->
                      <sl-card
                        class="${this.interactionsLoading ? 'is-updating' : ''}"
                        aria-busy=${this.interactionsLoading ? 'true' : 'false'}
                      >
                        <div slot="header" class="model-title">
                          Captured interactions
                        </div>
                        ${this.renderInteractions()}
                      </sl-card>
                    </div>
                  `
            }
            ${this.renderUsedBy()}

            <!-- #1692: usage is why the page is opened, so budgets, pricing
                 and gateway checks sit below it in one Settings section. -->
            <section class="model-settings" data-model-settings>
              <h2 class="section-title">Settings</h2>
              ${this.renderOwnerFlowUse()} ${this.renderStructuredResultHint()}
              <!-- #1692: identifiers and credentials are reference, not the
                   reason to open the page; they sit with the settings. -->
              <sl-card data-model-details>
                <div slot="header" class="model-heading">
                  <!-- This card holds a name, an identifier, an alias,
                     credentials and a managed agent. That is "Details";
                     "Observability" promised telemetry it never carried. -->
                  <div class="model-title">Details</div>
                  <div class="badge-row">
                    ${this.model?.is_built_in ? html`<sl-badge class="chip" variant="neutral" pill>Built-in</sl-badge>` : null}
                    ${
                      this.model?.provider_name
                        ? html`
                            <sl-badge class="tag-chip" variant="neutral">
                              ${this.model.provider_name}
                            </sl-badge>
                          `
                        : ''
                    }
                    ${
                      this.model?.is_default
                        ? html`<sl-badge class="chip" variant="success" pill
                            >Default</sl-badge
                          >`
                        : ''
                    }
                    ${
                      this.model?.model_kind
                        ? html`
                            <sl-badge class="tag-chip" variant="neutral">
                              ${
                                this.model.model_kind === 'stt'
                                  ? 'Speech to text'
                                  : this.model.model_kind === 'tts'
                                    ? 'Text to speech'
                                    : 'Inference'
                              }
                            </sl-badge>
                          `
                        : ''
                    }
                  </div>
                </div>
                ${
                  this.model
                    ? html` ${this.renderMetadata()} `
                    : html`
                        <div class="meta-line">
                          Loading model metadata and observability surfaces.
                        </div>
                      `
                }
                ${this.renderExecutorEligibility()}
              </sl-card>
              <sl-card>
                <div slot="header" class="model-title">Budget Management</div>
                <budget-policy-editor
                  .readOnly=${!this.editPermissions.allows('manage_budgets')}
                  subjectType="ai_model"
                  .subjectId=${this.modelId}
                ></budget-policy-editor>
              </sl-card>
              ${this.renderPricingCard()} ${this.renderGatewayValidation()}
            </section>
          </div>
        </div>
      </div>
      ${this.renderModelDialogs()}
    `;
  }

  private renderPrivateReview() {
    const model = this.model;
    const alias = this.gatewayModelAlias;
    if (
      model?.provider_name !== 'openai-codex' ||
      model.is_shared ||
      model.is_built_in ||
      model.credential_type !== 'oauth_openai_codex' ||
      model.route?.credential_source !== 'account' ||
      model.endpoint_type !== 'direct' ||
      model.runner_id != null ||
      model.api_endpoint !== 'https://chatgpt.com/backend-api/codex' ||
      !this.gatewayEnabled ||
      !alias
    )
      return nothing;

    // Only interpolate a single plain CLI argument in copyable shell text.
    const arg = /^[a-zA-Z0-9][a-zA-Z0-9._:/-]*$/.test(alias) ? alias : 'ALIAS';
    const command = `preloop models private-review-preflight ${arg} --credential-file /absolute/path/to/permission_hook.json`;
    return html`<details data-private-review>
      <summary>Private Review</summary>
      <p>
        Review supplied text without starting Codex. First check the route
        without sending code. Use a managed-agent credential bound to this model
        and replace the example path with its permission file.
      </p>
      <code class="validation-output">${command}</code>
      ${arg !== alias ? html`<p>Replace ALIAS with the gateway alias as one quoted argument.</p>` : nothing}
      <p>
        Check the endpoint, model and credential reference before using the pin.
        Each CLI review needs explicit approval. The gateway requests
        <code>store: false</code>. Provider retention and training policies
        still apply.
      </p>
      <a
        href="https://github.com/preloop/preloop/blob/main/docs/guide/providers/private-review.md"
        target="_blank"
        rel="noopener noreferrer"
        >Private Review setup and limits</a
      >
    </details>`;
  }

  private renderModelRoute() {
    const route = this.model?.route;
    if (!route) return nothing;
    const source = {
      managed: 'Managed by Preloop',
      account: 'Your account',
      ambient: 'Provider environment',
      missing: 'Missing',
    }[route.credential_source];
    const preferences = route.openrouter_preferences;
    return html`<div class="metadata-stack" data-model-route>
      <strong>Configured route</strong>
      <div class="model-metadata">
        <span>Requested model <code>${route.requested_model}</code></span>
        ${
          route.endpoint_host
            ? html`<span>Endpoint <code>${route.endpoint_host}</code></span>`
            : nothing
        }
        <span>
          Credential · ${source}
          ${
            route.credential_reference
              ? html`<code>${route.credential_reference}</code>`
              : nothing
          }
        </span>
      </div>
      ${
        route.openrouter
          ? html`
              <strong>Saved OpenRouter preferences</strong>
              <div class="model-metadata">
                ${
                  preferences == null
                    ? 'Unavailable'
                    : Object.keys(preferences).length === 0
                      ? 'None saved'
                      : Object.entries(preferences).map(
                          ([name, value]) => html`
                            <span>
                              ${name.replace(/_/g, ' ')}
                              <code>${JSON.stringify(value)}</code>
                            </span>
                          `
                        )
                }
              </div>
              <div class="meta-line">
                Preloop cannot see your OpenRouter account policy. The upstream
                provider may vary by request.
              </div>
            `
          : nothing
      }
      ${this.renderPrivateReview()}
    </div>`;
  }

  /** When the stored login expires and when Preloop last wrote it. */
  private renderCredentialLifetime() {
    const expires = this.model?.credentials_expires_at;
    const refreshed = this.model?.credentials_last_verified_at;
    if (!this.model?.has_api_key || (!expires && !refreshed)) return nothing;
    const when = (value: string) => this.formatDateTime(value);
    const milliseconds = expires ? Date.parse(expires) - Date.now() : Infinity;
    const dedicatedExpiryWarning =
      this.model.credentials_setup_token &&
      milliseconds <= 14 * 24 * 60 * 60 * 1000;
    return html`<span data-testid="credential-lifetime">
      ${
        expires
          ? html`<strong>Login expires:</strong>
              <span title=${expires}>${when(expires)}</span>`
          : nothing
      }
      ${expires && refreshed ? ' · ' : nothing}
      ${
        refreshed
          ? html`<strong>Last refreshed:</strong>
              <span title=${refreshed}>${when(refreshed)}</span>`
          : nothing
      }
      ${
        dedicatedExpiryWarning
          ? html`<br />
              <span role="status" data-testid="setup-token-expiry-warning">
                The dedicated Claude subscription token
                ${milliseconds <= 0 ? 'has expired' : 'expires soon'}. Run
                <code>preloop agents reconnect "Claude Code" --setup-token</code
                >.
              </span>`
          : nothing
      }
    </span>`;
  }

  /** Name the flows a delete would leave without a model. */
  private renderDeleteConsumers() {
    const refusal = this.deleteRefusal;
    if (refusal) {
      return html`<p data-testid="delete-model-consumers">
          ${refusalSentence(refusal.flowCount, refusal.flows.length)}
        </p>
        ${
          refusal.disabledFlowCount
            ? html`<p data-testid="delete-model-disabled">
                ${disabledSentence(refusal.disabledFlowCount)}
              </p>`
            : nothing
        }
        <ul class="used-by-list">
          ${refusal.flows.map(
            (flow) =>
              html`<li>
                <a href=${`/console/flows/${encodeURIComponent(flow.id)}`}
                  >${flow.name}</a
                >
              </li>`
          )}
        </ul>`;
    }
    const all = this.usedBy?.flows ?? [];
    const flows = enabledFlows(all);
    const disabled = all.length - flows.length;
    const disabledNote = disabled
      ? html`<p data-testid="delete-model-disabled">
          ${disabledSentence(disabled)}
        </p>`
      : nothing;
    if (!flows.length) return disabledNote;
    return html`<p data-testid="delete-model-consumers">
        ${consumersSentence(flows.length)}
      </p>
      ${disabledNote}
      <ul class="used-by-list">
        ${flows.map(
          (flow) =>
            html`<li>
              <a href=${`/console/flows/${encodeURIComponent(flow.id)}`}
                >${flow.name}</a
              >
            </li>`
        )}
      </ul>`;
  }
}
