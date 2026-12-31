import { ownerName } from '../../utils/member-name';
import { ActivityRefresh, isAgentActivity } from '../../utils/activity-refresh';
import { onLiveReturn } from '../../utils/live-return';
import {
  type AgentAccess,
  readAgentAccess,
  visibleAgent,
  watchAgentAccess,
  AGENT_SNAPSHOT_PREFIX,
  agentUsageRead,
  forgetAgentSnapshots,
} from './agent-spend';
import { focusFormTitle, type FormRequest } from '../../services/console-form';
import type { ConsoleReadCache } from '../../console-read-cache';
import { consoleHref, consolePanel } from '../../console-route-aliases';
import {
  currentConsoleSession,
  consoleSessionReady,
  consoleSessionResolving,
  type ConsoleSession,
} from '../../console-session';
import { hasPermission } from '../../permissions';
import './agent-inventory';
import '../../components/add-agent';
import '../../components/discovery-type-review';
import {
  agentListAddress,
  onboardingAddress,
} from '../../components/onboard-agents';
import { keyed } from 'lit/directives/keyed.js';
import '../../components/extension-directory';
import type { AgentInventory } from './agent-inventory';
import {
  isNewConsole,
  subscribeConsolePreferences,
} from '../../utils/console-preferences';
import { confirmAgentOffboard } from '../../components/agent-offboard-dialog';
import { confirmAgentRemoval } from '../../components/agent-remove-dialog';
import { getConsoleAuthIdentity } from '../../utils/console-auth-identity';
import { claimedBadge, claimedName } from '../../utils/claimed-identity';
import {
  getConsoleSnapshotScope,
  readConsoleSnapshot,
  removeConsoleSnapshot,
  removeFlowSnapshots,
  writeConsoleSnapshot,
} from '../../utils/console-snapshot';
import { clearOnboardingStep } from '../../utils/cli-install';
import { getExtensionCount } from '../../extension-inventory-api';
import { REST_API_PREFIX } from '../../api-path';
import { readTableUrlState } from '../../table/table-url-state';
import '../../components/copilot-activity-panel.ts';
import {
  subscriptionEstimate,
  type SubscriptionEstimate,
} from '../../utils/subscription-estimate';
import { formatCount, formatCountExact } from '../../utils/count-format';
import { ConsoleStatus } from '../../controllers/console-status';
import { NearEnd } from '../../controllers/near-end';
import { WindowedRows } from '../../controllers/windowed-rows';
import { tableScrollStyles } from '../../styles/table-scroll';
import { flowPrice } from './flow-price';
import { formatUsd, formatUsdExact } from '../../utils/money';
import {
  agentSpendOf,
  hasLegacyZero,
  spendWords,
  withholdAgentCost,
  withholdFlowCost,
  type AgentSpend,
} from '../../utils/agent-spend';
import { editionOf } from '../../capabilities';
import type { Edition } from '../../api';
import {
  LitElement,
  css,
  html,
  unsafeCSS,
  nothing,
  type TemplateResult,
} from 'lit';
import { Router } from '../../router';
import { repeat } from 'lit/directives/repeat.js';
import { styleMap } from 'lit/directives/style-map.js';
import { customElement, state } from 'lit/decorators.js';

import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/radio-group/radio-group.js';
import '@shoelace-style/shoelace/dist/components/radio-button/radio-button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/tab-group/tab-group.js';
import '@shoelace-style/shoelace/dist/components/tab/tab.js';
import '@shoelace-style/shoelace/dist/components/tab-panel/tab-panel.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import '../../components/list-toolbar.ts';
import {
  ListTable,
  dataTableStyles,
  listTableStyles,
  type ListColumn,
} from '../../table';
import '../../table/data-table';
import '../../components/view-header.ts';
import '../../components/preloop-agent-deployer.ts';
import '../../components/preloop-deploy-wizard.ts';
import '../../components/resource-actions.ts';
import '../../components/list-selection.ts';
import '../../components/talk-button.ts';
import '../../components/confirm-dialog.ts';
import '../../components/discovered-agents-panel.ts';
import '../../components/extension-inventory-settings';
import '../../components/extension-inventory';
import { totalTokensOf } from '../../components/token-figures';
import { confirmDialog, showToast } from '../../components/confirm-dialog';
import type { ResourceAction } from '../../components/resource-actions.ts';
import { actionsFor, intersectActions } from '../../actions';
import {
  AGENT_LIFECYCLE_ACTION_IDS,
  type AgentLifecycleMove,
  AGENT_LIFECYCLE_WORDING,
  agentLifecycleReason,
} from '../../actions/agent-actions';
import {
  ListSelectionController,
  confirmBulkAction,
  type BulkAction,
} from '../../components/list-selection';
import {
  fetchWithAuth,
  getAccountAgents,
  removeAccountAgent,
  getAccountGatewayUsageSummary,
  getFlowSummaries,
  getAIModels,
  getFeatures,
  updateAccountAgent,
  getUserProfile,
  ApiError,
  type FlowSummary,
  type ManagedAgentListParams,
} from '../../api';
import type {
  AccountManagedAgentListResponse,
  ManagedAgentSummary,
  AccountGatewayUsageSummaryResponse,
  AIModel,
  Flow,
  GatewayTokenUsage,
} from '../../types';
import consoleStyles from '../../styles/console-styles.css?inline';
import { userHref } from '../../utils/user-href';
import { reducedMotionStyles } from '../../styles/reduced-motion';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import { getAgentControlState } from '../../utils/agent-control';
import { renderAgentIcon } from '../../utils/agent-icons';
import { openTalkWindow } from '../../utils/talk-window';
import {
  OWN_MODEL_LOGIN_LABEL,
  getAgentSourceLabel,
  getAgentStatusChip,
  getSystemAgentTags,
  getVisibleAgentTags,
  ORGANIZATION_MANAGED,
  WAITING_FOR_LOCAL_CONFIG,
  WAITING_FOR_LOCAL_CONFIG_LABEL,
} from '../../utils/agent-display';
import { formatRelativeTime, parseUtc, parseUTCDate } from '../../utils/date';
import { consoleDialogStyles } from '../../styles/console-dialog';
import {
  AGENTS_VIEW_MODES,
  loadViewMode,
  saveViewMode,
  subscribeNarrowViewport,
  type ListViewMode,
  type NarrowViewportSubscription,
} from '../../utils/view-mode';
import { debugLog } from '../../utils/debug';
import { AGENT_KIND_PRESENTATION } from '../../utils/agent-kinds';

// Every kind the console can name, from the one presentation table, so a
// kind present in the data (Copilot CLI, VS Code, Antigravity) cannot be
// missing from the menu. `geminicli` is a legacy spelling of `gemini_cli`.
const AVAILABLE_AGENT_KINDS = [
  ...Object.entries(AGENT_KIND_PRESENTATION)
    .filter(([value]) => value !== 'geminicli')
    .map(([value, presentation]) => ({ value, label: presentation.label })),
  { value: 'flows', label: 'Flows' },
];

const AGENT_KIND_VALUES = AVAILABLE_AGENT_KINDS.map((k) => k.value);

const DEFAULT_AGENT_KINDS = AGENT_KIND_VALUES.filter((k) => k !== 'flows');

/** The agents list endpoint's largest page (`limit` is capped at 100). */
const AGENT_PAGE_CAP = 100;
/** Pages a live refresh reads at once: each costs the server a full query. */
const AGENT_REFRESH_READS = 3;

// Filter selections persist as a *hidden* list so agent kinds added in later
// releases stay visible by default — a kind absent from storage means
// "unknown at save time", never "deselected by the user". (A `claude_desktop`
// agent was once invisible because the persisted selected-list predated it.)
const HIDDEN_AGENT_KINDS_KEY = 'preloopAgentKindsHidden';
const LEGACY_AGENT_KINDS_KEY = 'preloopAgentKinds';

function loadInitialAgentKinds(): string[] {
  try {
    const hidden = localStorage.getItem(HIDDEN_AGENT_KINDS_KEY);
    if (hidden) {
      const hiddenKinds: string[] = JSON.parse(hidden);
      return AGENT_KIND_VALUES.filter((v) => !hiddenKinds.includes(v));
    }
    const legacy = localStorage.getItem(LEGACY_AGENT_KINDS_KEY);
    if (legacy) {
      const selected: string[] = JSON.parse(legacy);
      // Legacy selected-list saves predate `claude_desktop`; its absence
      // there means "unknown at save time", not "deselected by the user".
      return AGENT_KIND_VALUES.filter(
        (v) => selected.includes(v) || v === 'claude_desktop'
      );
    }
  } catch (e) {}
  return DEFAULT_AGENT_KINDS;
}

function persistAgentKinds(selected: string[]): void {
  try {
    const hidden = AGENT_KIND_VALUES.filter((v) => !selected.includes(v));
    localStorage.setItem(HIDDEN_AGENT_KINDS_KEY, JSON.stringify(hidden));
    localStorage.removeItem(LEGACY_AGENT_KINDS_KEY);
  } catch (e) {}
}

export type AgentsViewMode = 'list' | 'cards' | 'canvas';

const VIEW_MODE_KEY = 'preloop.agents.view_mode';

/**
 * One relative-time cutoff for "Last seen", in the list and on the cards.
 * The Overview inventory says "6w ago" for an agent this page called
 * "7/22/2026", which is one fact in two formats; 90 days is the Overview's
 * window. Past it the absolute date is shown, with the full timestamp in the
 * cell's title either way.
 */
const RELATIVE_TIME_DAYS = 90;

/**
 * The lifecycle moves the list offers, one at a time or over a selection.
 * Re-exported from the action registry, which is where they are declared.
 */
export type AgentLifecycleAction = AgentLifecycleMove;

/** One normalized table row, covering both managed agents and flow nodes. */
export interface AgentListRow {
  id: string;
  isFlow: boolean;
  name: string;
  kindLabel: string;
  hostname?: string;
  kind: string | null;
  detailUrl: string;
  statusLabel: string;
  statusVariant: 'success' | 'neutral' | 'warning' | 'danger';
  statusOutline: boolean;
  /** Why a neutral partial-onboarding chip is not a problem; '' otherwise. */
  statusTooltip: string;
  owner: string;
  /** The owning account member, linked to their page; null when unknown. */
  ownerId: string | null;
  /** The owner comes from a Claude seat's unverified email claim. */
  ownerClaimed?: boolean;
  modelLabel: string;
  /** Full model text for the `title` attribute, since the cell truncates. */
  modelTitle: string;
  modelId: string | null;
  modelGated: boolean;
  requests: number | null;
  /**
   * The token split behind the spend, or null for a row nothing measured
   * tokens for (a flow node, whose stats window may hold no run).
   */
  tokenUsage: GatewayTokenUsage | null;
  /** Amount, unpriced, unknown or withheld; never a stand-in zero. */
  spend: AgentSpend;
  withoutSubscriptions: SubscriptionEstimate | null;
  withoutSubscriptionsStale?: boolean;
  lastSeen: string | null;
  /** The original API item, so row actions keep working on the real object. */
  source: any;
}

function flowExecutions(flow: Flow): number | null {
  return flow.execution_stats?.total_execs ?? null;
}

function unavailableMetric(label: string, className = ''): TemplateResult {
  return html`<span class=${className} title=${label}>
    <span aria-hidden="true">—</span
    ><span class="visually-hidden">${label}</span>
  </span>`;
}

function unavailableCount(isFlow: boolean): TemplateResult {
  return unavailableMetric(
    isFlow ? 'Execution count unavailable' : 'Request count unavailable'
  );
}

function usageCount(row: AgentListRow): TemplateResult {
  if (row.requests == null) return unavailableCount(row.isFlow);
  const unit = row.isFlow ? 'execution' : 'request';
  const units = row.requests === 1 ? unit : `${unit}s`;
  const exact = `${formatCountExact(row.requests)} ${units}`;
  return html`<span title=${exact}>
    <span aria-hidden="true"
      >${formatCount(row.requests)}
      <span class="count-unit">${units}</span></span
    ><span class="visually-hidden">${exact}</span>
  </span>`;
}

const NEVER_SEEN = Number.MIN_SAFE_INTEGER;

/** Sort confirmed inactivity before any date. Unknowns always sort last. */
function lastSeenTime(
  date: string | null | undefined,
  count: number | null | undefined
): number | undefined {
  if (!date) return count === 0 ? NEVER_SEEN : undefined;
  return parseUtc(date) ?? undefined;
}

function lastSeenTitle(time: number | undefined): string {
  if (time === undefined) return 'Last seen unavailable';
  return time === NEVER_SEEN ? 'Never seen' : new Date(time).toLocaleString();
}

/** Flow sums include measured zero even when other receipts lack a price. */
function flowSpendOf(
  flow: Flow & { cost_withheld?: boolean },
  allowed: boolean
): AgentSpend {
  const stats = flow.execution_stats;
  const spend = agentSpendOf(
    stats,
    allowed && !flow.cost_withheld && !flow.is_shared
  );
  const missing = stats?.unpriced_requests;
  if (spend.kind === 'withheld' || missing == null) return spend;
  if (spend.kind === 'amount') return { ...spend, unpriced: missing };
  return missing > 0 ? { kind: 'unpriced', count: missing } : spend;
}

const CANVAS_LAYOUT_VERSION = 'polygon-rings-v1';
const CANVAS_CARD_HALF_WIDTH = 160;
const CANVAS_CARD_HALF_HEIGHT = 118;
const CANVAS_CARD_GAP = 48;

const AGENT_PAGE_SIZE = 50;
const AGENT_SNAPSHOT_LIMIT = 25;
const AGENT_GATEWAY_SNAPSHOT_KEY = 'agents-gateway-v1';

// A saved page can establish history, never current price access. Apply this
// on restore too, since earlier versions saved the subscription calculation.
const uncheckedSpend = {
  estimated_cost: null,
  cost_unpriced_requests: null,
  subscription_usage: null,
  subscription_usage_computed: false,
};

/** Keep the first page's display fields. Control and edit state come from live rows. */
function agentListSnapshot(
  page: AccountManagedAgentListResponse
): AccountManagedAgentListResponse {
  return {
    query: null,
    agent_kind: page.agent_kind,
    last_seen_after: null,
    status: page.status,
    total: page.total,
    limit: AGENT_SNAPSHOT_LIMIT,
    offset: 0,
    items: page.items.slice(0, AGENT_SNAPSHOT_LIMIT).map((agent) => ({
      id: agent.id,
      display_name: agent.display_name,
      agent_kind: agent.agent_kind,
      session_source_type: agent.session_source_type,
      session_source_id: '',
      session_reference: null,
      runtime_session_id: null,
      owner_user_id: agent.owner_user_id,
      owner_username: agent.owner_username,
      owner_display_name: agent.owner_display_name,
      owner_email: null,
      enrolled_via: '',
      managed_mcp_servers: [],
      lifecycle_state: agent.lifecycle_state,
      lifecycle_reason: null,
      lifecycle_updated_at: null,
      is_active_now: agent.is_active_now,
      activity_status: agent.activity_status,
      last_seen_at: agent.last_seen_at,
      last_activity_at: agent.last_activity_at,
      started_at: agent.started_at,
      ended_at: agent.ended_at,
      total_requests: agent.total_requests,
      failed_requests: agent.failed_requests,
      usage_computed: agent.usage_computed,
      is_shared: agent.is_shared,
      token_usage: agent.token_usage,
      cost_withheld: agent.cost_withheld,
      ...uncheckedSpend,
      configured_model_alias: agent.configured_model_alias,
      configured_model_id: agent.configured_model_id,
      latest_model_alias: agent.latest_model_alias,
      latest_provider_name: agent.latest_provider_name,
      last_request_at: agent.last_request_at,
      mcp_proxy_configured: agent.mcp_proxy_configured,
      model_gateway_configured: agent.model_gateway_configured,
      model_routing_disabled: agent.model_routing_disabled,
      onboarding_state: agent.onboarding_state,
      live_validation_supported: agent.live_validation_supported,
      live_validation_passed: agent.live_validation_passed,
      live_validation_status: agent.live_validation_status,
      last_validated_at: agent.last_validated_at,
    })),
  };
}

type AgentGatewaySnapshot = Pick<
  AccountGatewayUsageSummaryResponse,
  'period_start' | 'period_end' | 'token_usage'
> & { days?: number };

function gatewaySummaryDays(summary: AgentGatewaySnapshot): number {
  // Prefer timeseries length when present; otherwise derive from the period
  // window so include_breakdown=false still yields a sensible tokens/day.
  if (summary.days) return summary.days;
  const start = Date.parse(summary.period_start);
  const end = Date.parse(summary.period_end);
  if (Number.isFinite(start) && Number.isFinite(end) && end > start) {
    return Math.max(1, Math.ceil((end - start) / (24 * 60 * 60 * 1000)));
  }
  return 1;
}

@customElement('agents-view')
export class AgentsView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  /**
   * Multi-select for the agent table and cards. Flow rows share this list but
   * carry no agent actions, so they are not selectable.
   */
  readonly selection = new ListSelectionController<AgentListRow>(this, {
    idOf: (row) => row.id,
    selectable: (row) => !this.showingAgentSnapshot && !row.isFlow,
  });

  @state() private agents: AccountManagedAgentListResponse | null = null;
  @state() private loading = true;
  @state() private showingAgentSnapshot = false;
  @state() private error: string | null = null;
  @state() private searchQuery = '';
  @state() private agentKinds: string[] = loadInitialAgentKinds();
  @state() private lastSeenAfter = 'all';
  @state() private flows: any[] = [];
  @state() private aiModels: AIModel[] = [];
  @state() private availableUsers: Array<{
    id: string;
    username: string;
    email: string;
  }> = [];
  @state() private featureFlags: { [key: string]: boolean | string[] } = {};

  @state() private actionAgentId: string | null = null;
  @state() private liveActivity: Record<
    string,
    {
      modelCalls: number;
      toolCalls: number;
      lastActivityAt: string | null;
      lastMessagePreview?: string;
      lastMessageSource?: string;
      currentBubble?: { text: string; source: string; timestamp: number };
      messageQueue?: { text: string; source: string; timestamp: number }[];
      processTimeoutId?: any;
    }
  > = {};

  @state() private gatewaySummary: AgentGatewaySnapshot | null = null;

  /** The button that opened Onboard, to return to on close. */
  private onboardingOrigin?: HTMLElement;
  @state() private showOnboardingDialog = ['govern', 'cli'].includes(
    new URL(window.location.href).searchParams.get('onboard') ?? ''
  );
  // Used to track the exact set of agent IDs to detect additions/removals for layout resets
  private previousAgentIds: string[] | null = null;
  // Tracks if the onboarding dialog was automatically opened at least once upon page load
  private hasAutoOpenedOnboarding = false;

  /** The query behind the loaded agents, to fetch the next page with. */
  private lastAgentListParams: ManagedAgentListParams | null = null;

  /** The filters behind the current list, to tell a refresh from a new query. */
  private lastAgentQueryKey: string | null = null;

  @state() private loadingMoreAgents = false;
  /** The last page asked for failed, so the reader decides when to retry. */
  @state() private moreAgentsFailed = false;
  /** The last page held no new agent, whatever the total says. */
  @state() private moreAgentsEnded = false;
  private moreAgentsRead: Promise<void> | null = null;

  // Switcher state
  @state() private currentView: AgentsViewMode = loadViewMode(
    VIEW_MODE_KEY,
    AGENTS_VIEW_MODES
  );
  /**
   * List mode on the shared table (#1585). Owner and Model start hidden: with
   * them the default columns did not fit a 1440px window and the list
   * scrolled sideways. The column picker brings them back per browser.
   */
  readonly agentTable = new ListTable<AgentListRow>(this, {
    listId: 'agents',
    url: { prefix: 'table' },
    getRowId: (row) => row.id,
    pageSize: 0,
    defaultSorting: [{ id: 'last_seen', desc: true }],
    columns: this.agentColumns(),
  });
  /** True on phone-width viewports, where the table falls back to cards. */
  @state() private narrowViewport = false;
  private narrowViewportSubscription: NarrowViewportSubscription | null = null;

  // VM Provisioning state variables
  @state() private computeFeatureEnabled = false;
  @state() private edition: Edition = 'oss';
  @state() private isAdmin = false;
  /** view_cost from the profile, for a frame without a console session. */
  @state() private showDeployDialog = false;

  // Canvas Viewport State
  @state() private scale = 1;
  @state() private translateX = 0;
  @state() private translateY = 0;

  // Node Dragging State
  @state() private nodePositions: Record<string, { x: number; y: number }> = {};
  @state() private nodeAnimationState: Record<string, 'entering' | 'exiting'> =
    {};
  private draggingNodeId: string | null = null;
  private nodeStartX = 0;
  private nodeStartY = 0;
  private dragHasMoved = false;
  private exitingCanvasItems = new Map<string, any>();
  private nodeAnimationTimers = new Map<string, number>();

  // Viewport Dragging State
  private isDragging = false;
  private startX = 0;
  private startY = 0;
  private initialPinchDistance = 0;
  private initialPinchScale = 1;
  private activePointers = new Map<number, PointerEvent>();
  private hasLoadedPositions = false;
  private resizeObserver = new ResizeObserver(() => {
    if (Object.keys(this.nodePositions).length > 0) {
      this.fitViewportToPositions(this.nodePositions);
    } else {
      const bounds = this.shadowRoot
        ?.querySelector('.canvas-viewport')
        ?.getBoundingClientRect();
      if (bounds && bounds.width > 0) {
        this.scale = 1;
        this.translateX = bounds.width / 2;
        this.translateY = bounds.height / 2;
      }
    }
  });

  private unsubscribeRealtime?: () => void;
  private activity = new ActivityRefresh(() => void this.loadAgents(true));
  private searchTimer?: number;

  static styles = [
    tableScrollStyles,
    [
      consoleDialogStyles,
      reducedMotionStyles,
      unsafeCSS(consoleStyles),
      listTableStyles,
      dataTableStyles,
      css`
        :host {
          display: block;
        }
        .mode-actions {
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-small);
          align-items: center;
        }
        .mode-switch {
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-2x-small);
        }
        .mode-switch a {
          display: inline-flex;
          align-items: center;
          min-height: 2.75rem;
          padding: 0 var(--sl-spacing-small);
          border-radius: var(--sl-border-radius-medium);
          color: var(--sl-color-neutral-700);
          text-decoration: none;
          font-size: var(--sl-font-size-small);
        }
        .mode-switch a[aria-current='page'] {
          color: var(--sl-color-neutral-900);
          background: var(--sl-color-neutral-100);
          font-weight: var(--sl-font-weight-semibold);
        }
        .mode-switch a:focus-visible {
          outline: var(--sl-focus-ring);
          outline-offset: var(--sl-focus-ring-offset);
        }
        .usage-window {
          color: var(--sl-color-neutral-600);
        }
        /* An estimate kept from an earlier read: muted, reason in title. */
        [data-testid='without-subscriptions'].stale {
          color: var(--console-meta-color);
        }
        .kind-filter-notice {
          color: var(--sl-color-warning-700);
        }
        .kind-filter-notice .link-button {
          background: none;
          border: none;
          color: var(--sl-color-primary-700);
          cursor: pointer;
          font: inherit;
          padding: 0 0 0 var(--sl-spacing-2x-small);
          text-decoration: underline;
        }
        /* The canvas fills the window the shell hands it. List and cards
           grow, and the shell content area is what scrolls. */
        :host(.canvas-fill) {
          height: 100%;
          min-height: 0;
        }
        .canvas-bubbles-overlay {
          position: absolute;
          inset: 0;
          pointer-events: none;
          z-index: 1000;
          overflow: visible;
        }
        .canvas-bubbles-overlay .agent-speech-bubble {
          bottom: 107px;
          left: 0;
          transform: translateX(-50%);
          z-index: 1000;
        }
        .page {
          display: flex;
          flex-direction: column;
          gap: var(--sl-spacing-large);
        }
        .cards {
          display: grid;
          /* auto-fill, not auto-fit: two agents should stay two 320px cards, not
           stretch into two half-screen banners. */
          grid-template-columns: repeat(
            auto-fill,
            minmax(min(320px, 100%), 1fr)
          );
          gap: var(--sl-spacing-large);
          /* No side inset of its own: the header band above it has none
           either, because outside the canvas the shell pays it. */
          padding: 1rem 0 0;
        }
        /* --- List view --- */
        /* Side insets are the shell's (styles/console-styles.css, "The page
         box"), so these wrappers add block padding and nothing else. Only
         the canvas is full bleed, and only there does the header band add
         .console-page for itself: carrying it in every mode paid the inset
         twice and left the list 64px narrower than Flows. */
        .list-bounds {
          padding-block: 0 2rem;
        }
        .content-bounds {
          padding-block: 1rem 0;
        }
        /* Reserve room for Agent even with a long name. The default fixed
           columns use 900px including selection and the actions menu. */
        .agents-table {
          table-layout: fixed;
          width: 100%;
          min-width: var(--agents-table-min, 1120px);
        }
        .table-scroll {
          overflow-x: auto;
          width: 100%;
          container-type: inline-size;
        }
        .agents-table th,
        .agents-table td {
          padding: var(--sl-spacing-small) var(--sl-spacing-medium);
          vertical-align: middle;
          min-width: 0;
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
        }
        .agents-table th {
          padding: 0;
        }
        /* The kebab column is measured from the button it holds, not guessed.
         resource-actions renders one medium sl-button whose width is two
         --sl-spacing-medium of label padding + a 1rem icon + a 1px border on
         each side = 48px at the default tokens. The old column was 56px wide
         with 16px of left padding and 12px of right padding, so its content
         box was 28px: the button overflowed it by 20px and the component's
         own overflow:hidden clipped that overflow off the left edge, which is
         the "dotted actions button cut from the left" bug. 56px of content
         plus 8px of padding on each side leaves the button its 48px and room
         to grow before anything clips again. */
        .agents-table th.actions-cell,
        .agents-table td.actions-cell {
          width: 72px;
          text-align: right;
          padding-left: var(--sl-spacing-x-small);
          padding-right: var(--sl-spacing-x-small);
          overflow: visible;
        }
        /* Belt and braces: even if a future token change makes the button wider
         than its column, it stays whole and clickable by spilling into the
         padding rather than being cut in half. */
        .actions-cell resource-actions::part(container) {
          overflow: visible;
        }
        .agents-table th.select-cell,
        .agents-table td.select-cell {
          overflow: visible;
        }
        .sort-button {
          display: flex;
          align-items: center;
          gap: 4px;
          width: 100%;
          background: none;
          border: none;
          cursor: pointer;
          font: inherit;
          font-weight: var(--sl-font-weight-semibold);
          /* Sentence case at the meta size, like every other list. */
          font-size: var(--console-text-meta, 13px);
          color: var(--sl-color-neutral-600);
          padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        }
        th.numeric .sort-button {
          justify-content: flex-end;
        }
        .sort-button:hover,
        .sort-button:focus-visible {
          color: var(--sl-color-neutral-900);
        }
        th.active .sort-button {
          color: var(--sl-color-neutral-900);
        }
        .sort-caret {
          font-size: 0.75em;
          opacity: 0.55;
        }
        th.active .sort-caret {
          opacity: 1;
        }
        .agent-row {
          cursor: pointer;
        }
        .agent-row:hover td {
          background: var(--console-hover-tint);
        }
        .agent-identity {
          display: flex;
          align-items: center;
          gap: var(--sl-spacing-small);
          min-width: 180px;
        }
        .agent-identity-text {
          min-width: 0;
          overflow: hidden;
        }
        .row-icon {
          width: 20px;
          height: 20px;
          flex-shrink: 0;
        }
        /* Names never wrap: a two-line name in one row and a one-line name in
         the next made the whole table look ragged. */
        .row-link {
          color: var(--sl-color-primary-700);
          display: block;
          font-weight: var(--sl-font-weight-semibold);
          overflow: hidden;
          text-decoration: none;
          text-overflow: ellipsis;
          white-space: nowrap;
        }
        .row-link:hover,
        .row-link:focus-visible {
          text-decoration: underline;
        }
        .row-subtitle {
          color: var(--console-meta-color);
          font-size: var(--sl-font-size-small);
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
        }
        .muted-cell {
          color: var(--console-meta-color);
        }
        .agents-table td.numeric,
        .agents-table th.numeric {
          text-align: right;
          font-variant-numeric: tabular-nums;
        }
        .agents-table .count-unit {
          display: block;
          font-size: var(--console-text-meta);
          color: var(--console-meta-color);
        }
        .agents-table th.numeric .sort-button,
        .agents-table td.numeric {
          padding-inline: var(--sl-spacing-small);
          white-space: normal;
          overflow-wrap: anywhere;
        }
        .agents-table .sort-caret {
          flex-shrink: 0;
        }
        .agents-table .sort-button {
          min-height: 44px;
          padding-block: var(--sl-spacing-x-small);
        }
        /* The header and name both clip content outside their cells. */
        .agents-table :is(.sort-button, .row-link) {
          outline-offset: -2px;
        }
        /* Keep the same sortable cells and controls. In the space below
           each identity, label the secondary figures on their own line.
           A reader's custom column order and widths still scroll as set. */
        @container (width < 1120px) {
          .agents-table.standard,
          .agents-table.standard :is(thead, tbody) {
            display: block;
            min-width: 0;
          }
          .agents-table.standard tr {
            display: grid;
            grid-template-columns:
              48px minmax(152px, 1fr)
              60px 144px 110px 136px 64px;
            align-items: center;
          }
          .agents-table.standard :is(th, td) {
            box-sizing: border-box;
            max-width: 100%;
            border-bottom: 0;
          }
          .agents-table.standard :is(.col-agent, .agent-cell) {
            grid-column: 2 / 4;
          }
          .agents-table.standard :is(.col-tokens, .tokens-cell) {
            grid-area: 2 / 2;
          }
          .agents-table.standard
            :is(.col-without_subscriptions, .subscription-cell) {
            grid-area: 2 / 3 / 3 / 6;
          }
          .agents-table.standard :is(.col-last_seen, .last-seen-cell) {
            grid-area: 2 / 6 / 3 / 8;
          }
          .agents-table.standard th.col-without_subscriptions {
            min-width: 100%;
          }
          .agents-table.standard
            :is(.col-without_subscriptions, .col-tokens)
            .sort-button {
            justify-content: flex-start;
            padding-left: var(--sl-spacing-medium);
          }
          .agents-table.standard td[data-label] {
            display: flex;
            flex-wrap: wrap;
            column-gap: var(--sl-spacing-small);
            align-items: baseline;
            font-size: var(--console-text-meta);
            padding: 0 var(--sl-spacing-medium) var(--sl-spacing-small);
          }
          .agents-table.standard td[data-label]::before {
            content: attr(data-label) / '';
            color: var(--console-meta-color);
          }
        }
        .model-cell {
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
        }
        .row-actions {
          display: flex;
          justify-content: flex-end;
        }
        /* "Recently active" is real but not live: a fainter tint of the same
         tone. No border, because nothing inside a card gets a box (wave 4);
         the -700 ink reads on both themes because Shoelace inverts the
         scale in dark. */
        .status-chip.outline::part(base) {
          background-color: color-mix(
            in srgb,
            var(--sl-color-success-500) 8%,
            transparent
          );
          color: var(--sl-color-success-800);
          border-width: 0;
        }
        .canvas-last-seen {
          font-weight: 600;
        }
        .metric-row .value.numeric {
          font-variant-numeric: tabular-nums;
        }
        .visually-hidden {
          position: absolute;
          width: 1px;
          height: 1px;
          overflow: hidden;
          clip: rect(0 0 0 0);
          white-space: nowrap;
        }
        .deploy-grid {
          display: grid;
          grid-template-columns: 1fr 1fr;
          gap: var(--sl-spacing-large);
          margin-bottom: var(--sl-spacing-large);
        }
        @media (max-width: 768px) {
          .deploy-grid {
            grid-template-columns: 1fr;
          }
        }
        .agent-card::part(base) {
          height: 100%;
        }
        .agent-card {
          max-width: 400px;
          cursor: pointer;
        }
        .agent-card:focus-visible::part(base) {
          outline: 2px solid var(--sl-color-primary-500);
          outline-offset: 2px;
        }
        .agent-card.live::part(base) {
          border-color: var(--sl-color-primary-500);
          box-shadow: 0 0 15px rgba(var(--sl-color-primary-500-rgb), 0.2);
        }
        @keyframes glow-pulse {
          0% {
            box-shadow: 0 0 25px 5px rgba(var(--sl-color-success-500-rgb), 0.6);
            border-color: var(--sl-color-success-500);
          }
          100% {
            box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.1);
            border-color: var(--sl-color-neutral-200);
          }
        }
        .agent-card.glowing::part(base) {
          animation: glow-pulse 1.5s ease-out;
        }
        .card-stack {
          display: flex;
          flex-direction: column;
          gap: var(--sl-spacing-medium);
          position: relative;
        }
        .title-row,
        .metric-row {
          display: flex;
          justify-content: space-between;
          gap: var(--sl-spacing-small);
          align-items: center;
        }
        .title-row {
          align-items: start;
          border-bottom: 1px solid var(--console-hairline);
          padding-bottom: var(--sl-spacing-small);
          flex-direction: column;
        }
        .card-identity {
          display: flex;
          gap: 12px;
          align-items: flex-start;
          min-width: 0;
          width: 100%;
        }
        .card-buttons {
          display: flex;
          flex-wrap: wrap;
          align-items: center;
          justify-content: flex-end;
          gap: var(--sl-spacing-small);
          width: 100%;
        }
        .agent-name {
          font-weight: 700;
          font-size: 1.15rem;
          letter-spacing: -0.01em;
          overflow-wrap: anywhere;
        }
        /* The card is clickable, but the title is a real anchor so cmd-click
         and middle-click open the agent in a new tab (AG-B). */
        a.agent-name {
          color: inherit;
          text-decoration: none;
        }
        a.agent-name:hover,
        a.agent-name:focus-visible {
          text-decoration: underline;
        }
        .agent-meta {
          opacity: 0.7;
          font-size: var(--sl-font-size-small);
          margin-top: var(--sl-spacing-3x-small);
          overflow-wrap: anywhere;
          display: -webkit-box;
          -webkit-line-clamp: 2;
          -webkit-box-orient: vertical;
          overflow: hidden;
          text-overflow: ellipsis;
        }
        .label {
          opacity: 0.7;
          font-size: 0.85rem;
          font-weight: 500;
        }
        .value {
          font-weight: 600;
          font-size: 0.95rem;
          text-align: right;
        }
        .card-actions {
          flex-shrink: 0;
        }
        /* The checkbox is the first thing in the title row, beside the icon,
         the way flow cards do it. It used to float over the card's top-left
         corner, where it landed on the agent icon. 6px of top margin centres
         a 16px box on the 24px icon (which itself sits 2px down). */
        .card-select {
          flex-shrink: 0;
          margin-top: 6px;
          display: inline-flex;
        }
        .identity-stack {
          min-width: 0;
        }
        .identity-badges {
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-2x-small);
          margin-top: var(--sl-spacing-x-small);
        }
        .identity-badges sl-badge {
          max-width: 100%;
        }
        .agent-card .identity-badges sl-badge::part(base) {
          white-space: normal;
          overflow-wrap: anywhere;
          text-align: left;
        }
        .agent-card .tag-chip::part(base) {
          display: block;
        }
        .agent-card .tag-chip sl-icon {
          margin-right: 4px;
        }
        .model-traffic-failing {
          background: var(--sl-color-danger-50);
          border-left: 3px solid var(--sl-color-danger-600);
          border-radius: 4px;
          color: var(--sl-color-danger-700);
          font-size: 0.85rem;
          margin-bottom: 12px;
          padding: 6px 10px;
        }
        .model-traffic-failing a {
          color: inherit;
          text-decoration: underline;
        }
        .top-action {
          display: flex;
          align-items: center;
          justify-content: flex-end;
          flex-shrink: 0;
        }
        /* One tinted band, mixed from a single token so it is a pale tint in
         light and a dim one in dark instead of an inverted solid block. */
        .agent-control-strip {
          border: 1px solid
            color-mix(in srgb, var(--sl-color-primary-500) 25%, transparent);
          border-radius: var(--sl-border-radius-medium);
          padding: var(--sl-spacing-small);
          background: color-mix(
            in srgb,
            var(--sl-color-primary-500) 8%,
            transparent
          );
          display: flex;
          justify-content: space-between;
          gap: var(--sl-spacing-small);
          align-items: center;
        }
        .agent-control-copy {
          display: flex;
          flex-direction: column;
          gap: var(--sl-spacing-2x-small);
          min-width: 0;
        }
        .agent-control-title {
          color: var(--sl-color-neutral-900);
          font-size: var(--sl-font-size-small);
          font-weight: var(--sl-font-weight-semibold);
        }
        .agent-control-detail {
          color: var(--sl-color-neutral-600);
          font-size: var(--sl-font-size-small);
          display: -webkit-box;
          -webkit-line-clamp: 2;
          -webkit-box-orient: vertical;
          overflow: hidden;
        }
        .empty-state {
          padding: var(--sl-spacing-large);
          color: var(--sl-color-neutral-600);
          background: transparent;
        }
        .empty-state .empty-title {
          margin: 0 0 var(--sl-spacing-small);
          color: var(--sl-color-neutral-900);
          font-weight: var(--sl-font-weight-semibold);
        }
        .empty-state .empty-body {
          margin: 0 0 var(--sl-spacing-medium);
          max-width: 60ch;
        }
        .empty-actions {
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-small);
        }
        .empty-card {
          width: 100%;
        }
        /* Named for a screen reader; the toolbar has no room to print it. */
        .last-seen-filter::part(form-control-label) {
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
        .load-more {
          display: flex;
          align-items: center;
          justify-content: center;
          gap: var(--sl-spacing-x-small);
          box-sizing: content-box;
          min-height: var(--sl-input-height-small);
          padding: var(--sl-spacing-medium) 0;
          color: var(--sl-color-neutral-600);
          font-size: var(--sl-font-size-small);
        }

        .agent-speech-bubble {
          position: absolute;
          bottom: calc(100% + 12px);
          left: 50%;
          transform: translateX(-50%);
          background: var(--sl-color-neutral-900);
          color: var(--sl-color-neutral-0);
          padding: 8px 12px;
          border-radius: var(--sl-border-radius-medium);
          font-size: var(--sl-font-size-small);
          width: max-content;
          max-width: 280px;
          box-shadow: var(--sl-shadow-large);
          pointer-events: none;
          opacity: 0;
          transition: opacity 0.5s ease;
          z-index: 250;
        }
        .agent-speech-bubble::after {
          content: '';
          position: absolute;
          top: 100%;
          left: 50%;
          margin-left: -6px;
          border-width: 6px;
          border-style: solid;
          border-color: var(--sl-color-neutral-900) transparent transparent
            transparent;
        }
        .agent-speech-bubble.visible {
          opacity: 1;
          animation: bubble-bounce 0.4s cubic-bezier(0.175, 0.885, 0.32, 1.275);
        }
        .flow-icon {
          filter: var(--console-flow-icon-filter, none);
        }

        @keyframes bubble-bounce {
          0% {
            transform: translateX(-50%) translateY(10px) scale(0.9);
            opacity: 0;
          }
          100% {
            transform: translateX(-50%) translateY(0) scale(1);
            opacity: 1;
          }
        }
        .speech-source {
          font-size: 0.7rem;
          font-weight: 700;
          text-transform: uppercase;
          letter-spacing: 0.05em;
          opacity: 0.7;
          margin-bottom: 2px;
        }
        .speech-text {
          overflow: hidden;
          text-overflow: ellipsis;
          display: -webkit-box;
          -webkit-line-clamp: 3;
          -webkit-box-orient: vertical;
          line-height: 1.4;
        }
        .agent-speech-bubble.tool-bubble {
          background: var(--sl-color-neutral-100);
          color: var(--sl-color-neutral-800);
          border: 1px solid var(--sl-color-neutral-300);
          box-shadow: 0 4px 12px rgba(var(--sl-color-warning-500-rgb), 0.15);
        }
        .agent-speech-bubble.tool-bubble::after {
          border-color: var(--sl-color-neutral-300) transparent transparent
            transparent;
        }
        .agent-speech-bubble.tool-bubble .speech-source {
          color: var(--sl-color-warning-600);
        }

        /* Canvas specific styles */
        .section-container {
          max-width: 1400px;
          margin: 0 auto;
          padding: 0 2rem;
        }
        /* .content-bounds is the page box, declared with .list-bounds above. */
        .page-canvas-wrapper .content-bounds {
          /* Any overrides for canvas wrapper */
        }
        .page-canvas-wrapper {
          display: flex;
          flex-direction: column;
          height: 100%;
          width: 100%;
          position: relative;
          overflow: hidden;
        }
        .canvas-container {
          flex: 1;
          min-height: 500px;
          position: relative;
          overflow: hidden;
          background-color: transparent;
          border-radius: var(--sl-border-radius-medium);
        }
        .canvas-viewport {
          width: 100%;
          height: 100%;
          touch-action: none;
          user-select: none;
          position: absolute;
          inset: 0;
          cursor: grab;
        }
        .canvas-viewport:active {
          cursor: grabbing;
        }
        .canvas-content {
          position: absolute;
          inset: 0;
          transform-origin: 0 0;
          will-change: transform;
        }
        .gateway-node {
          position: absolute;
          left: 0;
          top: 0;
          transform: translate(-50%, -50%);
          display: flex;
          flex-direction: column;
          align-items: center;
          z-index: 10;
          pointer-events: none;
        }
        .gateway-icon {
          width: 80px;
          height: 80px;
          border-radius: 50%;
          background-color: var(--sl-color-primary-600);
          color: white;
          display: flex;
          align-items: center;
          justify-content: center;
          font-size: 40px;
          box-shadow: var(--sl-shadow-large);
          position: relative;
        }
        .gateway-icon.pulsing::after {
          content: '';
          position: absolute;
          inset: -10px;
          border-radius: 50%;
          border: 2px solid var(--sl-color-primary-500);
          animation: gateway-pulse 2s infinite;
        }
        @keyframes gateway-pulse {
          0% {
            transform: scale(0.8);
            opacity: 0.8;
          }
          100% {
            transform: scale(1.5);
            opacity: 0;
          }
        }
        .gateway-label {
          position: absolute;
          top: calc(100% + 12px);
          background-color: var(--console-surface);
          padding: 4px 12px;
          border-radius: 20px;
          font-weight: bold;
          color: var(--console-link-color);
          box-shadow: var(--sl-shadow-medium);
          border: 1px solid var(--console-hairline);
          letter-spacing: 1px;
          width: max-content;
        }
        .agent-node {
          position: absolute;
          transform: translate(-50%, -50%);
          z-index: 5;
          width: 300px;
          touch-action: none;
          cursor: pointer;
          opacity: 1;
          transition: opacity 220ms ease;
        }
        .agent-node.has-bubble {
          z-index: 150;
        }
        .agent-node.entering {
          animation: node-fade-in 240ms ease-out both;
        }
        .agent-node.exiting {
          opacity: 0;
          pointer-events: none;
        }
        .agent-node.dragging {
          z-index: 100;
          cursor: grabbing;
        }
        @keyframes node-fade-in {
          from {
            opacity: 0;
          }
          to {
            opacity: 1;
          }
        }
        .agent-node sl-card {
          width: 100%;
          pointer-events: auto;
          transition:
            transform 0.2s,
            box-shadow 0.2s;
        }
        .agent-node:not(.dragging) sl-card:hover {
          transform: translateY(-4px);
          box-shadow: var(--sl-shadow-large);
        }
        .canvas-legend {
          position: absolute;
          left: 20px;
          bottom: 20px;
          z-index: 20;
          background: color-mix(
            in srgb,
            var(--console-surface) 92%,
            transparent
          );
          border: 1px solid var(--console-hairline);
          border-radius: var(--sl-border-radius-medium);
          padding: 10px 12px;
          font-size: 0.8rem;
          color: var(--sl-color-neutral-700);
          display: flex;
          gap: 16px;
          flex-wrap: wrap;
          max-width: calc(100% - 40px);
        }
        .legend-item {
          display: flex;
          align-items: center;
          gap: 8px;
        }
        .legend-swatch {
          display: inline-block;
          width: 20px;
          height: 0;
          flex-shrink: 0;
        }
        /* Top-right, not bottom-right: at the bottom the zoom stack sat on top
         of the nearest agent card and swallowed its clicks. */
        .controls-overlay {
          position: absolute;
          top: 16px;
          right: 16px;
          z-index: 20;
          display: flex;
          flex-direction: row;
          gap: 8px;
          background: var(--console-surface-raised);
          padding: 8px;
          border-radius: var(--sl-border-radius-large);
          box-shadow: var(--console-raised-shadow);
          border: 1px solid var(--console-hairline);
        }
        .connection-line {
          position: absolute;
          left: 0;
          top: 0;
          overflow: visible;
          pointer-events: none;
          transform: translate(-50%, -50%);
          width: 1px;
          height: 1px;
          transition: opacity 220ms ease;
        }
        .connection-line.entering {
          animation: node-fade-in 240ms ease-out both;
        }
        .card-details summary {
          cursor: pointer;
          color: var(--console-meta-color);
          font-size: var(--console-text-meta);
        }
        .card-details[open] summary {
          margin-bottom: 8px;
        }
        .card-details a,
        .card-details span {
          overflow-wrap: anywhere;
        }
        @media (max-width: 639px) {
          .agent-card::part(body) {
            padding: 12px;
          }
          .card-stack {
            gap: 6px;
          }
          .agent-meta {
            display: none;
          }
        }
        .connection-line.exiting {
          opacity: 0;
        }
      `,
    ],
  ];

  @state() private extensionCount: number | null = null;
  @state() private extensionCountUnavailable = false;
  @state() private extensionsOpen = false;
  @state() private extensionsMounted = false;
  private extensionCountGeneration = 0;
  private extensionSessionIdentity: string | null = null;

  private async loadExtensionCount(): Promise<void> {
    const generation = ++this.extensionCountGeneration;
    this.extensionCount = null;
    this.extensionCountUnavailable = false;
    try {
      const count = await getExtensionCount();
      if (generation === this.extensionCountGeneration)
        this.extensionCount = count;
    } catch {
      if (generation === this.extensionCountGeneration)
        this.extensionCountUnavailable = true;
      // Keep the entry usable when an older server has no count endpoint.
    }
  }

  private get extensionsPage(): boolean {
    return (
      consolePanel(location.pathname, new URLSearchParams(location.search)) ===
      'extensions'
    );
  }

  private get inlineExtensions(): boolean {
    return (
      this.extensionsPage &&
      (isNewConsole() || location.pathname === '/console/agents/extensions')
    );
  }

  @state() private inventorySession?: ConsoleSession;
  @state() private directoryAddress = '';
  @state() private adding = false;
  /**
   * Add an agent opens the production key setup. Other setups keeps the
   * earlier wizard reachable from inside it.
   */
  @state() private productionAdd = true;
  @state() private resolving = false;
  private unsubscribeFrame?: () => void;
  private unsubscribeScope?: () => void;
  private classic = false;
  /**
   * In the new console, the optional Usage and cost, Cards and Canvas views
   * keep the classic bodies and data but sit inside the Agents frame.
   */
  @state() private modeBody: '' | 'cards' | 'canvas' | 'metrics' = '';

  onAfterEnter(): void {
    this.routeAgents();
    this.requestUpdate();
  }

  private routeAgents = (): void => {
    if (!this.isConnected || consoleSessionResolving()) return;
    this.resolving = false;
    const session = currentConsoleSession();
    // The view chosen last, in either console. A link that says more than
    // the page itself (a filter, a dialog, a view) shows what it names.
    if (
      session?.enabled &&
      isNewConsole() &&
      !this.inlineExtensions &&
      /^\/console\/agents\/?$/.test(location.pathname) &&
      !location.search
    ) {
      const kept = loadViewMode(
        VIEW_MODE_KEY,
        ['list', 'cards', 'canvas'],
        'list'
      );
      if (kept !== 'list')
        history.replaceState(
          history.state,
          '',
          `${location.pathname}?view=${kept}${location.hash}`
        );
    }
    const params = new URLSearchParams(location.search);
    const mode = params.get('view');
    if (this.showsGuidedOnboard && params.get('dialog') !== 'onboard')
      this.showOnboardingDialog = false;
    this.directoryAddress = location.href;
    if (
      session?.enabled &&
      isNewConsole() &&
      !['cards', 'canvas', 'metrics'].includes(mode || '')
    ) {
      if (this.inventorySession?.cache !== session.cache) {
        this.unsubscribeScope?.();
        this.inventorySession = session;
        this.activity.markRead();
        this.unsubscribeScope = session.cache.onDispose(() => {
          this.showDeployDialog = this.showOnboardingDialog = false;
          this.activity.reset();
          this.inventorySession = undefined;
          this.resolving = true;
          this.availableUsers = [];
          this.aiModels = [];
        });
        if (!this.unsubscribeRealtime) this.connectRealtime();
        void this.fetchAdminStatus();
        void getFeatures()
          .then((data) => {
            if (this.inventorySession !== session) return;
            this.featureFlags = data.features || {};
            this.computeFeatureEnabled = !!this.featureFlags.compute;
            this.edition = editionOf(data);
          })
          .catch(() => undefined);
      }
      if (
        !this.inlineExtensions &&
        hasPermission(session.permissions, 'manage_own_agents') &&
        (params.get('dialog') === 'add' ||
          params.get('dialog') === 'onboard' ||
          params.has('onboard'))
      ) {
        this.adding = params.get('dialog') === 'add';
        this.showOnboardingDialog = true;
      }
      return;
    }
    this.unsubscribeScope?.();
    this.inventorySession = undefined;
    this.adding = false;
    this.modeBody =
      session?.enabled &&
      isNewConsole() &&
      (mode === 'cards' || mode === 'canvas' || mode === 'metrics')
        ? mode
        : '';
    if (
      session?.enabled &&
      (mode === 'cards' || mode === 'canvas' || mode === 'metrics')
    )
      this.currentView = mode === 'metrics' ? 'list' : mode;
    if (!this.classic) {
      this.classic = true;
      this.startClassic();
    }
  };

  private directoryAction(action: string): void {
    if (!this.inventorySession) return;
    const params = new URLSearchParams(location.search);
    params.delete('tab');
    const links: Record<string, string> = {
      flows: '/console/flows',
      map: '/console/map' + (params.size ? '?' + params : ''),
      coverage: '/console/devices',
      types: '/console/settings/compliance?kind=agent',
      approval: '/console/rules?discovery=1',
      connections: '/console/agents/connections?agent=unassigned',
    };
    if (action === 'builtin' && this.featureFlags.preloop_agent === true)
      Router.go('/console/agents/preloop_agent');
    else if (
      action === 'cards' ||
      action === 'canvas' ||
      action === 'metrics'
    ) {
      if (action !== 'metrics') saveViewMode(VIEW_MODE_KEY, action);
      const url = new URL(location.href);
      url.searchParams.set('view', action);
      Router.go(url.pathname + url.search + url.hash);
    } else if (links[action]) Router.go(links[action]);
    else if (action === 'deploy') this.showDeployDialog = true;
    else if (action === 'onboard') {
      // The guided dialog lives in the address so Back and reload resume it.
      const url = onboardingAddress(location.href);
      Router.go(url.pathname + url.search + url.hash);
    } else if (action === 'add') {
      this.adding = action === 'add';
      this.showOnboardingDialog = true;
      void focusFormTitle(
        this,
        new AbortController().signal,
        this.showsProductionAdd ? 'add-agent' : undefined
      );
    }
  }

  private openExtensions(): void {
    if (isNewConsole()) {
      Router.go('/console/agents/extensions');
      return;
    }
    this.extensionsMounted = true;
    this.extensionsOpen = true;
  }

  connectedCallback(): void {
    super.connectedCallback();
    this.unsubscribeFrame = subscribeConsolePreferences(() =>
      queueMicrotask(this.routeAgents)
    );
    if (consoleSessionResolving()) {
      this.resolving = true;
      void consoleSessionReady().then(this.routeAgents);
    } else this.routeAgents();
  }

  private startClassic(): void {
    this.extensionSessionIdentity = getConsoleAuthIdentity();
    void this.loadExtensionCount();
    if (this.extensionsPage && !this.inlineExtensions) this.openExtensions();
    this.unsubscribeCacheReset = watchAgentAccess((reason) => {
      // On entry the pending page already awaits this profile. Restarting it
      // here would issue the same list request twice on a cost revision.
      if (reason === 'cost' && this.loading && !this.access && !this.agents)
        return;
      forgetAgentSnapshots(this.access?.scope ?? null);
      this.access = null;
      const identity = getConsoleAuthIdentity();
      if (identity !== this.extensionSessionIdentity) {
        this.extensionsMounted = false;
        this.extensionsOpen = false;
        this.extensionSessionIdentity = identity;
      }
      void this.loadExtensionCount();
      const generation = ++this.agentsLoadGeneration;
      this.subscriptionEstimates.clear();
      this.agents = null;
      this.exitingCanvasItems.clear();
      this.flows = [];
      this.gatewaySummary = null;
      this.showingAgentSnapshot = false;
      this.loading = false;
      // Silent token refresh also invalidates caches. Replace the discarded
      // read after the cache broom finishes, so this cannot join an old GET.
      queueMicrotask(() => {
        if (this.isConnected && generation === this.agentsLoadGeneration)
          void this.loadAgents();
      });
    });

    const params = new URLSearchParams(window.location.search);
    const sorting = readTableUrlState({ prefix: 'table' }).sorting;
    const columns = new Set(this.agentColumns().map((column) => column.id));
    this.agentTable.setSorting(
      sorting?.filter((entry) => columns.has(entry.id)) || [
        { id: 'last_seen', desc: true },
      ]
    );
    this.searchQuery = params.get('q') || '';
    const seen = params.get('seen');
    this.lastSeenAfter = [
      'last_10_minutes',
      'last_1_hour',
      'last_24_hours',
      'last_7_days',
    ].includes(seen || '')
      ? seen!
      : 'all';
    if (params.has('kinds'))
      this.agentKinds = (params.get('kinds') || '')
        .split(',')
        .filter((kind) => AGENT_KIND_VALUES.includes(kind));
    this.restoreListPosition = window.history.state?.agentsPosition || null;

    this.narrowViewportSubscription = subscribeNarrowViewport((narrow) => {
      this.narrowViewport = narrow;
    });
    this.narrowViewport = this.narrowViewportSubscription.matches;

    // Restore saved node positions
    try {
      const savedPositions = localStorage.getItem(
        'preloop.agents.canvas_positions'
      );
      const savedLayoutVersion = localStorage.getItem(
        'preloop.agents.canvas_layout_version'
      );
      if (savedPositions && savedLayoutVersion === CANVAS_LAYOUT_VERSION) {
        this.nodePositions = JSON.parse(savedPositions);
      }
    } catch (e) {
      console.warn('Failed to parse saved canvas positions', e);
    }

    void this.loadAgents();
    void this.fetchAdminStatus();
    if (!this.unsubscribeRealtime) this.connectRealtime();
    requestAnimationFrame(() => {
      this.resizeObserver.observe(this);
    });
  }

  private async fetchAdminStatus() {
    try {
      const user = await getUserProfile();
      this.isAdmin = user?.is_superuser || false;
    } catch (error) {
      console.error('Failed to fetch user profile:', error);
      this.isAdmin = false;
    }
  }

  private async refreshGatewaySummary(): Promise<void> {
    const generation = this.agentsLoadGeneration;
    const isCurrent = () => generation === this.agentsLoadGeneration;
    const scope = getConsoleSnapshotScope(['view_cost']);
    let received = false;
    void scope.then((identity) => {
      if (!received && isCurrent() && !this.gatewaySummary) {
        this.gatewaySummary = readConsoleSnapshot<AgentGatewaySnapshot>(
          identity,
          AGENT_GATEWAY_SNAPSHOT_KEY
        );
      }
    });
    try {
      const gatewayData = await getAccountGatewayUsageSummary({
        includeBreakdown: false,
      });
      if (!isCurrent()) return;
      received = true;
      // Only the token figures are shown; no spend total is kept in state.
      this.gatewaySummary = {
        period_start: gatewayData.period_start,
        period_end: gatewayData.period_end,
        token_usage: gatewayData.token_usage,
        days: gatewayData.requests_by_day?.length,
      };
      void scope.then((identity) => {
        if (isCurrent())
          writeConsoleSnapshot(identity, AGENT_GATEWAY_SNAPSHOT_KEY, {
            period_start: gatewayData.period_start,
            period_end: gatewayData.period_end,
            token_usage: gatewayData.token_usage,
            requests_by_day: [],
          });
      });
    } catch (error) {
      if (
        isCurrent() &&
        error instanceof ApiError &&
        [401, 403].includes(error.status)
      ) {
        received = true;
        this.gatewaySummary = null;
        void scope.then((identity) =>
          removeConsoleSnapshot(identity, AGENT_GATEWAY_SNAPSHOT_KEY)
        );
      }
      console.error('Failed to refresh gateway usage summary:', error);
    }
  }

  updated(changedProperties: Map<string, unknown>) {
    super.updated?.(changedProperties);
    if (
      changedProperties.get('showOnboardingDialog') === true &&
      !this.showOnboardingDialog
    ) {
      clearOnboardingStep();
    }
    if (
      this.inventorySession &&
      !this.showsGuidedOnboard &&
      changedProperties.get('showOnboardingDialog') === true &&
      !this.showOnboardingDialog
    ) {
      const url = new URL(location.href);
      if (['add', 'onboard'].includes(url.searchParams.get('dialog') || ''))
        url.searchParams.delete('dialog');
      url.searchParams.delete('onboard');
      // The wizard's reopenable check ends with the dialog.
      url.searchParams.delete('operation');
      history.replaceState(history.state, '', url);
      this.adding = false;
      this.productionAdd = true;
    }
    if (this.restoreListPosition && !this.loading) void this.restorePosition();
    this.classList.toggle('canvas-fill', this.effectiveView === 'canvas');
    if (
      changedProperties.has('currentView') ||
      changedProperties.has('narrowViewport')
    ) {
      this.dispatchEvent(
        new CustomEvent('request-full-bleed', {
          detail: this.effectiveView === 'canvas',
          bubbles: true,
          composed: true,
        })
      );
    }
  }

  /**
   * The view actually painted. On phone widths a seven-column table would
   * either scroll sideways or crush every cell, so `list` renders as cards.
   * Canvas is remapped too: the toolbar hides the switcher below 640, and
   * DESIGN.md says cards render regardless. The stored preference is left
   * alone.
   */
  private get effectiveView(): AgentsViewMode {
    if (this.inventorySession) return 'list';
    if (this.narrowViewport && this.currentView !== 'cards') {
      return 'cards';
    }
    return this.currentView;
  }

  /**
   * The page box, but only where the shell is not already drawing it.
   *
   * The canvas asks the shell for the whole window (`request-full-bleed`),
   * which turns off the shell's centred column and its side padding, so on
   * canvas this page reproduces the box itself. In list and cards the shell
   * pays, and adding .console-page here inset the header a second 2rem and
   * capped the page 64px short of Flows.
   */
  private get pageBoxClass(): string {
    return this.effectiveView === 'canvas' ? 'console-page' : '';
  }

  disconnectedCallback(): void {
    this.unwatchCostScope?.();
    this.unwatchCostScope = null;
    this.costScope = null;
    this.unsubscribeFrame?.();
    this.unsubscribeScope?.();
    this.classic = false;
    this.inventorySession = undefined;
    super.disconnectedCallback();
    this.unsubscribeCacheReset?.();
    this.unsubscribeCacheReset = null;
    this.access = null;
    this.agents = null;
    this.flows = [];
    this.exitingCanvasItems.clear();
    this.subscriptionEstimates.clear();
    ++this.agentsLoadGeneration;
    this.activity.reset();
    this.unsubscribeRealtime?.();
    this.unsubscribeRealtime = undefined;
    this.narrowViewportSubscription?.disconnect();
    this.narrowViewportSubscription = null;
    this.resizeObserver.disconnect();
    window.clearTimeout(this.searchTimer);
    this.searchTimer = undefined;
    for (const timer of this.nodeAnimationTimers.values()) {
      window.clearTimeout(timer);
    }
    this.nodeAnimationTimers.clear();
  }

  /** Draws only the cards near the screen; the table does its own rows. */
  private readonly cardWindow = new WindowedRows(this, {
    container: () => this.renderRoot.querySelector('.cards'),
    overscan: 3,
    estimate: 230,
    grid: true,
    spacer: (height) =>
      html`<div
        aria-hidden="true"
        style="grid-column: 1 / -1; overflow-anchor: none; height: ${height}px"
      ></div>`,
  });
  /** Loads the next agents as the reader nears the last one. */
  protected readonly nearEnd = new NearEnd(this, {
    marker: () => this.renderRoot.querySelector('.load-more'),
    ready: () =>
      !this.loadingMoreAgents &&
      !this.moreAgentsFailed &&
      !this.restoreListPosition &&
      !this.restoringListPosition,
    load: () => void this.loadMoreAgents(),
  });
  /** Cards the reader opened, as a card that leaves the screen is dropped. */
  private readonly openCardDetails = new Set<string>();

  private get rowWindow(): WindowedRows | undefined {
    return this.effectiveView === 'cards'
      ? this.cardWindow
      : this.renderRoot.querySelector('data-table')?.rowWindow;
  }

  private restoreListPosition: {
    top: number;
    count: number;
    anchor?: { id: string; offset: number } | null;
  } | null = null;
  private restoringListPosition = false;

  private scrollPort(): HTMLElement | null {
    return (
      this.closest('console-shell')?.shadowRoot?.querySelector(
        '.main-content'
      ) || null
    );
  }

  private async restorePosition(): Promise<void> {
    const position = this.restoreListPosition;
    if (!position || this.loading || this.restoringListPosition || !this.agents)
      return;
    this.restoringListPosition = true;
    try {
      while (
        this.isConnected &&
        this.restoreListPosition === position &&
        this.hasMoreAgents &&
        this.agents.items.length < position.count
      ) {
        const before = this.agents.items.length;
        await this.loadMoreAgents();
        if (this.agents.items.length === before) break;
      }
      await this.updateComplete;
      // Child components and the browser's history traversal finish layout
      // after the host update; restoring earlier is clamped to the loader.
      await new Promise<void>((resolve) =>
        requestAnimationFrame(() => requestAnimationFrame(() => resolve()))
      );
      if (this.isConnected && this.restoreListPosition === position) {
        const port = this.scrollPort();
        if (port) port.scrollTop = position.top;
        else window.scrollTo(0, position.top);
        // Rows that have not been drawn yet only have an estimated height.
        const rows = this.rowWindow;
        if (position.anchor && rows?.windowed)
          await rows.restore(position.anchor);
      }
    } finally {
      this.restoreListPosition = null;
      this.restoringListPosition = false;
    }
  }

  private syncListFilters(): void {
    this.restoreListPosition = null;
    const url = new URL(window.location.href);
    for (const [key, value] of Object.entries({
      q: this.searchQuery,
      seen: this.lastSeenAfter === 'all' ? '' : this.lastSeenAfter,
      kinds: this.agentKinds.join(','),
    })) {
      if (value || key === 'kinds') url.searchParams.set(key, value);
      else url.searchParams.delete(key);
    }
    window.history.replaceState(window.history.state, '', url);
  }

  async onBeforeLeave(target?: { pathname: string }): Promise<void> {
    if (
      window.location.pathname === '/console/agents' ||
      !window.location.pathname.startsWith('/console/')
    )
      window.history.replaceState(
        {
          ...window.history.state,
          agentsPosition: {
            top: this.scrollPort()?.scrollTop ?? window.scrollY,
            count: this.agents?.items.length || 0,
            anchor: this.rowWindow?.windowed ? this.rowWindow.anchor() : null,
          },
        },
        '',
        window.location.href
      );
    this.dispatchEvent(
      new CustomEvent('request-full-bleed', {
        detail: false,
        bubbles: true,
        composed: true,
      })
    );
    // Both routes use this host. Let the pressed tab paint before swapping
    // out its header and constructing the inventory window.
    if (
      target?.pathname === '/console/agents/extensions' &&
      this.inventorySession?.enabled &&
      !this.inlineExtensions &&
      !document.hidden
    ) {
      await new Promise<void>((resolve) =>
        requestAnimationFrame(() => window.setTimeout(resolve, 0))
      );
    }
  }

  private connectRealtime(): void {
    const update = (message: unknown) => {
      if (!isAgentActivity(message)) this.activity.prompt();
      else this.activity.request();
    };
    const unsubscribers = [
      unifiedWebSocketManager.subscribe('managed_agents', update),
      unifiedWebSocketManager.subscribe('agent_control', this.activity.prompt),
      unifiedWebSocketManager.subscribe('runtime_sessions', update),
      unifiedWebSocketManager.subscribe('gateway_activity', (message) =>
        this.handleGatewayActivity(message)
      ),
      onLiveReturn(this.activity.prompt),
    ];
    this.unsubscribeRealtime = () => {
      for (const unsubscribe of unsubscribers) {
        unsubscribe();
      }
    };
    void unifiedWebSocketManager.connect();
  }

  private async fetchUsers(): Promise<
    Array<{ id: string; username: string; email: string }>
  > {
    const response = await fetchWithAuth(REST_API_PREFIX + '/users');
    if (!response.ok) {
      return [];
    }
    const data = await response.json();
    return data.users || [];
  }

  private agentsLoadGeneration = 0;
  private unsubscribeCacheReset: (() => void) | null = null;
  private subscriptionEstimates = new Map<string, SubscriptionEstimate>();

  private hasSubscriptionEstimate(
    agent: ManagedAgentSummary,
    costVisible = this.costVisible()
  ): boolean {
    // Explicit null means no subscription traffic. An omitted block means
    // unavailable, even if an older/partial response claims it was computed.
    return (
      costVisible &&
      agentUsageRead(agent) &&
      !hasLegacyZero(agent) &&
      agent.cost_unpriced_requests !== null &&
      !agent.cost_unpriced_requests &&
      agent.cost_withheld !== true &&
      agent.subscription_usage_computed === true &&
      agent.subscription_usage !== undefined &&
      typeof agent.estimated_cost === 'number' &&
      Number.isFinite(agent.estimated_cost)
    );
  }

  private access: AgentAccess | null = null;

  private async checkAccess(generation: number): Promise<AgentAccess> {
    const access = await readAgentAccess();
    if (generation !== this.agentsLoadGeneration) return access;
    const previous = this.access;
    this.access = access;
    if (!access.canSpend || previous?.scope?.owner !== access.scope?.owner) {
      this.subscriptionEstimates.clear();
      this.exitingCanvasItems.clear();
      if (previous) {
        forgetAgentSnapshots(previous.scope);
        this.flows = this.flows.map(withholdFlowCost);
        if (this.agents)
          this.agents = {
            ...this.agents,
            items: this.agents.items.map((row) => visibleAgent(row, false)),
          };
      }
    }
    return access;
  }

  private clearListSpend(): void {
    this.subscriptionEstimates.clear();
    this.exitingCanvasItems.clear();
    if (this.agents)
      this.agents = {
        ...this.agents,
        items: this.agents.items.map((row) => ({ ...row, ...uncheckedSpend })),
      };
  }

  private discardDeniedPage(): void {
    this.agents = null;
    this.showingAgentSnapshot = false;
    this.exitingCanvasItems.clear();
    this.subscriptionEstimates.clear();
    forgetAgentSnapshots(this.access?.scope ?? null);
  }

  private rememberSubscriptionEstimates(agents: ManagedAgentSummary[]): void {
    for (const agent of agents) {
      if (
        !agentUsageRead(agent) ||
        agent.cost_withheld ||
        hasLegacyZero(agent) ||
        (agent.cost_unpriced_requests !== undefined &&
          agent.cost_unpriced_requests !== 0) ||
        agent.estimated_cost == null
      ) {
        this.subscriptionEstimates.delete(agent.id);
      } else if (this.hasSubscriptionEstimate(agent)) {
        // Retain the entire previous calculation; never add stale subscription
        // pricing to fresh metered spend from a partial response.
        this.subscriptionEstimates.set(
          agent.id,
          subscriptionEstimate(agent.estimated_cost, agent.subscription_usage)
        );
      }
    }
  }

  private loadAgents(passive = false): Promise<void> {
    return this.activity.run(() => this.readAgents(passive));
  }

  /** Reads the first page, or as many agents again as are loaded. */
  private async readLoadedAgents(
    params: ManagedAgentListParams,
    loaded: number
  ): Promise<AccountManagedAgentListResponse> {
    const count = Math.max(params.limit ?? 50, loaded);
    const read = (offset: number) =>
      getAccountAgents({
        ...params,
        limit: Math.min(AGENT_PAGE_CAP, count - offset),
        ...(offset ? { offset } : {}),
      });
    const pages: AccountManagedAgentListResponse[] = [];
    let next = 0;
    const work = async (): Promise<void> => {
      while (next < count) {
        const offset = next;
        next += AGENT_PAGE_CAP;
        pages[offset / AGENT_PAGE_CAP] = await read(offset);
      }
    };
    await Promise.all(Array.from({ length: AGENT_REFRESH_READS }, work));
    // An older server can answer without items.
    if (!Array.isArray(pages[0]?.items)) return pages[0];

    const rows = new Map<string, ManagedAgentSummary>();
    let received = 0;
    for (const page of pages)
      for (const row of page.items) {
        received++;
        rows.set(row.id, row);
      }
    // Agents loaded while these reads were under way follow the others.
    const now = (loaded && this.agents?.items) || [];
    // Agents that became active between two reads move up the list. One that
    // is in two pages has pushed another out of both, which is not removed.
    const kept = received > rows.size ? now : now.slice(loaded);
    for (const row of kept) if (!rows.has(row.id)) rows.set(row.id, row);
    return { ...pages[0], items: [...rows.values()] };
  }

  private async readAgents(passive: boolean): Promise<void> {
    if (this.inventorySession) {
      const inventory =
        this.renderRoot.querySelector<AgentInventory>('agent-inventory');
      const totals = this.activity.totals(passive);
      if (passive) await inventory?.revalidate(totals);
      else inventory?.refresh();
      return;
    }
    const generation = ++this.agentsLoadGeneration;
    this.error = null;

    const params: ManagedAgentListParams = {
      limit: AGENT_PAGE_SIZE,
    };

    const selectedAgentKinds = this.agentKinds.filter((k) => k !== 'flows');
    const allAgentKindsSelected = AVAILABLE_AGENT_KINDS.every(
      (k) => k.value === 'flows' || selectedAgentKinds.includes(k.value)
    );
    let skipAgentsFetch = false;
    if (allAgentKindsSelected) {
      // Send no kind filter so the backend returns everything — including
      // agent kinds this UI does not know about yet. Sending an explicit
      // allowlist here is what once made `claude_desktop` agents invisible.
    } else if (selectedAgentKinds.length > 0) {
      params.agentKind = selectedAgentKinds.join(',');
    } else {
      // Every agent kind is hidden — nothing can match, so skip the agents
      // API call entirely and render the filtered-empty state locally.
      skipAgentsFetch = true;
    }
    // We handle the 'flows' display separately in frontend
    const includeFlows = this.agentKinds.includes('flows');
    let previousCanvasItems = this.getCanvasItems({ includeExiting: false });

    if (this.lastSeenAfter !== 'all') {
      const now = Date.now();
      let ms = 0;
      switch (this.lastSeenAfter) {
        case 'last_10_minutes':
          ms = 10 * 60 * 1000;
          break;
        case 'last_1_hour':
          ms = 60 * 60 * 1000;
          break;
        case 'last_24_hours':
          ms = 24 * 60 * 60 * 1000;
          break;
        case 'last_7_days':
          ms = 7 * 24 * 60 * 60 * 1000;
          break;
      }
      if (ms > 0) {
        params.lastSeenAfter = new Date(now - ms).toISOString();
      }
    }

    let queryPart = this.searchQuery.trim();
    if (queryPart) {
      const tags: Record<string, string> = {};
      let owner: string | undefined;

      const tagRegex = /tags?:([\w-]+(?:=[\w-]+)?)/g;
      // The list shows full names, so a value can be quoted.
      const ownerRegex = /owner:(?:"([^"]+)"|([^\s"]+))/g;

      let match;
      while ((match = tagRegex.exec(queryPart)) !== null) {
        const parts = match[1].split('=');
        tags[parts[0]] = parts[1] || 'true';
      }
      queryPart = queryPart.replace(tagRegex, '').trim();

      while ((match = ownerRegex.exec(queryPart)) !== null) {
        owner = match[1] ?? match[2];
      }
      queryPart = queryPart.replace(ownerRegex, '').trim();

      if (queryPart) params.query = queryPart;
      if (Object.keys(tags).length > 0) params.tags = JSON.stringify(tags);
      if (owner) params.owner = owner;
    }

    const queryKey = JSON.stringify({
      ...params,
      lastSeenAfter: this.lastSeenAfter,
      skipAgentsFetch,
    });
    const sameQuery = queryKey === this.lastAgentQueryKey;
    // A live refresh reads every page the reader has loaded again, so rows
    // do not vanish on an update.
    const loaded = (sameQuery && this.agents?.items.length) || 0;
    this.settleMoreAgents();
    this.lastAgentQueryKey = queryKey;
    if (!sameQuery) {
      this.agents = null;
      this.flows = [];
      this.showingAgentSnapshot = false;
    } else if (this.agents && !this.access?.canSpend) {
      this.clearListSpend();
    }
    this.loading = true;

    // Free-text queries and shifting last-seen cutoffs have no disk snapshot.
    const filter =
      !skipAgentsFetch &&
      !this.searchQuery.trim() &&
      this.lastSeenAfter === 'all'
        ? params.agentKind || 'all'
        : null;
    const snapshotKey = filter && AGENT_SNAPSHOT_PREFIX + filter;
    const previousScope = this.access?.scope;
    const flowCache = currentConsoleSession()?.cache;
    const access = this.checkAccess(generation);
    const isCurrent = () => generation === this.agentsLoadGeneration;

    const onFlowError = async (error: unknown): Promise<FlowSummary[]> => {
      if (!isCurrent()) return [];
      if (!(error instanceof ApiError) || ![401, 403].includes(error.status))
        return this.flows;

      // The managed page may still be pending. Drop refused Flows from both
      // the running exits and the items that could start exiting on its return.
      this.flows = [];
      previousCanvasItems = previousCanvasItems.filter(
        (item) => 'display_name' in item
      );
      for (const [id, item] of this.exitingCanvasItems) {
        if (!('display_name' in item)) this.exitingCanvasItems.delete(id);
      }
      this.agentTable.data = this.agentTable.data.filter((row) => !row.isFlow);
      this.initializeNodePositions(false);

      // Returning to Flows must not paint a refused page while it refreshes.
      flowCache?.invalidateList('flows');

      // A verified scope can retire saved ranges during a profile refresh.
      // On first load wait for the scope of this read and recheck its generation.
      const scope = previousScope ?? (await access).scope;
      if (isCurrent()) removeFlowSnapshots(scope);
      return [];
    };

    let received = false;
    if (snapshotKey)
      void access.then(({ scope, canList, canSpend }) => {
        if (received || !isCurrent() || !canList || this.agents) return;
        const snapshot = readConsoleSnapshot<AccountManagedAgentListResponse>(
          scope,
          snapshotKey
        );
        if (!Array.isArray(snapshot?.items) || !snapshot.items.length) return;
        const items = snapshot.items.map((row) =>
          visibleAgent({ ...row, ...uncheckedSpend }, canSpend)
        );
        this.agents = { ...snapshot, items };
        // Never renew a saved page on a failed refresh.
        if (
          snapshot.items.some(
            (row) =>
              row.estimated_cost != null || row.subscription_usage != null
          )
        )
          forgetAgentSnapshots(scope);
        this.showingAgentSnapshot = true;
        this.loading = false;
        this.initializeNodePositions(false);
      });

    try {
      // Agent list first — gateway summary is refreshed separately so it never
      // blocks first paint (cached value may already be showing).
      const emptyAgentsData: AccountManagedAgentListResponse = {
        query: params.query ?? null,
        agent_kind: null,
        last_seen_after: params.lastSeenAfter ?? null,
        status: 'all',
        total: 0,
        limit: params.limit ?? 50,
        offset: 0,
        items: [],
      };
      this.lastAgentListParams = skipAgentsFetch ? null : { ...params };
      const firstPage = skipAgentsFetch
        ? Promise.resolve(emptyAgentsData)
        : this.readLoadedAgents(params, loaded);
      void getAIModels()
        .then((models) => {
          if (generation === this.agentsLoadGeneration) this.aiModels = models;
        })
        .catch(() => undefined);
      void getFeatures()
        .then((data) => {
          if (generation !== this.agentsLoadGeneration) return;
          this.featureFlags = data.features || {};
          this.computeFeatureEnabled = !!this.featureFlags['compute'];
          this.edition = editionOf(data);
        })
        .catch(() => undefined);
      void this.fetchUsers()
        .then((users) => {
          if (generation === this.agentsLoadGeneration)
            this.availableUsers = users;
        })
        .catch(() => undefined);
      const [agentsData, flowsData] = await Promise.all([
        firstPage.then(async (page) => {
          // A page without items (an older server, a partial stub) is an
          // empty page. Every count below reads items.length, and one
          // missing array used to crash the whole render.
          const { scope, canList, canSpend } = await access;
          const items = Array.isArray(page?.items) ? page.items : [];
          const data = {
            ...page,
            items: items.map((row) => visibleAgent(row, canSpend)),
          };
          if (isCurrent()) {
            received = true;
            this.showingAgentSnapshot = false;
            if (!canList || !canSpend || items.some((row) => row.cost_withheld))
              forgetAgentSnapshots(scope);
            if (snapshotKey && filter && canList) {
              if (items.length)
                writeConsoleSnapshot(
                  scope,
                  snapshotKey,
                  agentListSnapshot(data)
                );
              else forgetAgentSnapshots(scope, filter);
            }
            this.rememberSubscriptionEstimates(data.items);
            this.agents = data;
            this.moreAgentsFailed = this.moreAgentsEnded = false;
            this.loading = false;
            this.initializeNodePositions(false);
          }
          return data;
        }),
        includeFlows
          ? getFlowSummaries({ includeStats: true }).catch(onFlowError)
          : Promise.resolve([]),
      ]);
      if (generation !== this.agentsLoadGeneration) return;
      void this.refreshGatewaySummary();

      // Registration can precede credential delivery. Keep the wizard open
      // until the user finishes, even when a fleet refresh finds new agents.
      // Only a first visit with no agents at all opens the wizard. A filter
      // that matches nothing (a kind hidden last time, a search) is not "no
      // agents": it gets the filtered empty state instead.
      if (
        !this.extensionsPage &&
        !this.hasAutoOpenedOnboarding &&
        !this.agentFiltersActive &&
        (agentsData.total ?? 0) === 0 &&
        agentsData.items.length === 0
      ) {
        this.showOnboardingDialog = true;
        this.hasAutoOpenedOnboarding = true;
      }

      // Filter flows locally if lastSeenAfter is set (since backend getFlows doesn't support it)
      let activeFlows = this.withheldFlows(
        includeFlows
          ? Array.isArray(flowsData)
            ? flowsData
            : (flowsData as any).items || []
          : []
      );

      // Filter flows locally by query
      if (params.query) {
        const lowerQuery = params.query.toLowerCase();
        activeFlows = activeFlows.filter(
          (f: any) =>
            (f.name && f.name.toLowerCase().includes(lowerQuery)) ||
            (f.description && f.description.toLowerCase().includes(lowerQuery))
        );
      }

      if (this.lastSeenAfter !== 'all') {
        const now = Date.now();
        let ms = 0;
        switch (this.lastSeenAfter) {
          case 'last_10_minutes':
            ms = 10 * 60 * 1000;
            break;
          case 'last_1_hour':
            ms = 60 * 60 * 1000;
            break;
          case 'last_24_hours':
            ms = 24 * 60 * 60 * 1000;
            break;
          case 'last_7_days':
            ms = 7 * 24 * 60 * 60 * 1000;
            break;
        }
        this.flows = activeFlows.filter((f: any) => {
          const t = parseUTCDate(
            f.execution_stats?.last_seen_at || f.created_at
          ).getTime();
          return now - t <= ms;
        });
      } else {
        this.flows = activeFlows;
      }

      this.updateCanvasItemTransitions(
        this.getCanvasItems({ includeExiting: false }),
        this.access?.canSpend ? previousCanvasItems : []
      );

      const items = this.getCanvasItems({ includeExiting: false });
      const currentAgentIds = items.map((item) => item.id).sort();
      const hasMembershipChanged =
        this.previousAgentIds !== null &&
        (currentAgentIds.length !== this.previousAgentIds.length ||
          JSON.stringify(currentAgentIds) !==
            JSON.stringify(this.previousAgentIds));

      if (hasMembershipChanged) {
        // Membership changed (agent added/removed). Trigger a full view reset.
        this.resetView();
      } else {
        this.initializeNodePositions(false);
      }
      this.previousAgentIds = currentAgentIds;
    } catch (error) {
      if (generation !== this.agentsLoadGeneration) return;
      if (error instanceof ApiError && [401, 403].includes(error.status)) {
        received = true;
        await access;
        if (!isCurrent()) return;
        this.discardDeniedPage();
      } else this.clearListSpend();
      console.error('Failed to load managed agents or gateway summary:', error);
      this.error =
        error instanceof Error
          ? error.message
          : 'Failed to load managed agents or gateway summary';
    } finally {
      if (generation === this.agentsLoadGeneration) this.loading = false;
    }
  }

  private initializeNodePositions(forceReset = false, appendPage = false) {
    if (!this.agents) return;
    const items = this.getCanvasItems({ includeExiting: false });

    // Detect if agents were added or removed to trigger a layout reset
    const currentAgentIds = [...items.map((item) => item.id)].sort();
    const hasMembershipChanged =
      this.previousAgentIds !== null &&
      (currentAgentIds.length !== this.previousAgentIds.length ||
        JSON.stringify(currentAgentIds) !==
          JSON.stringify(this.previousAgentIds));

    if (hasMembershipChanged && !appendPage) {
      forceReset = true;
    }

    // Always update the tracking list
    this.previousAgentIds = currentAgentIds;

    // Sort items by last active timestamp descending so active nodes get closer slots
    items.sort((a, b) => {
      const aTime = parseUTCDate(
        a.execution_stats?.last_seen_at ||
          a.last_seen_at ||
          a.created_at ||
          '1970-01-01T00:00:00Z'
      ).getTime();
      const bTime = parseUTCDate(
        b.execution_stats?.last_seen_at ||
          b.last_seen_at ||
          b.created_at ||
          '1970-01-01T00:00:00Z'
      ).getTime();
      if (bTime !== aTime) {
        return bTime - aTime;
      }
      return a.id.localeCompare(b.id);
    });
    let newPositions = forceReset ? {} : { ...this.nodePositions };

    // Clean up any stale positions for items that are no longer active
    const activeIds = new Set(items.map((item) => item.id));
    let cleanedAny = false;
    for (const key of Object.keys(newPositions)) {
      if (!activeIds.has(key)) {
        delete newPositions[key];
        cleanedAny = true;
      }
    }

    if (cleanedAny) {
      this.nodePositions = newPositions;
      localStorage.setItem(
        'preloop.agents.canvas_positions',
        JSON.stringify(newPositions)
      );
    }

    const compactStaleLayout = false;
    const lopsidedCompactLayout = false;
    // Compact-layout resets are currently disabled; keep the flags for a
    // future opt-in path without leaving a permanently-false branch.
    void compactStaleLayout;
    void lopsidedCompactLayout;

    const unpositionedAgents = items.filter((a) => !newPositions[a.id]);

    // If nothing to position and not forcing reset, do nothing
    if (!forceReset && unpositionedAgents.length === 0) {
      if (!this.hasLoadedPositions) {
        requestAnimationFrame(() => {
          const success = this.fitViewportToPositions(newPositions);
          if (success) {
            this.hasLoadedPositions = true;
          }
        });
      }
      return;
    }

    const isFirstTime = Object.keys(newPositions).length === 0;
    const isFullLayout = forceReset || isFirstTime;

    if (appendPage) {
      // Preserve dragged nodes. The generated slots never overlap each
      // other, so only check them against the previous pages.
      const occupied = Object.values(newPositions);
      const stepX = CANVAS_CARD_HALF_WIDTH * 2 + CANVAS_CARD_GAP;
      const stepY = CANVAS_CARD_HALF_HEIGHT * 2 + CANVAS_CARD_GAP;
      let count = items.length + 16;
      let free: Array<{ x: number; y: number }>;
      do {
        free = this.getCompactCanvasCandidates(count, items.length).filter(
          (slot) =>
            !occupied.some(
              (pos) =>
                Math.abs(pos.x - slot.x) < stepX &&
                Math.abs(pos.y - slot.y) < stepY
            )
        );
        count *= 2;
      } while (free.length < unpositionedAgents.length);
      unpositionedAgents.forEach((agent, index) => {
        newPositions[agent.id] = free[index];
      });
    } else if (isFullLayout) {
      // Recompute the entire layout to fit the canvas viewport.
      newPositions = this.computeFittedLayout(items);
    } else {
      unpositionedAgents.forEach((agent) => {
        newPositions[agent.id] = this.findBestBlankCanvasPosition(newPositions);
      });
    }

    localStorage.setItem(
      'preloop.agents.canvas_positions',
      JSON.stringify(newPositions)
    );
    localStorage.setItem(
      'preloop.agents.canvas_layout_version',
      CANVAS_LAYOUT_VERSION
    );
    if (appendPage) {
      // Nothing moved. Avoid animating every node and resetting pan/zoom.
      if (this.animatePositionFrameId !== null) {
        cancelAnimationFrame(this.animatePositionFrameId);
        this.animatePositionFrameId = null;
      }
      this.nodePositions = newPositions;
      return;
    }
    this.animateNodePositions(newPositions);

    requestAnimationFrame(() => {
      const success = this.fitViewportToPositions(newPositions);
      if (success) {
        this.hasLoadedPositions = true;
      }
    });
  }

  private getCanvasItems(options: { includeExiting?: boolean } = {}) {
    const currentItems = [
      ...(this.agents?.items || []).filter(
        (agent: any) =>
          !this.flows.some((flow: any) => flow.id === agent.session_source_id)
      ),
      ...this.flows,
    ];
    if (!options.includeExiting || this.exitingCanvasItems.size === 0) {
      return currentItems;
    }
    const currentIds = new Set(currentItems.map((item: any) => item.id));
    return [
      ...currentItems,
      ...Array.from(this.exitingCanvasItems.values()).filter(
        (item: any) => !currentIds.has(item.id)
      ),
    ];
  }

  private updateCanvasItemTransitions(
    currentItems: any[],
    previousItems: any[]
  ) {
    const currentIds = new Set(currentItems.map((item: any) => item.id));
    const previousItemsById = new Map(
      previousItems.map((item: any) => [item.id, item])
    );
    const previousIds = new Set(previousItemsById.keys());

    for (const item of currentItems) {
      if (!previousIds.has(item.id)) {
        this.markNodeAnimation(item.id, 'entering', 280);
      }
      this.exitingCanvasItems.delete(item.id);
    }

    for (const previousId of previousIds) {
      if (
        currentIds.has(previousId) ||
        this.exitingCanvasItems.has(previousId)
      ) {
        continue;
      }
      const previousItem = previousItemsById.get(previousId);
      if (!previousItem) continue;
      this.exitingCanvasItems.set(previousId, previousItem);
      this.markNodeAnimation(previousId, 'exiting', 260, () => {
        this.exitingCanvasItems.delete(previousId);
        const { [previousId]: _removed, ...rest } = this.nodeAnimationState;
        this.nodeAnimationState = rest;
        this.requestUpdate();
      });
    }
  }

  private markNodeAnimation(
    id: string,
    state: 'entering' | 'exiting',
    durationMs: number,
    onDone?: () => void
  ) {
    const existing = this.nodeAnimationTimers.get(id);
    if (existing !== undefined) {
      window.clearTimeout(existing);
    }
    this.nodeAnimationState = { ...this.nodeAnimationState, [id]: state };
    const timer = window.setTimeout(() => {
      this.nodeAnimationTimers.delete(id);
      if (onDone) {
        onDone();
        return;
      }
      const { [id]: _removed, ...rest } = this.nodeAnimationState;
      this.nodeAnimationState = rest;
    }, durationMs);
    this.nodeAnimationTimers.set(id, timer);
  }

  private findBestBlankCanvasPosition(
    positions: Record<string, { x: number; y: number }>
  ): { x: number; y: number } {
    const stepX = CANVAS_CARD_HALF_WIDTH * 2 + CANVAS_CARD_GAP;
    const stepY = CANVAS_CARD_HALF_HEIGHT * 2 + CANVAS_CARD_GAP;
    const occupied = Object.values(positions);
    const candidates = this.getCompactCanvasCandidates(
      occupied.length + 12,
      occupied.length + 1
    ).sort(
      (a, b) =>
        this.canvasCandidateScore(a, occupied) -
        this.canvasCandidateScore(b, occupied)
    );

    return (
      candidates.find(
        (candidate) =>
          !occupied.some(
            (pos) =>
              Math.abs(pos.x - candidate.x) < stepX &&
              Math.abs(pos.y - candidate.y) < stepY
          )
      ) || { x: 360 + occupied.length * 42, y: 280 }
    );
  }

  private canvasCandidateScore(
    candidate: { x: number; y: number },
    occupied: Array<{ x: number; y: number }>
  ): number {
    const distanceFromGateway = Math.hypot(candidate.x, candidate.y);
    if (occupied.length === 0) return distanceFromGateway;
    const nearest = Math.min(
      ...occupied.map((pos) =>
        Math.hypot(pos.x - candidate.x, pos.y - candidate.y)
      )
    );
    return distanceFromGateway - nearest * 0.08;
  }

  private getCompactCanvasCandidates(
    desiredCount: number,
    visibleCount = desiredCount
  ): Array<{ x: number; y: number }> {
    const candidates: Array<{ x: number; y: number }> = [];
    const minDx = 2 * CANVAS_CARD_HALF_WIDTH + CANVAS_CARD_GAP;
    const minDy = 2 * CANVAS_CARD_HALF_HEIGHT + CANVAS_CARD_GAP;
    const aspect = minDx / minDy;

    const minRFromGateway = 240; // Safe distance to avoid overlapping gateway

    let remainingVisible = visibleCount > 0 ? visibleCount : desiredCount;
    let layerIdx = 0;
    let prevR = 0;

    while (candidates.length < desiredCount) {
      let N = remainingVisible > 0 ? Math.min(8, remainingVisible) : 8;
      if (layerIdx === 0 && visibleCount > 1) {
        N = Math.max(6, N);
      }
      remainingVisible -= N;

      let R = layerIdx === 0 ? minRFromGateway : prevR + minDy;

      while (true) {
        let overlap = false;
        const currentLayerPts: Array<{ x: number; y: number }> = [];
        const thetaOffset = -Math.PI / 2;

        for (let i = 0; i < N; i++) {
          const theta = thetaOffset + (2 * Math.PI * i) / N;
          currentLayerPts.push({
            x: Math.round(R * aspect * Math.cos(theta)),
            y: Math.round(R * Math.sin(theta)),
          });
        }

        // Same-layer overlap check
        for (let i = 0; i < N; i++) {
          for (let j = i + 1; j < N; j++) {
            if (
              Math.abs(currentLayerPts[i].x - currentLayerPts[j].x) < minDx &&
              Math.abs(currentLayerPts[i].y - currentLayerPts[j].y) < minDy
            ) {
              overlap = true;
              break;
            }
          }
          if (overlap) break;
        }

        // Cross-layer overlap check
        if (!overlap) {
          for (const pt of currentLayerPts) {
            for (const cand of candidates) {
              if (
                Math.abs(cand.x - pt.x) < minDx &&
                Math.abs(cand.y - pt.y) < minDy
              ) {
                overlap = true;
                break;
              }
            }
            if (overlap) break;
          }
        }

        if (!overlap) {
          for (const pt of currentLayerPts) {
            candidates.push(pt);
          }
          prevR = R;
          break;
        }

        R += 10;
      }

      layerIdx++;
    }

    // If we have fewer items than candidates in the first layer, distribute them better
    if (layerIdx === 1 && candidates.length > desiredCount) {
      const distributed: Array<{ x: number; y: number }> = [];
      const step = candidates.length / desiredCount;
      for (let i = 0; i < desiredCount; i++) {
        distributed.push(candidates[Math.floor(i * step)]);
      }
      return distributed;
    }

    return candidates.slice(0, desiredCount);
  }

  private shouldCompactCanvasLayout(
    items: Array<{ id: string }>,
    positions: Record<string, { x: number; y: number }>
  ): boolean {
    if (items.length === 0) return false;
    const positionedItems = items.filter((item) => positions[item.id]);
    if (positionedItems.length === 0) return false;

    let maxDistance = 0;
    for (const item of positionedItems) {
      const pos = positions[item.id];
      maxDistance = Math.max(maxDistance, Math.hypot(pos.x, pos.y));
    }

    const compactCandidates = this.getCompactCanvasCandidates(
      positionedItems.length,
      positionedItems.length
    );
    const expectedMaxDistance = Math.max(
      ...compactCandidates
        .slice(0, Math.max(positionedItems.length, 1))
        .map((pos) => Math.hypot(pos.x, pos.y))
    );

    return maxDistance > expectedMaxDistance + 220;
  }

  private shouldRebalanceCompactCanvasLayout(
    items: Array<{ id: string }>,
    positions: Record<string, { x: number; y: number }>
  ): boolean {
    if (items.length < 4) return false;
    const positionedItems = items.filter((item) => positions[item.id]);
    if (positionedItems.length !== items.length) return false;

    let leftCount = 0;
    let rightCount = 0;
    let topCount = 0;
    let bottomCount = 0;
    let maxDistance = 0;
    for (const item of positionedItems) {
      const pos = positions[item.id];
      if (pos.x < -40) leftCount += 1;
      if (pos.x > 40) rightCount += 1;
      if (pos.y < -40) topCount += 1;
      if (pos.y > 40) bottomCount += 1;
      maxDistance = Math.max(maxDistance, Math.hypot(pos.x, pos.y));
    }

    // Only auto-rebalance compact generated layouts. Very distant layouts are
    // likely hand-arranged by the user and should be left alone.
    return (
      (Math.abs(leftCount - rightCount) > 1 ||
        Math.abs(topCount - bottomCount) > 2) &&
      maxDistance < 1400
    );
  }

  private computeFittedLayout(
    items: Array<{ id: string }>
  ): Record<string, { x: number; y: number }> {
    const positions: Record<string, { x: number; y: number }> = {};
    if (items.length === 0) return positions;

    // Candidates never overlap each other, so each item takes the next one.
    // Searching for it compared every pair again for every item, on every
    // page of agents, in list and cards too.
    const candidates = this.getCompactCanvasCandidates(
      items.length + 16,
      items.length
    );
    items.forEach((item, index) => {
      positions[item.id] = candidates[index];
    });

    return positions;
  }

  /**
   * Adjust the viewport's scale/translate so every node in `positions`
   * is visible with a comfortable margin. Allow a modest auto-zoom on
   * roomy canvases so small fleets stay readable in marketing captures
   * and day-to-day use.
   */
  private fitViewportToPositions(
    positions: Record<string, { x: number; y: number }>
  ): boolean {
    const viewport = this.shadowRoot?.querySelector(
      '.canvas-viewport'
    ) as HTMLElement | null;
    const bounds = viewport?.getBoundingClientRect();
    if (!bounds || bounds.width === 0 || bounds.height === 0) return false;

    const items = this.getCanvasItems({ includeExiting: false });
    const itemMap = new Map(items.map((item) => [item.id, item]));
    const ids = Object.keys(positions).filter((id) => itemMap.has(id));

    if (ids.length === 0) {
      this.scale = 1;
      this.translateX = bounds.width / 2;
      this.translateY = bounds.height / 2;
      return true;
    }

    const getTimestamp = (id: string) => {
      const item = itemMap.get(id);
      if (!item) return 0;
      return parseUTCDate(
        item.execution_stats?.last_seen_at ||
          item.last_seen_at ||
          item.created_at ||
          0
      ).getTime();
    };

    const sortedIds = ids
      .filter((id) => positions[id])
      .sort((a, b) => getTimestamp(b) - getTimestamp(a));

    const MIN_READABLE_SCALE = 0.75;
    const MIN_ITEMS_TO_FIT = Math.min(sortedIds.length, 6);

    let targetScale = 0.5;
    let finalMinY = 0;
    let finalMaxY = 0;

    for (let k = sortedIds.length; k >= MIN_ITEMS_TO_FIT; k--) {
      const subsetIds = sortedIds.slice(0, k);

      let minX = 0;
      let maxX = 0;
      let minY = 0;
      let maxY = 0;
      for (const id of subsetIds) {
        const pos = positions[id];
        if (pos.x < minX) minX = pos.x;
        if (pos.x > maxX) maxX = pos.x;
        if (pos.y < minY) minY = pos.y;
        if (pos.y > maxY) maxY = pos.y;
      }

      const cardHalfW = CANVAS_CARD_HALF_WIDTH;
      const cardHalfH = CANVAS_CARD_HALF_HEIGHT;
      // Margins keep the outermost cards clear of the viewport edges and of
      // the two overlays: the zoom controls at the top right and the legend
      // at the bottom left. Without them the rightmost card was clipped by
      // the container's `overflow: hidden`.
      const sideMargin = 96;
      const topMargin = 88;
      const bottomMargin = 88;

      const paddedMinX = minX - (cardHalfW + sideMargin);
      const paddedMaxX = maxX + (cardHalfW + sideMargin);
      const paddedMinY = minY - (cardHalfH + topMargin);
      const paddedMaxY = maxY + (cardHalfH + bottomMargin);

      const halfWidth = Math.max(Math.abs(paddedMinX), Math.abs(paddedMaxX), 1);
      const scaleX = bounds.width / 2 / halfWidth;
      const contentHeight = Math.max(paddedMaxY - paddedMinY, 1);
      const scaleY = bounds.height / contentHeight;

      const maxAutoScale = 1.25;
      const currentScale = Math.min(scaleX, scaleY, maxAutoScale);

      if (currentScale >= MIN_READABLE_SCALE || k === MIN_ITEMS_TO_FIT) {
        targetScale = currentScale;
        finalMinY = paddedMinY;
        finalMaxY = paddedMaxY;
        break;
      }
    }

    this.scale = targetScale;
    this.translateX = bounds.width / 2;
    const contentCenterY = (finalMinY + finalMaxY) / 2;
    this.translateY = bounds.height / 2 - contentCenterY * targetScale;
    return true;
  }

  private animatePositionFrameId: number | null = null;

  private animateNodePositions(
    targetPositions: Record<string, { x: number; y: number }>
  ) {
    if (this.animatePositionFrameId) {
      cancelAnimationFrame(this.animatePositionFrameId);
    }

    const startPositions = { ...this.nodePositions };
    const startTime = performance.now();
    const duration = 600;

    const easeOutCubic = (t: number) => 1 - Math.pow(1 - t, 3);

    const animate = (time: number) => {
      const elapsed = time - startTime;
      const progress = Math.min(elapsed / duration, 1);
      const ease = easeOutCubic(progress);

      const currentPositions: Record<string, { x: number; y: number }> = {};
      let allDone = progress >= 1;

      for (const id in targetPositions) {
        const target = targetPositions[id];
        const start = startPositions[id] || target;
        currentPositions[id] = {
          x: start.x + (target.x - start.x) * ease,
          y: start.y + (target.y - start.y) * ease,
        };
      }

      this.nodePositions = currentPositions;

      if (!allDone) {
        this.animatePositionFrameId = requestAnimationFrame(animate);
      } else {
        this.animatePositionFrameId = null;
        this.nodePositions = targetPositions; // ensure exact final values
      }
    };

    this.animatePositionFrameId = requestAnimationFrame(animate);
  }

  private handleSearchChange(event: CustomEvent<{ value: string }>): void {
    this.searchQuery = event.detail.value;
    this.restoreListPosition = null;
    this.syncListFilters();

    window.clearTimeout(this.searchTimer);
    this.searchTimer = window.setTimeout(() => {
      this.searchTimer = undefined;
      void this.loadAgents();
    }, 400);
  }

  private handleAgentKindChange(kind: string, checked: boolean): void {
    if (kind === 'all') {
      this.agentKinds = checked
        ? AVAILABLE_AGENT_KINDS.map((k) => k.value)
        : [];
    } else {
      let updated = [...this.agentKinds];
      if (checked) {
        if (!updated.includes(kind)) updated.push(kind);
      } else {
        updated = updated.filter((k) => k !== kind);
      }
      this.agentKinds = updated;
    }

    persistAgentKinds(this.agentKinds);
    this.syncListFilters();
    void this.loadAgents();
  }

  private handleLastSeenAfterChange(event: Event): void {
    const target = event.target as HTMLSelectElement;
    this.lastSeenAfter = target.value || 'all';
    this.syncListFilters();
    void this.loadAgents();
  }

  private getSourceLabel(sourceType: string | null | undefined): string {
    return getAgentSourceLabel(sourceType);
  }

  /**
   * Timestamps on this page read as "4d ago", with the exact instant on hover.
   * A wall of absolute datetimes tells you nothing at a glance about which
   * agent went quiet yesterday and which one went quiet in March.
   */
  private renderRelativeTimestamp(
    value: string | null | undefined,
    count: number | null | undefined,
    className = ''
  ): TemplateResult {
    const time = lastSeenTime(value, count);
    const title = lastSeenTitle(time);
    if (time === undefined) return unavailableMetric(title, className);
    return html`<span class=${className} title=${title}
      >${
        value
          ? formatRelativeTime(value, undefined, {
              maxRelativeDays: RELATIVE_TIME_DAYS,
            })
          : 'Never'
      }</span
    >`;
  }

  private getOnboardingVariant(agent: ManagedAgentSummary): string {
    if (agent.onboarding_state === 'fully_onboarded') return 'success';
    if (agent.onboarding_state === 'mcp_proxy_only') return 'warning';
    if (agent.onboarding_state === 'gateway_only') return 'warning';
    if (agent.onboarding_state === WAITING_FOR_LOCAL_CONFIG) return 'warning';
    return 'neutral';
  }

  private getOnboardingLabel(agent: ManagedAgentSummary): string {
    if (agent.onboarding_state === 'organization_managed')
      return ORGANIZATION_MANAGED.label;
    if (agent.onboarding_state === 'fully_onboarded') return 'Fully onboarded';
    if (agent.onboarding_state === 'mcp_proxy_only') {
      return agent.model_routing_disabled ? OWN_MODEL_LOGIN_LABEL : 'MCP only';
    }
    if (agent.onboarding_state === 'gateway_only') return 'Gateway only';
    if (agent.onboarding_state === WAITING_FOR_LOCAL_CONFIG) {
      return WAITING_FOR_LOCAL_CONFIG_LABEL;
    }
    return 'Incomplete';
  }

  private getOnboardingDescription(agent: ManagedAgentSummary): string {
    if (agent.onboarding_state === 'organization_managed')
      return ORGANIZATION_MANAGED.tooltip;
    if (agent.total_requests > 0) return '';
    if (agent.onboarding_state === 'fully_onboarded') {
      return 'Tool calls and model traffic both flow through Preloop.';
    }
    if (
      agent.onboarding_state === 'mcp_proxy_only' &&
      agent.model_routing_disabled
    ) {
      return "Tool calls flow through Preloop; model calls use the agent's own login, as chosen at onboarding.";
    }
    if (agent.onboarding_state === 'mcp_proxy_only') {
      return 'Tool calls flow through Preloop, but model traffic is still direct.';
    }
    if (agent.onboarding_state === 'gateway_only') {
      return 'Model traffic flows through Preloop, but MCP tool traffic is still direct.';
    }
    if (agent.onboarding_state === WAITING_FOR_LOCAL_CONFIG) {
      return 'Waiting for local configuration: open the agent for the change to apply.';
    }
    return 'This agent is not fully managed by Preloop yet.';
  }

  private isMcpConfigured(agent: ManagedAgentSummary): boolean {
    return !!agent.mcp_proxy_configured;
  }

  private isModelConfigured(agent: ManagedAgentSummary): boolean {
    return !!agent.model_gateway_configured;
  }

  private getLiveValidationVariant(agent: ManagedAgentSummary): string {
    if (!agent.live_validation_supported) return 'neutral';
    if (agent.live_validation_status === 'passed') return 'success';
    if (agent.live_validation_status === 'failed') return 'danger';
    if (agent.live_validation_status === 'timeout') return 'warning';
    if (agent.live_validation_status === 'throttled') return 'warning';
    if (agent.live_validation_status === 'not_run') return 'neutral';
    return 'warning';
  }

  private getLiveValidationLabel(agent: ManagedAgentSummary): string {
    if (!agent.live_validation_supported) return 'No live check';
    if (agent.live_validation_status === 'passed') return 'Live validated';
    if (agent.live_validation_status === 'failed') return 'Live check failed';
    if (agent.live_validation_status === 'usage_pending')
      return 'Gateway responded, usage unverified';
    if (agent.live_validation_status === 'timeout')
      return 'Live check timed out, unverified';
    if (agent.live_validation_status === 'throttled')
      return 'Live check throttled, unverified';
    if (agent.live_validation_status === 'upstream_unavailable')
      return 'Upstream refused, unverified';
    // ``not_run`` means the CLI was never invoked with ``--live-validate`` —
    // it's an opt-in step, not a check that's currently in flight.
    if (agent.live_validation_status === 'not_run') return 'Live check not run';
    return 'Live check pending';
  }

  private extractPreviewFromRequest(
    request: any
  ): { text: string; source: string } | null {
    debugLog(
      '[Canvas] extractPreviewFromRequest parsing API JSON Payload',
      request
    );
    let text = '';

    const messages = request.messages || request.input || [];
    if (Array.isArray(messages) && messages.length > 0) {
      const lastItem: any = messages[messages.length - 1];
      if (lastItem.role === 'assistant' && Array.isArray(lastItem.content)) {
        const toolUsePart = lastItem.content.find(
          (part: any) => part.type === 'tool_use' || part.type === 'tool_call'
        );
        if (toolUsePart) {
          debugLog(
            '[Canvas] extractPreviewFromRequest found tool use:',
            toolUsePart.name
          );
          return { text: `Running: ${toolUsePart.name}`, source: 'Tool' };
        }
      }

      // Find the last non-assistant message or just the last message
      const userMsg = [...messages]
        .reverse()
        .find((m: any) => m.role === 'user');
      const lastMsg: any = userMsg || lastItem;
      if (lastMsg.content) {
        if (Array.isArray(lastMsg.content)) {
          const textPart = lastMsg.content.find(
            (part: any) => part.type === 'text' || part.type === 'input_text'
          );
          text = textPart ? textPart.text : JSON.stringify(lastMsg.content);
        } else if (typeof lastMsg.content === 'string') {
          text = lastMsg.content;
        } else {
          text = JSON.stringify(lastMsg.content);
        }
      }
    } else if (request.prompt) {
      text =
        typeof request.prompt === 'string'
          ? request.prompt
          : JSON.stringify(request.prompt);
    }

    if (text) {
      debugLog(
        '[Canvas] extractPreviewFromRequest resolving bubble display:',
        text.substring(0, 50) + '...'
      );
      return { text: text.substring(0, 300), source: 'User' };
    }
    return null;
  }

  private extractPreviewFromGatewayResponse(
    response: any
  ): { text: string; source: string } | null {
    if (!response || typeof response !== 'object') return null;

    const choiceMessage = response.choices?.[0]?.message;
    const choiceText =
      typeof choiceMessage?.content === 'string'
        ? choiceMessage.content
        : this.extractTextFromContentParts(choiceMessage?.content);
    if (choiceText) {
      return { text: choiceText.substring(0, 300), source: 'AI Model' };
    }

    if (
      typeof response.output_text === 'string' &&
      response.output_text.trim()
    ) {
      return {
        text: response.output_text.substring(0, 300),
        source: 'AI Model',
      };
    }

    const outputText = this.extractTextFromContentParts(response.output);
    if (outputText) {
      return { text: outputText.substring(0, 300), source: 'AI Model' };
    }

    return null;
  }

  private extractTextFromContentParts(content: any): string {
    if (typeof content === 'string') return content;
    if (!Array.isArray(content)) return '';

    const fragments: string[] = [];
    for (const item of content) {
      if (typeof item === 'string') {
        fragments.push(item);
      } else if (item && typeof item === 'object') {
        const itemRecord = item as Record<string, any>;
        if (typeof itemRecord.text === 'string') {
          fragments.push(itemRecord.text);
        } else if (typeof itemRecord.content === 'string') {
          fragments.push(itemRecord.content);
        } else if (Array.isArray(itemRecord.content)) {
          const nested = this.extractTextFromContentParts(itemRecord.content);
          if (nested) fragments.push(nested);
        }
      }
    }
    return fragments.join('\n').trim();
  }

  private enqueueBubble(agentId: string, text: string, source: string) {
    if (!text || !text.trim()) return;

    const state = this.liveActivity[agentId] || {
      modelCalls: 0,
      toolCalls: 0,
      lastActivityAt: null,
    };

    const isVisible =
      state.currentBubble && Date.now() - state.currentBubble.timestamp < 6000;
    const isDuplicate =
      (isVisible && state.currentBubble?.text === text) ||
      state.messageQueue?.some((b: any) => b.text === text);
    if (isDuplicate) return;

    const bubble = { text, source, timestamp: Date.now() };

    const nextState = {
      ...state,
      messageQueue: [...(state.messageQueue || []), bubble],
    };
    this.liveActivity = { ...this.liveActivity, [agentId]: nextState };

    this.processBubbleQueue(agentId);
  }

  private processBubbleQueue(agentId: string) {
    const state = this.liveActivity[agentId];
    if (!state) return;

    if (
      state.currentBubble &&
      Date.now() - state.currentBubble.timestamp < 2400
    ) {
      if ((state.messageQueue || []).length > 0 && !state.processTimeoutId) {
        const timeoutId = setTimeout(() => {
          this.liveActivity[agentId].processTimeoutId = null;
          this.processBubbleQueue(agentId);
        }, 2500);
        this.liveActivity = {
          ...this.liveActivity,
          [agentId]: { ...state, processTimeoutId: timeoutId as any },
        };
      }
      return;
    }

    const queue = state.messageQueue || [];
    if (queue.length > 0) {
      const nextBubble = { ...queue[0], timestamp: Date.now() };
      const nextState = {
        ...state,
        currentBubble: nextBubble,
        messageQueue: queue.slice(1),
        processTimeoutId: null,
      };

      // Set the next state
      this.liveActivity = { ...this.liveActivity, [agentId]: nextState };

      // Schedule clearing/next item
      const timeoutId = setTimeout(() => {
        this.liveActivity[agentId].processTimeoutId = null;
        this.processBubbleQueue(agentId);
      }, 2500);
      this.liveActivity[agentId].processTimeoutId = timeoutId as any;

      setTimeout(() => this.requestUpdate(), 6000);
    }
  }

  private handleGatewayActivity(message: any): void {
    const payload = message?.payload ?? {};
    const type = message?.type;

    debugLog(`[Canvas/Dashboard] Raw Event received: ${type}`, message);

    let agentId = payload.managed_agent_id || payload.flow_id;
    const sessionId =
      payload.session_id ||
      payload.runtime_session_id ||
      message.runtime_session_id;

    if (!agentId && payload.execution_id) {
      const flowExec = this.flows.find(
        (f: any) => f.id === payload.flow_id || f.id === payload.execution_id
      );
      if (flowExec) agentId = flowExec.id;
    }
    if (!agentId && sessionId) {
      const agentWithSession = (this.agents?.items || []).find(
        (a: any) => a.runtime_session_id === sessionId
      );
      if (agentWithSession) agentId = agentWithSession.id;
    }

    if (!agentId) {
      debugLog(
        '[Canvas] Cannot resolve agentId for event. managed: ',
        payload.managed_agent_id,
        ' session: ',
        sessionId
      );
      return;
    }

    let preview: { text: string; source: string } | undefined = undefined;

    if (type === 'model_gateway_request_started' && payload.request) {
      preview = this.extractPreviewFromRequest(payload.request) || undefined;
    } else if (type === 'model_gateway_call_started' && payload.request) {
      preview = this.extractPreviewFromRequest(payload.request) || undefined;
    } else if (type === 'flow_execution_started') {
      preview = {
        text: payload.resolved_input_prompt || 'User triggered flow...',
        source: 'User',
      };
    } else if (
      type === 'model_gateway_call' ||
      type === 'model_gateway_call_completed'
    ) {
      preview =
        this.extractPreviewFromGatewayResponse(payload.response) || undefined;
      if (!preview && payload.conversation_preview?.messages?.length > 0) {
        const messages = payload.conversation_preview.messages;
        const last = messages[messages.length - 1];
        preview = {
          text: last.text || '(No text)',
          source: last.source === 'request' ? 'Agent' : 'AI Model',
        };
      }
    } else if (
      (payload.messages &&
        Array.isArray(payload.messages) &&
        payload.messages.length > 0) ||
      (payload.input &&
        Array.isArray(payload.input) &&
        payload.input.length > 0)
    ) {
      preview = this.extractPreviewFromRequest(payload) || undefined;
    } else if (
      type === 'mcp_call' ||
      type === 'mcp_call_started' ||
      type === 'tool_execution_started' ||
      type === 'mcp_tool_call' ||
      type === 'mcp_gateway_call_started' ||
      type === 'mcp_gateway_call' ||
      (type && (type.includes('tool') || type.includes('mcp')))
    ) {
      const toolName =
        payload.tool_name || payload.name || payload.action || 'Tool';
      const serverName = payload.server_name ? payload.server_name + '/' : '';
      const status = payload.status === 'failed' ? 'Failed: ' : 'Running: ';
      preview = {
        text: `${status}${serverName}${toolName}`,
        source: 'Tool',
      };
    }

    if (preview) {
      this.enqueueBubble(agentId, preview.text, preview.source);
    }

    const previous = this.liveActivity[agentId] ?? {
      modelCalls: 0,
      toolCalls: 0,
      lastActivityAt: null,
    };

    const current = this.liveActivity[agentId] ?? previous;
    const t = type || '';
    const isModelCall =
      t.includes('model_gateway_call') || preview?.source === 'AI Model';
    const isToolCall =
      t.includes('mcp') || t.includes('tool') || preview?.source === 'Tool';

    const next = {
      ...current,
      modelCalls: previous.modelCalls + (isModelCall ? 1 : 0),
      toolCalls: previous.toolCalls + (isToolCall ? 1 : 0),
      lastActivityAt:
        payload.timestamp ??
        payload.last_activity_at ??
        previous.lastActivityAt ??
        new Date().toISOString(),
      lastMessagePreview: preview?.text ?? previous.lastMessagePreview,
      lastMessageSource: preview?.source ?? previous.lastMessageSource,
    };

    this.liveActivity = { ...this.liveActivity, [agentId]: next };
    if (!this.agents) return;
    if (payload.cost_withheld === true) {
      this.subscriptionEstimates.delete(agentId);
      forgetAgentSnapshots(this.access?.scope ?? null);
    }
    this.agents = {
      ...(this.agents as any),
      items: this.agents!.items.map((agent) =>
        agent.id !== agentId
          ? agent
          : {
              ...visibleAgent(
                agent,
                !!this.access?.canSpend && payload.cost_withheld !== true
              ),
              activity_status: 'active_now',
              last_seen_at: next.lastActivityAt ?? agent.last_seen_at,
              last_activity_at: next.lastActivityAt ?? agent.last_activity_at,
              last_request_at:
                type === 'model_gateway_call'
                  ? (next.lastActivityAt ?? agent.last_request_at)
                  : agent.last_request_at,
            }
      ),
    };
  }

  private async removeAgent(agent: ManagedAgentSummary): Promise<void> {
    const confirmed = await confirmAgentRemoval(
      agent.display_name,
      agent.agent_kind || agent.session_source_type
    );
    if (!confirmed) return;
    this.actionAgentId = agent.id;
    this.error = null;
    try {
      const scope = getConsoleSnapshotScope(['view_agents']);
      await removeAccountAgent(agent.id, { detachSubscriptions: true });
      forgetAgentSnapshots(await scope);
      await this.loadAgents();
    } catch (error) {
      console.error('Failed to remove managed agent:', error);
      this.error =
        error instanceof Error
          ? error.message
          : 'Failed to remove managed agent';
    } finally {
      this.actionAgentId = null;
    }
  }

  private async updateAgent(
    agent: ManagedAgentSummary,
    payload: Parameters<typeof updateAccountAgent>[1]
  ): Promise<void> {
    this.actionAgentId = agent.id;
    this.error = null;
    try {
      const scope = getConsoleSnapshotScope(['view_agents']);
      await updateAccountAgent(agent.id, payload);
      forgetAgentSnapshots(await scope);
      await this.loadAgents();
    } catch (error) {
      console.error('Failed to update managed agent:', error);
      this.error =
        error instanceof Error
          ? error.message
          : 'Failed to update managed agent';
    } finally {
      this.actionAgentId = null;
    }
  }

  private promptRenameAgent(agent: ManagedAgentSummary): void {
    const newName = window.prompt(
      'Enter the new name for this agent:',
      agent.display_name
    );
    if (newName !== null && newName.trim() !== '') {
      void this.updateAgent(agent, { display_name: newName.trim() });
    }
  }

  private promptEditAgentTags(agent: ManagedAgentSummary): void {
    const currentTags = getVisibleAgentTags(agent.tags)
      .map(([key, value]) =>
        value && value !== 'true' ? `${key}=${value}` : key
      )
      .join(' ');
    const input = window.prompt(
      'Edit tags as space-separated key or key=value entries:',
      currentTags
    );
    if (input === null) return;

    // Hidden server-owned identity.* tags must survive the replace.
    const tags: Record<string, string> = getSystemAgentTags(agent.tags);
    input.split(/\s+/).forEach((tag) => {
      if (!tag) return;
      const [key, ...valueParts] = tag.split('=');
      tags[key] = valueParts.length > 0 ? valueParts.join('=') : 'true';
    });
    void this.updateAgent(agent, { tags });
  }

  private async promptChangeAgentOwner(
    agent: ManagedAgentSummary
  ): Promise<void> {
    const session = this.inventorySession;
    if (session) {
      const users = await this.fetchUsers().catch(() => []);
      if (
        session.cache.disposed ||
        this.inventorySession !== session ||
        !this.isConnected
      )
        return;
      this.availableUsers = users;
      if (!users.length)
        showToast('Could not load eligible owners. Try again.', 'warning');
    }
    if (!this.availableUsers.length) return;
    const currentOwner =
      this.availableUsers.find((user) => user.id === agent.owner_user_id)
        ?.email ||
      agent.owner_email ||
      '';
    const input = window.prompt(
      'Enter owner username or email. Leave blank to clear owner.',
      currentOwner
    );
    if (input === null) return;

    const trimmed = input.trim();
    if (!trimmed) {
      void this.updateAgent(agent, { owner_user_id: null });
      return;
    }

    const selected = this.availableUsers.find(
      (user) => user.username === trimmed || user.email === trimmed
    );
    if (!selected) {
      showToast('No user matched that username or email.', 'warning');
      return;
    }
    void this.updateAgent(agent, { owner_user_id: selected.id });
  }

  private async updateAgentLifecycle(
    agent: ManagedAgentSummary,
    lifecycleAction: AgentLifecycleAction
  ): Promise<void> {
    const wording = AGENT_LIFECYCLE_WORDING[lifecycleAction];
    const decision =
      lifecycleAction === 'decommission'
        ? await confirmAgentOffboard(agent.id, agent.display_name)
        : (await confirmDialog({
              title: `${wording.title} agent`,
              message: `${wording.title} ${agent.display_name}?`,
              detail: wording.detail,
              confirmLabel: wording.title,
              variant: 'primary',
            }))
          ? {}
          : null;
    if (!decision) return;
    await this.updateAgent(agent, {
      ...decision,
      lifecycle_action: lifecycleAction,
      reason: agentLifecycleReason(lifecycleAction, 'managed agents view'),
    });
  }

  // --- CANVAS VIEWPORT LOGIC ---
  private handleWheel(e: WheelEvent) {
    if (this.effectiveView !== 'canvas') return;
    e.preventDefault();
    const zoomSensitivity = 0.001;
    const delta = -e.deltaY * zoomSensitivity;
    this.zoom(delta, e.clientX, e.clientY);
  }

  private zoom(delta: number, clientX: number, clientY: number) {
    const minScale = 0.2;
    const maxScale = 3;
    const newScale = Math.min(
      Math.max(this.scale + this.scale * delta, minScale),
      maxScale
    );

    const bounds = this.shadowRoot
      ?.querySelector('.canvas-viewport')
      ?.getBoundingClientRect();
    if (bounds) {
      const offsetX = clientX - bounds.left;
      const offsetY = clientY - bounds.top;
      this.translateX =
        offsetX - (offsetX - this.translateX) * (newScale / this.scale);
      this.translateY =
        offsetY - (offsetY - this.translateY) * (newScale / this.scale);
    }
    this.scale = newScale;
  }

  private handlePointerDown(e: PointerEvent) {
    this.activePointers.set(e.pointerId, e);
    const canvasViewport = this.shadowRoot?.querySelector(
      '.canvas-viewport'
    ) as HTMLElement;
    if (canvasViewport) {
      canvasViewport.setPointerCapture(e.pointerId);
    }

    if (this.activePointers.size === 1) {
      this.isDragging = false;
      this.startX = e.clientX - this.translateX;
      this.startY = e.clientY - this.translateY;
    } else if (this.activePointers.size === 2) {
      this.isDragging = false;
      const pointers = Array.from(this.activePointers.values());
      this.initialPinchDistance = Math.hypot(
        pointers[0].clientX - pointers[1].clientX,
        pointers[0].clientY - pointers[1].clientY
      );
      this.initialPinchScale = this.scale;
    }
  }

  private handlePointerMove(e: PointerEvent) {
    if (!this.activePointers.has(e.pointerId)) return;
    this.activePointers.set(e.pointerId, e);

    if (this.activePointers.size === 1) {
      if (
        Math.abs(e.clientX - this.startX - this.translateX) > 3 ||
        Math.abs(e.clientY - this.startY - this.translateY) > 3
      ) {
        this.isDragging = true;
      }
      if (this.isDragging) {
        this.translateX = e.clientX - this.startX;
        this.translateY = e.clientY - this.startY;
      }
    } else if (this.activePointers.size === 2) {
      const pointers = Array.from(this.activePointers.values());
      const currentDistance = Math.hypot(
        pointers[0].clientX - pointers[1].clientX,
        pointers[0].clientY - pointers[1].clientY
      );
      const centerX = (pointers[0].clientX + pointers[1].clientX) / 2;
      const centerY = (pointers[0].clientY + pointers[1].clientY) / 2;

      const scaleDelta = currentDistance / this.initialPinchDistance - 1;
      this.scale = this.initialPinchScale;
      this.zoom(scaleDelta, centerX, centerY);

      this.initialPinchDistance = currentDistance;
      this.initialPinchScale = this.scale;
    }
  }

  private handlePointerUp(e: PointerEvent) {
    this.activePointers.delete(e.pointerId);
    if (this.activePointers.size < 2) {
      this.initialPinchDistance = 0;
    }
    if (this.activePointers.size === 1) {
      const remainingPointer = Array.from(this.activePointers.values())[0];
      this.startX = remainingPointer.clientX - this.translateX;
      this.startY = remainingPointer.clientY - this.translateY;
      this.isDragging = true;
    } else if (this.activePointers.size === 0) {
      this.isDragging = false;
    }
    const canvasViewport = this.shadowRoot?.querySelector(
      '.canvas-viewport'
    ) as HTMLElement;
    if (canvasViewport) {
      canvasViewport.releasePointerCapture(e.pointerId);
    }
  }

  private resetView() {
    const items = this.getCanvasItems({ includeExiting: false });
    const bounds = this.shadowRoot
      ?.querySelector('.canvas-viewport')
      ?.getBoundingClientRect();

    if (!bounds || bounds.width === 0) {
      this.scale = 1;
      this.translateX = bounds ? bounds.width / 2 : window.innerWidth / 2;
      this.translateY = bounds ? bounds.height / 2 : window.innerHeight / 2;
      return;
    }

    if (items.length === 0) {
      this.scale = 1;
      this.translateX = bounds.width / 2;
      this.translateY = bounds.height / 2;
      return;
    }

    this.initializeNodePositions(true);
  }

  firstUpdated() {
    setTimeout(() => {
      if (Object.keys(this.nodePositions).length > 0) {
        this.fitViewportToPositions(this.nodePositions);
      } else {
        this.resetView();
      }
    }, 50);
  }

  // --- NODE DRAG LOGIC ---
  private handleNodePointerDown(e: PointerEvent, id: string) {
    e.stopPropagation(); // prevent canvas drag
    this.draggingNodeId = id;
    this.nodeStartX = e.clientX;
    this.nodeStartY = e.clientY;
    this.dragHasMoved = false;

    const nodeEl = e.currentTarget as HTMLElement;
    nodeEl.setPointerCapture(e.pointerId);
  }

  private handleNodePointerMove(e: PointerEvent, id: string) {
    if (this.draggingNodeId === id) {
      e.stopPropagation();
      const dx = (e.clientX - this.nodeStartX) / this.scale;
      const dy = (e.clientY - this.nodeStartY) / this.scale;

      if (
        Math.abs(e.clientX - this.nodeStartX) > 3 ||
        Math.abs(e.clientY - this.nodeStartY) > 3
      ) {
        this.dragHasMoved = true;
      }

      this.nodeStartX = e.clientX;
      this.nodeStartY = e.clientY;

      const pos = this.nodePositions[id] || { x: 0, y: 0 };
      this.nodePositions = {
        ...this.nodePositions,
        [id]: {
          x: pos.x + dx,
          y: pos.y + dy,
        },
      };
    }
  }

  private handleNodePointerUp(e: PointerEvent, id: string) {
    if (this.draggingNodeId === id) {
      e.stopPropagation();
      this.draggingNodeId = null;
      const nodeEl = e.currentTarget as HTMLElement;
      nodeEl.releasePointerCapture(e.pointerId);

      // If we didn't drag it, it's a click to route.
      if (!this.dragHasMoved) {
        const isFlow = this.flows.some((f: any) => f.id === id);
        if (isFlow) {
          Router.go(`/console/flows/${encodeURIComponent(id)}`);
        } else {
          Router.go(`/console/agents/${encodeURIComponent(id)}`);
        }
      } else {
        localStorage.setItem(
          'preloop.agents.canvas_positions',
          JSON.stringify(this.nodePositions)
        );
      }
    }
  }

  private handleViewChange(event: CustomEvent<{ value: ListViewMode }>) {
    this.currentView = event.detail.value;
    saveViewMode(VIEW_MODE_KEY, event.detail.value);
  }

  /**
   * The rows the current view is about to paint, in paint order.
   *
   * Computed once per update in `willUpdate` because the bulk bar renders
   * above the branch that picks a view: if the pruning happened inside
   * `renderListView` or `renderCanvas`, the bar would already have been built
   * from the previous pass's count and would sit over the canvas offering
   * actions on rows that are no longer selectable.
   */
  private selectionRows: AgentListRow[] = [];

  protected willUpdate(): void {
    this.watchCostScope();
    if (!this.costVisible()) this.withholdHeldCost();
    // The canvas has no checkboxes, so it offers no rows and the selection
    // empties itself the moment the operator switches to it.
    this.selectionRows =
      this.effectiveView === 'canvas'
        ? []
        : this.effectiveView === 'list'
          ? this.listRowsInTableOrder()
          : this.getListRows();
    this.selection.setItems(this.selectionRows);
  }

  // --- RENDERING ---
  private navigateToCardTarget(url: string) {
    Router.go(url);
  }

  private handleCardKeydown(event: KeyboardEvent, url: string) {
    if (event.key !== 'Enter' && event.key !== ' ') return;
    event.preventDefault();
    this.navigateToCardTarget(url);
  }

  /**
   * What the whole selection can be asked to do.
   *
   * The bar used to offer Resume, Pause and Decommission whatever was
   * selected, so it offered Resume for running agents and Decommission for
   * agents already decommissioned. It now asks the registry for each selected
   * agent and keeps what all of them offer, which is the rule the row kebab
   * has always followed; the bar carries the lifecycle moves only, since
   * Rename and Remove have no bulk handler behind them.
   */
  private get bulkActions(): BulkAction[] {
    const sets = this.selection.selectedItems.map((row) =>
      actionsFor('agent', row.source, { onLifecycle: () => {} })
    );
    return intersectActions(sets)
      .filter((action) => action.id in AGENT_LIFECYCLE_ACTION_IDS)
      .map((action) => ({
        // The bar posts the lifecycle move, which is `suspend` where the
        // kebab says Pause.
        id: AGENT_LIFECYCLE_ACTION_IDS[action.id],
        label: action.label,
        icon: action.icon,
        // Pause reads neutral beside Talk on the agent page; in a bar of two
        // buttons over a selection it is the amber one.
        variant: (action.variant === 'default'
          ? 'warning'
          : action.variant) as BulkAction['variant'],
      }));
  }

  /**
   * The bulk bar, docked in the toolbar's row.
   *
   * It is always rendered, and the toolbar's `selecting` decides which of the
   * two occupants of that row is visible. Rendering it only when something is
   * selected is what used to push the table down by the bar's height on the
   * first click.
   */
  private renderBulkBar() {
    return html`<list-bulk-bar
      slot="bulk"
      docked
      label="Agent bulk actions"
      .count=${this.selection.count}
      .total=${this.selection.order.length}
      .actions=${this.bulkActions}
      .running=${this.selection.running}
      .progressDone=${this.selection.progressDone}
      .progressTotal=${this.selection.progressTotal}
      @bulk-action=${(event: CustomEvent) =>
        void this.handleBulkLifecycle(event.detail.id)}
      @selection-select-all=${() => this.selection.toggleAll(true)}
      @selection-clear=${() => this.selection.clear()}
    ></list-bulk-bar>`;
  }

  /**
   * Runs one lifecycle move over the selected agents.
   *
   * There is no batch lifecycle endpoint and this does not add one: the PATCH
   * takes a row lock per agent and writes an audit entry per agent, so a loop
   * of single calls is exactly what a batch endpoint would do server-side,
   * with the difference that a failure here is reported against the agent it
   * belongs to instead of rolling six good moves back.
   */
  private async handleBulkLifecycle(actionId: string): Promise<void> {
    const action = actionId as AgentLifecycleAction;
    const wording = AGENT_LIFECYCLE_WORDING[action];
    if (!wording) return;
    const rows = this.selection.selectedItems;
    if (rows.length === 0) return;

    const decisions = new Map<
      string,
      Parameters<typeof updateAccountAgent>[1]
    >();
    if (action === 'decommission') {
      for (const row of rows) {
        const decision = await confirmAgentOffboard(row.id, row.name);
        if (!decision) return;
        decisions.set(row.id, decision);
      }
    }
    const confirmed =
      action === 'decommission' ||
      (await confirmBulkAction({
        title: `${wording.title} ${rows.length === 1 ? 'agent' : 'agents'}`,
        message: `${wording.title} ${rows.length} ${
          rows.length === 1 ? 'agent' : 'agents'
        }?`,
        names: rows.map((row) => row.name),
        detail: wording.detail,
        confirmLabel: wording.title,
        variant: 'primary',
      }));
    if (!confirmed) return;

    const scope = getConsoleSnapshotScope(['view_agents']);
    const result = await this.selection.run(
      actionId,
      rows.map((row) => ({ id: row.id, name: row.name })),
      (item) =>
        updateAccountAgent(item.id, {
          ...decisions.get(item.id),
          lifecycle_action: action,
          reason: agentLifecycleReason(action, 'managed agents view'),
        }),
      { verb: wording.verb, verbPast: wording.verbPast, noun: 'agent' }
    );
    if (result.succeeded.length) forgetAgentSnapshots(await scope);
    await this.loadAgents();
  }

  /**
   * What this agent offers, from the one registry both this list and the
   * agent page read (`src/actions/agent-actions.ts`). The canvas mixes flow
   * nodes into the same grid; those carry no actions here.
   */
  private getCardActions(
    item: any,
    options: { includeTalk?: boolean } = {}
  ): ResourceAction[] {
    const isFlow =
      'flow_status' in item || ('name' in item && !('display_name' in item));
    if (isFlow || this.showingAgentSnapshot) {
      return [];
    }

    const agent = item as ManagedAgentSummary;
    return actionsFor('agent', agent, {
      busy: this.actionAgentId === agent.id,
      canChangeOwner:
        this.featureFlags.user_management &&
        (this.inventorySession
          ? hasPermission(this.inventorySession.permissions, 'manage_agents')
          : this.availableUsers.length > 0),
      // The table has no room for a Talk button per row, so the kebab carries
      // it there. Cards and canvas nodes show the button itself and would
      // otherwise offer the same action twice.
      onTalk: options.includeTalk
        ? (target) =>
            openTalkWindow(target, undefined, { sourceContext: 'agents-list' })
        : undefined,
      onRename: (target) => this.promptRenameAgent(target),
      onEditTags: (target) => this.promptEditAgentTags(target),
      onChangeOwner: (target) => this.promptChangeAgentOwner(target),
      onLifecycle: (target, move) => {
        void this.updateAgentLifecycle(target, move);
      },
      onRemove: (target) => {
        void this.removeAgent(target);
      },
    });
  }

  /**
   * Whether the live-validation badge belongs on the list card. Quiet chrome:
   * only failures and inconclusive checks surface here (badges mean "look here"); passed and
   * not-run stay off the card and remain visible on the detail page.
   */
  private shouldShowValidationBadge(agent: ManagedAgentSummary): boolean {
    if (!agent.live_validation_supported) return false;
    return [
      'failed',
      'throttled',
      'upstream_unavailable',
      'timeout',
      'usage_pending',
    ].includes(agent.live_validation_status);
  }

  /**
   * An agent whose gateway traffic is failing across the board (≥5 requests,
   * zero successes) gets a red strip on its card — the silent-failure case
   * where a broken agent otherwise renders as a healthy green one.
   */
  private isModelTrafficFailing(agent: ManagedAgentSummary): boolean {
    const total = agent.total_requests || 0;
    const failed = agent.failed_requests ?? 0;
    return total >= 5 && failed === total;
  }

  private defaultNameHostname(agent: ManagedAgentSummary): string | undefined {
    const kind = agent.agent_kind || agent.session_source_type;
    const wasDefault =
      agent.name_is_default == null &&
      (agent.display_name === this.getSourceLabel(kind) ||
        (kind === 'codex' && agent.display_name === 'Codex CLI'));
    if (agent.name_is_default || wasDefault) {
      return agent.enrollment_hostname?.split('.')[0] || undefined;
    }
  }

  private renderAgentIdentityBadges(agent: ManagedAgentSummary) {
    const tags = getVisibleAgentTags(agent.tags);
    // Same taxonomy as the list rows and the detail header, so an agent never
    // reads as two different things depending on which view you opened.
    const status = getAgentStatusChip(agent);
    // A failed live check is already the status; repeating it as a second
    // badge just doubles the noise. Throttled and upstream-refused are not
    // status (the agent may be perfectly healthy), so they still get a badge.
    const showValidationBadge =
      this.shouldShowValidationBadge(agent) &&
      status.label !== 'Live check failed';
    const statusChip = html`
      <sl-badge
        class="status-chip ${status.outline ? 'outline' : ''}"
        variant="${status.variant}"
        pill
      >
        ${status.label}
      </sl-badge>
    `;
    return html`
      <div class="identity-badges">
        ${agent.tool_set_name ? html`<span>Tool set · ${agent.tool_set_name}</span>` : nothing}
        ${
          status.tooltip
            ? html`<sl-tooltip content=${status.tooltip}
                >${statusChip}</sl-tooltip
              >`
            : statusChip
        }
        ${
          showValidationBadge
            ? html`<sl-badge
                class="chip validation-badge"
                variant="${this.getLiveValidationVariant(agent)}"
                pill
              >
                ${this.getLiveValidationLabel(agent)}
              </sl-badge>`
            : null
        }
        ${
          ownerName(agent)
            ? html`<sl-badge
                class="tag-chip"
                variant="neutral"
                pill
                title="Owner"
              >
                <sl-icon name="person"></sl-icon
                >${claimedName(ownerName(agent), agent.owner_claimed)}</sl-badge
              >`
            : null
        }
        ${tags.map(
          ([key, value]) => html`
            <sl-badge class="tag-chip" variant="neutral" pill>
              <sl-icon name="tag"></sl-icon>${key}${
                value && value !== 'true'
                  ? html`<span class="tag-chip-value">=${value}</span>`
                  : ''
              }
            </sl-badge>
          `
        )}
      </div>
    `;
  }

  private renderAgentTalkButton(
    agent: ManagedAgentSummary | null,
    sourceContext: string
  ) {
    if (this.showingAgentSnapshot) return nothing;
    const controlState = agent ? getAgentControlState(agent) : null;
    if (!agent || !controlState?.visible) {
      return null;
    }
    return html`
      <div
        class="top-action"
        @click=${(event: Event) => event.stopPropagation()}
        @keydown=${(event: Event) => event.stopPropagation()}
        @pointerdown=${(event: Event) => event.stopPropagation()}
      >
        <talk-button
          .agent=${agent}
          source-context=${sourceContext}
          compact
        ></talk-button>
      </div>
    `;
  }

  /**
   * One spend figure: the amount (a lower bound when some requests have no
   * price), "Unpriced" when none has, or a dash for nothing measured or a
   * figure this reader may not see. Never a stand-in $0.00.
   */
  private renderSpend(spend: AgentSpend, isFlow = false) {
    if (
      spend.kind === 'amount' &&
      spend.value === 0 &&
      spend.unpriced === null
    ) {
      const { text, title } = spendWords(spend, formatUsd, formatUsdExact);
      return html`<span style="white-space: normal" title=${title}
        >${text}</span
      >`;
    }
    if (isFlow && spend.kind === 'amount')
      return flowPrice(spend.value, spend.unpriced, true);
    if (spend.kind === 'amount') {
      const exact = formatUsdExact(spend.value);
      if (typeof spend.unpriced === 'number' && spend.unpriced > 0) {
        const why = `${exact} priced; leaves out ${spend.unpriced.toLocaleString()} unpriced ${spend.unpriced === 1 ? 'request' : 'requests'}`;
        return html`<span data-testid="spend-partial" title=${why}
          ><span aria-hidden="true">≥ ${formatUsd(spend.value)}</span
          ><span class="visually-hidden">${why}</span></span
        >`;
      }
      if (spend.unpriced === null)
        return html`<span
          data-testid="spend-coverage-unknown"
          title=${`${exact}; price coverage not checked yet`}
          >≥ ${formatUsd(spend.value)}</span
        >`;
      return html`<span title=${exact}>${formatUsd(spend.value)}</span>`;
    }
    if (spend.kind === 'unpriced') {
      const why =
        spend.count === null
          ? 'No price recorded yet; coverage not checked'
          : `${spend.count.toLocaleString()} ${spend.count === 1 ? 'request has' : 'requests have'} no price`;
      return html`<span data-testid="spend-unpriced" title=${why}
        ><span aria-hidden="true">Unpriced</span
        ><span class="visually-hidden">${why}</span></span
      >`;
    }
    const why =
      spend.kind === 'withheld' ? 'Cost not shown to you' : 'No spend recorded';
    return html`<span data-testid="spend-absent" title=${why}
      ><span aria-hidden="true">—</span
      ><span class="visually-hidden">${why}</span></span
    >`;
  }

  /**
   * Whether this reader may see cost: the live session's permissions, the
   * profile's where no session exists, and no while either is unknown.
   */
  private costVisible(): boolean {
    if (!this.access?.canSpend) return false;
    const session = currentConsoleSession();
    if (session) return hasPermission(session.permissions, 'view_cost');
    // readAgentAccess already verified the profile for this generation.
    return !consoleSessionResolving();
  }

  /** Strip spend from a page before it reaches state, a snapshot or a sort. */
  private withheldPage<T extends AccountManagedAgentListResponse>(page: T): T {
    if (!Array.isArray(page?.items)) return page;
    const visible = this.costVisible();
    return {
      ...page,
      items: page.items.map((agent) => {
        if (!visible || agent.cost_withheld || agent.is_shared)
          return withholdAgentCost(agent);
        if (!agentUsageRead(agent))
          return {
            ...agent,
            estimated_cost: null,
            cost_unpriced_requests: undefined,
            subscription_usage: null,
            subscription_usage_computed: false,
          };
        return agent;
      }),
    };
  }

  private withheldFlows<T extends object>(flows: T[]): T[] {
    if (this.costVisible() || !Array.isArray(flows)) return flows;
    return flows.map((flow) => withholdFlowCost(flow));
  }

  /**
   * Drop every held figure once cost is not visible: rows, flow stats and
   * remembered subscription estimates. Runs before each render, so a reply
   * that landed before a permission change never paints or orders by cost.
   */
  private withholdHeldCost(): void {
    this.subscriptionEstimates.clear();
    if (this.agents?.items?.length) {
      const items = this.agents.items.map((a) => withholdAgentCost(a));
      if (items.some((item, i) => item !== this.agents!.items[i]))
        this.agents = { ...this.agents, items };
    }
    if (this.flows?.length) {
      const flows = this.flows.map((flow) => withholdFlowCost(flow));
      if (flows.some((flow, i) => flow !== this.flows[i])) this.flows = flows;
    }
  }

  private costScope: ConsoleReadCache | null = null;
  private unwatchCostScope: (() => void) | null = null;

  /**
   * Re-render when the session's access changes: the shell replaces the
   * read cache on any permission change, and disposing the old one tells
   * this view to check cost again.
   */
  private watchCostScope(): void {
    const cache = currentConsoleSession()?.cache ?? null;
    if (cache === this.costScope) return;
    this.unwatchCostScope?.();
    this.costScope = cache;
    this.unwatchCostScope = cache
      ? cache.onDispose(() => {
          this.subscriptionEstimates.clear();
          this.requestUpdate();
        })
      : null;
  }

  private getAgentModelPresentation(agent: ManagedAgentSummary): {
    label: string;
    title: string;
    modelId: string | null;
    gated: boolean;
  } {
    const modelId =
      (agent as any).ai_model_id || agent.configured_model_id || null;
    const alias =
      agent.configured_model_alias ||
      (agent as any).ai_model_name ||
      agent.latest_model_alias ||
      null;
    if (modelId) {
      const known = this.aiModels.find((model) => model.id === modelId);
      // The column shows the alias alone. The catalog display name repeats the
      // provider ("OpenClaw preloop/deepseek/deepseek-chat"), which truncated
      // to the part every row has in common; the full name lives in `title`.
      const label = alias || known?.model_identifier || known?.name || modelId;
      const title = [label, known?.name, known?.model_identifier]
        .filter((part): part is string => Boolean(part))
        .filter((part, index, parts) => parts.indexOf(part) === index)
        .join(' · ');
      return { label, title, modelId, gated: true };
    }
    if (alias) {
      return { label: alias, title: alias, modelId: null, gated: true };
    }
    return {
      label: 'direct (not gated)',
      title: 'Calls a provider directly, without a gateway credential',
      modelId: null,
      gated: false,
    };
  }

  /**
   * "11 agents", or "9 agents · 2 flows" when the query also matched flows.
   * A count next to the view switcher answers "did my filter do anything"
   * without counting rows by hand.
   */
  private get resultsLabel(): string {
    if (this.loading && !this.agents) {
      return '';
    }
    const items = this.getCanvasItems({ includeExiting: false });
    const flows = items.filter(
      (item: any) =>
        'flow_status' in item || ('name' in item && !('display_name' in item))
    ).length;
    const agents = items.length - flows;
    const total = this.agents?.total ?? 0;
    const loaded = this.agents?.items?.length ?? 0;
    // The list is fetched a page at a time: "50 of 120 agents" says the rest
    // exists instead of passing the first page off as all of them.
    const parts = [
      total > loaded
        ? `${agents} of ${total.toLocaleString()} agents`
        : `${agents} ${agents === 1 ? 'agent' : 'agents'}`,
    ];
    if (flows > 0) {
      parts.push(`${flows} ${flows === 1 ? 'flow' : 'flows'}`);
    }
    return parts.join(' · ');
  }

  /** True when every agent kind is selected (flows are not a narrowing). */
  private get allAgentKindsSelected(): boolean {
    return AVAILABLE_AGENT_KINDS.every(
      (kind) => kind.value === 'flows' || this.agentKinds.includes(kind.value)
    );
  }

  /** Agent kinds (not flows) the remembered kind filter is hiding. */
  private get hiddenAgentKindCount(): number {
    return AVAILABLE_AGENT_KINDS.filter(
      (kind) => kind.value !== 'flows' && !this.agentKinds.includes(kind.value)
    ).length;
  }

  /** Re-selects every agent kind, keeping the flows choice and the search. */
  private showAllAgentKinds = (): void => {
    const includeFlows = this.agentKinds.includes('flows');
    this.agentKinds = AGENT_KIND_VALUES.filter(
      (kind) => kind !== 'flows' || includeFlows
    );
    persistAgentKinds(this.agentKinds);
    this.syncListFilters();
    void this.loadAgents();
  };

  /**
   * The kind filter is remembered across visits, so say when it is on:
   * otherwise a later visit shows fewer agents with nothing to explain why.
   */
  private renderKindFilterNotice() {
    const hidden = this.hiddenAgentKindCount;
    if (hidden === 0 || !this.resultsLabel) {
      return nothing;
    }
    return html`<span
      slot="count"
      class="kind-filter-notice"
      data-testid="agents-kind-filter-notice"
    >
      · hiding ${hidden} agent ${hidden === 1 ? 'kind' : 'kinds'}
      <button
        type="button"
        class="link-button"
        @click=${this.showAllAgentKinds}
      >
        Show all
      </button>
    </span>`;
  }

  /** True when a kind, last-seen window or search narrows the list. */
  private get agentFiltersActive(): boolean {
    return (
      !this.allAgentKindsSelected ||
      this.lastSeenAfter !== 'all' ||
      this.searchQuery.trim() !== ''
    );
  }

  /**
   * Clears the kind, last-seen and search filters. Whether flows are shown
   * is a view choice, not a filter, so it is kept.
   */
  private resetAgentFilters = (): void => {
    const includeFlows = this.agentKinds.includes('flows');
    this.agentKinds = AGENT_KIND_VALUES.filter(
      (kind) => kind !== 'flows' || includeFlows
    );
    persistAgentKinds(this.agentKinds);
    this.lastSeenAfter = 'all';
    this.searchQuery = '';
    this.syncListFilters();
    void this.loadAgents();
  };

  /** True when the server holds more agents than this page loaded. */
  private get hasMoreAgents(): boolean {
    return Boolean(
      this.agents &&
      this.lastAgentListParams &&
      this.agents.total > this.agents.items.length
    );
  }

  /** Fetches the next page of agents with the same filters and appends it. */
  private loadMoreAgents = (): Promise<void> => {
    if (
      this.showingAgentSnapshot ||
      !this.agents ||
      !this.lastAgentListParams
    ) {
      return Promise.resolve();
    }
    // Restoring the reader's place and reaching the end can both ask.
    return (this.moreAgentsRead ??= this.readMoreAgents(
      this.agents,
      this.lastAgentListParams
    ));
  };

  private async readMoreAgents(
    loaded: AccountManagedAgentListResponse,
    params: ManagedAgentListParams
  ): Promise<void> {
    const generation = this.agentsLoadGeneration;
    this.loadingMoreAgents = true;
    this.moreAgentsFailed = false;
    const access = this.checkAccess(generation);
    try {
      const page = await getAccountAgents({
        ...params,
        offset: loaded.items.length,
      });
      const { scope, canSpend } = await access;
      if (generation !== this.agentsLoadGeneration || !this.agents) return;
      page.items = this.withheldPage(page).items;
      const rows = new Map(this.agents.items.map((item) => [item.id, item]));
      const before = rows.size;
      const items = page.items.map((item) => visibleAgent(item, canSpend));
      for (const item of items) rows.set(item.id, item);
      // Asking again from the same place would bring the same page.
      this.moreAgentsEnded = rows.size === before;
      if (page.items.some((agent) => agent.cost_withheld))
        forgetAgentSnapshots(scope);
      this.rememberSubscriptionEstimates(items);
      // The table sorts new agents in, also above what is on the screen.
      const place = this.rowWindow?.anchor();
      this.agents = {
        ...this.agents,
        total: page.total,
        items: [...rows.values()],
      };
      this.initializeNodePositions(false, this.effectiveView === 'canvas');
      await this.updateComplete;
      if (place) await this.rowWindow?.restore(place, 1);
    } catch (error) {
      if (generation !== this.agentsLoadGeneration) return;
      if (error instanceof ApiError && [401, 403].includes(error.status)) {
        await access;
        if (generation !== this.agentsLoadGeneration) return;
        this.discardDeniedPage();
        // The list is gone, and the place to say so with it.
        showToast(`Could not load more agents: ${error.message}`, 'danger');
      } else {
        console.error('Failed to load more agents:', error);
        this.moreAgentsFailed = true;
      }
    } finally {
      if (generation === this.agentsLoadGeneration) this.settleMoreAgents();
    }
  }

  private settleMoreAgents(): void {
    this.moreAgentsRead = null;
    this.loadingMoreAgents = false;
  }

  /**
   * The canvas uses a toolbar button. The scroll marker keeps its
   * height, so the page does not jump as loading starts and ends.
   */
  private renderLoadMore() {
    if (
      this.showingAgentSnapshot ||
      !this.hasMoreAgents ||
      this.moreAgentsEnded
    )
      return nothing;
    if (this.effectiveView === 'canvas') {
      return html`<sl-button
        slot="actions"
        size="small"
        ?loading=${this.loadingMoreAgents}
        @click=${this.loadMoreAgents}
        >${this.moreAgentsFailed ? 'Retry loading agents' : 'Load more agents'}</sl-button
      >`;
    }
    return html`<div class="load-more">
      ${this.loadingMoreAgents ? html`<sl-spinner aria-hidden="true"></sl-spinner>` : nothing}
      <span role="status"
        >${
          this.moreAgentsFailed
            ? 'Could not load more agents.'
            : this.loadingMoreAgents
              ? 'Loading more agents…'
              : nothing
        }</span
      >
      ${
        this.moreAgentsFailed
          ? html`<sl-button size="small" @click=${this.loadMoreAgents}
              >Try again</sl-button
            >`
          : nothing
      }
    </div>`;
  }

  /**
   * Nothing to list. A first visit says how to connect an agent and offers
   * both ways to do it; a filter that matched nothing offers to reset it.
   */
  private renderEmptyState() {
    if (this.loading) {
      return html`<div class="empty-state">Loading agents…</div>`;
    }
    if (this.agentFiltersActive) {
      return html`<div class="empty-state" data-empty="filtered">
        <p class="empty-title">No agents match these filters</p>
        <sl-button size="small" @click=${this.resetAgentFilters}
          >Reset filters</sl-button
        >
      </div>`;
    }
    return html`<sl-card class="empty-card" data-empty="first-run">
      <div class="empty-state">
        <p class="empty-title">No agents connected yet</p>
        <p class="empty-body">
          Connect an agent you already run, such as a coding agent on your
          machine, or deploy a new one that Preloop governs from the start.
        </p>
        <div class="empty-actions">
          <sl-button
            variant="primary"
            @click=${(e: Event) => {
              this.onboardingOrigin = e.currentTarget as HTMLElement;
              this.showOnboardingDialog = true;
            }}
          >
            <sl-icon slot="prefix" name="plus-lg"></sl-icon>
            Onboard existing agent
          </sl-button>
          <sl-button @click=${() => (this.showDeployDialog = true)}>
            <sl-icon slot="prefix" name="cloud-arrow-up"></sl-icon>
            Deploy new agent
          </sl-button>
        </div>
      </div>
    </sl-card>`;
  }

  /** Flattens agents and flow nodes into the rows the table renders. */
  private getListRows(): AgentListRow[] {
    const costVisible = this.costVisible();
    return this.getCanvasItems({ includeExiting: false }).map((item: any) => {
      const isFlow =
        'flow_status' in item || ('name' in item && !('display_name' in item));
      if (isFlow) {
        const stats = item.execution_stats || {};
        const spend = flowSpendOf(item, costVisible);
        return {
          id: item.id,
          isFlow: true,
          name: item.name || 'Unnamed flow',
          kindLabel: 'Flow',
          kind: 'flow',
          detailUrl: `/console/flows/${encodeURIComponent(item.id)}`,
          statusLabel: item.flow_status === 'active' ? 'Active' : 'Inactive',
          statusTooltip: '',
          statusVariant:
            item.flow_status === 'active'
              ? ('success' as const)
              : ('neutral' as const),
          statusOutline: false,
          owner: item.owner_username || '',
          ownerId: null,
          modelLabel: item.ai_model_id ? item.ai_model_id : '',
          modelTitle: item.ai_model_id ? item.ai_model_id : '',
          modelId: item.ai_model_id || null,
          modelGated: Boolean(item.ai_model_id),
          requests: flowExecutions(item),
          tokenUsage:
            spend.kind === 'withheld' ? null : stats.token_usage || null,
          spend,
          withoutSubscriptions: null,
          lastSeen:
            this.liveActivity[item.id]?.lastActivityAt ||
            stats.last_seen_at ||
            null,
          source: item,
        };
      }

      const agent = item as ManagedAgentSummary;
      const chip = getAgentStatusChip(agent);
      const model = this.getAgentModelPresentation(agent);
      const live = this.liveActivity[agent.id];
      const measured = agentUsageRead(agent);
      return {
        id: agent.id,
        isFlow: false,
        name: agent.display_name,
        hostname: this.defaultNameHostname(agent),
        kindLabel: [
          this.getSourceLabel(agent.agent_kind || agent.session_source_type),
          agent.tool_set_name && `Tool set · ${agent.tool_set_name}`,
        ]
          .filter(Boolean)
          .join(' · '),
        kind: agent.agent_kind || agent.session_source_type,
        detailUrl: `/console/agents/${encodeURIComponent(agent.id)}`,
        statusLabel: chip.label,
        statusVariant: chip.variant,
        statusOutline: Boolean(chip.outline),
        statusTooltip: chip.tooltip || '',
        owner: ownerName(agent),
        ownerId: agent.owner_user_id || null,
        ownerClaimed: agent.owner_claimed === true,
        modelLabel: model.label,
        modelTitle: model.title,
        modelId: model.modelId,
        modelGated: model.gated,
        requests: measured ? (agent.total_requests ?? null) : null,
        tokenUsage: measured ? (agent.token_usage ?? null) : null,
        spend: agentSpendOf(agent, costVisible),
        withoutSubscriptions:
          !costVisible ||
          agent.cost_withheld ||
          !measured ||
          hasLegacyZero(agent)
            ? null
            : this.hasSubscriptionEstimate(agent, costVisible)
              ? subscriptionEstimate(
                  agent.estimated_cost as number,
                  agent.subscription_usage
                )
              : (this.subscriptionEstimates.get(agent.id) ?? null),
        withoutSubscriptionsStale:
          this.showingAgentSnapshot ||
          this.loading ||
          !!this.error ||
          !this.hasSubscriptionEstimate(agent),
        lastSeen: live?.lastActivityAt || agent.last_seen_at || null,
        source: agent,
      };
    });
  }

  /**
   * `srLabel` names a column whose visible header is an abbreviation: a screen
   * reader would otherwise read "$ est." as "dollar est." with nothing else to
   * go on, and the sort button has no other name.
   */
  private renderStatusChip(row: AgentListRow) {
    const chip = html`
      <sl-badge
        class="status-chip ${row.statusOutline ? 'outline' : ''}"
        variant=${row.statusVariant}
        pill
        >${row.statusLabel}</sl-badge
      >
    `;
    // "MCP only" and "Gateway only" are configurations, not faults: the
    // tooltip says which plane is in use so the neutral chip is not a riddle.
    return row.statusTooltip
      ? html`<sl-tooltip content=${row.statusTooltip}>${chip}</sl-tooltip>`
      : chip;
  }

  /** List rows, sorted (and kept) by the shared table. */
  private listRowsInTableOrder(): AgentListRow[] {
    this.agentTable.data = this.getListRows();
    return this.agentTable.rows;
  }

  private agentColumns(): Array<ListColumn<AgentListRow>> {
    const byText = (text: string) => text.toLocaleLowerCase();
    return [
      {
        id: 'agent',
        header: 'Agent',
        hideable: false,
        firstSort: 'asc',
        minWidth: 220,
        cellClass: 'agent-cell',
        value: (row) => byText(row.name),
        cellTitle: (row) => row.name,
        cell: (row) =>
          html`<div class="agent-identity">
            ${
              row.isFlow
                ? html`<img
                    src="/images/flow.svg"
                    class="row-icon"
                    alt=""
                    aria-hidden="true"
                  />`
                : renderAgentIcon(
                    row.kind,
                    'font-size: 20px; color: var(--sl-color-neutral-700); flex-shrink: 0;'
                  )
            }
            <div class="agent-identity-text">
              <a class="row-link" href=${row.detailUrl} title=${row.name}
                >${row.name}</a
              >
              <div class="row-subtitle">
                ${row.kindLabel}${row.hostname ? ` · ${row.hostname}` : ''}
              </div>
            </div>
          </div>`,
      },
      {
        id: 'status',
        header: 'Status',
        firstSort: 'asc',
        width: 144,
        value: (row) => byText(row.statusLabel),
        cell: (row) => this.renderStatusChip(row),
      },
      {
        id: 'owner',
        header: 'Owner',
        width: 160,
        firstSort: 'asc',
        visible: false,
        truncate: true,
        cellClass: 'muted-cell',
        // Unassigned agents sort after every named owner.
        value: (row) => (row.owner ? byText(row.owner) : '\uffff'),
        cellTitle: (row) =>
          row.owner ? claimedName(row.owner, row.ownerClaimed) : 'Unassigned',
        cell: (row) =>
          row.owner && row.ownerId
            ? html`<a class="row-link" href=${userHref(row.ownerId)}
                  >${row.owner}</a
                >${row.ownerClaimed ? html` ${claimedBadge()}` : nothing}`
            : row.owner || 'Unassigned',
      },
      {
        id: 'model',
        header: 'Model',
        width: 160,
        firstSort: 'asc',
        visible: false,
        truncate: true,
        cellClass: 'model-cell',
        value: (row) => byText(row.modelLabel),
        cellTitle: (row) => row.modelTitle || row.modelLabel,
        cell: (row) =>
          row.modelId
            ? html`<a
                class="row-link"
                href=${consoleHref(`/console/ai-models/${encodeURIComponent(row.modelId)}`)}
                >${row.modelLabel}</a
              >`
            : row.modelGated
              ? html`<span>${row.modelLabel}</span>`
              : html`<span class="muted-cell">${row.modelLabel}</span>`,
      },
      {
        id: 'requests',
        header: 'Requests / executions',
        numeric: true,
        sort: 'number',
        width: 110,
        // The list totals are lifetime: the Last seen filter picks which
        // agents are listed, not the window their numbers cover (U-16).
        headerTitle: 'Agent requests and flow executions, all time',
        headerLabel: 'Agent requests and flow executions, all time',
        value: (row) => row.requests ?? undefined,
        sortUndefined: 'last',
        searchText: () => '',
        cell: usageCount,
      },
      {
        // The list states the total; in, out and the cache split are in the
        // tooltip and on the agent's own page.
        id: 'tokens',
        header: 'Tokens',
        cellClass: 'tokens-cell',
        cellLabel: 'Tokens',
        numeric: true,
        sort: 'number',
        width: 94,
        headerTitle: 'Total tokens, input plus output, all time',
        headerLabel: 'Total tokens, input plus output, all time',
        value: (row) => totalTokensOf(row.tokenUsage),
        searchText: () => '',
        cell: (row) =>
          html`<token-figures
            total-only
            .usage=${row.tokenUsage}
          ></token-figures>`,
      },
      {
        id: 'spend',
        header: 'Est. spend',
        cellClass: 'spend-cell',
        pickerLabel: 'Estimated spend',
        numeric: true,
        sort: 'number',
        width: 136,
        headerTitle: 'Estimated spend, all time',
        headerLabel: 'Estimated spend, all time',
        value: (row) =>
          row.spend.kind === 'amount' ? row.spend.value : undefined,
        sortUndefined: 'last',
        searchText: () => '',
        cell: (row) => this.renderSpend(row.spend, row.isFlow),
      },
      {
        id: 'without_subscriptions',
        header: 'Without subscriptions',
        cellLabel: 'Without subscriptions',
        cellClass: 'subscription-cell',
        pickerLabel: 'Estimated spend without subscriptions',
        numeric: true,
        sort: 'number',
        width: 160,
        headerTitle: 'Estimated spend without subscriptions, all time',
        headerLabel: 'Estimated spend without subscriptions, all time',
        value: (row) =>
          row.spend.kind === 'withheld'
            ? undefined
            : (row.withoutSubscriptions?.value ?? undefined),
        sortUndefined: 'last',
        searchText: () => '',
        cell: (row) => {
          if (row.spend.kind === 'withheld') return this.renderSpend(row.spend);
          const estimate = row.withoutSubscriptions;
          if (!estimate)
            return unavailableMetric('No subscription estimate available');
          return html`<span
            data-testid="without-subscriptions"
            class=${row.withoutSubscriptionsStale ? 'stale' : ''}
            title=${
              row.withoutSubscriptionsStale
                ? `Estimate from a previous successful read; current pricing is unavailable or updating. ${estimate.title}`
                : estimate.title
            }
          >
            ${
              estimate.partial && estimate.value !== null
                ? html`<span aria-hidden="true"
                      >≥ ${formatUsd(estimate.value)}</span
                    ><span class="visually-hidden">${estimate.text}</span>`
                : estimate.text
            }
            ${
              row.withoutSubscriptionsStale
                ? html`<span class="visually-hidden"
                    >(estimate from a previous read)</span
                  >`
                : nothing
            }
          </span>`;
        },
      },
      {
        id: 'last_seen',
        header: 'Last seen',
        cellLabel: 'Last seen',
        sort: 'number',
        width: 128,
        value: (row) => lastSeenTime(row.lastSeen, row.requests),
        sortUndefined: 'last',
        searchText: () => '',
        cellClass: 'muted-cell last-seen-cell',
        cellTitle: (row) =>
          lastSeenTitle(lastSeenTime(row.lastSeen, row.requests)),
        cell: (row) => this.renderRelativeTimestamp(row.lastSeen, row.requests),
      },
    ];
  }

  private renderListView() {
    const rows = this.selectionRows;

    const pending = this.loading && !this.agents;
    if (rows.length === 0 && !pending) {
      return html` <div class="list-bounds">${this.renderEmptyState()}</div> `;
    }

    // Fixed layout ignores a minimum on the fluid name column. Reserve
    // its space even after the reader adds columns or resizes a neighbour.
    const custom = this.agentTable.hasColumnChanges;
    const minWidth = custom
      ? this.agentTable.headers.reduce(
          (width, { width: size, column }) =>
            width + (size ?? column.minWidth ?? 0),
          128 // Selection and actions, including their padding.
        )
      : undefined;
    return html`
      <div class="list-bounds">
        <sl-card class="table-card">
          ${pending ? html`<span role="status" class="visually-hidden">Loading agents…</span>` : nothing}
          <data-table
            style=${styleMap({ '--agents-table-min': minWidth ? `${minWidth}px` : undefined })}
            .loading=${pending}
            skeleton-rows="8"
            .table=${this.agentTable}
            .rows=${rows}
            .selection=${this.selection}
            .rowSelectable=${(row: AgentListRow) => !row.isFlow}
            .rowActions=${(row: AgentListRow) =>
              this.getCardActions(row.source, { includeTalk: true })}
            .rowClass=${() => 'agent-row'}
            .rowLabel=${(row: AgentListRow) => row.name}
            .stickyHeader=${false}
            windowed
            table-class=${custom ? 'agents-table' : 'agents-table standard'}
            label="Agents and flows"
            noun="agents"
            activatable
            @row-activate=${this.onRowActivate}
          ></data-table>
        </sl-card>
        ${this.renderLoadMore()}
      </div>
    `;
  }

  /**
   * The whole row opens the agent; the name is a real anchor so cmd-click
   * and middle-click open a tab, and those are left to the browser.
   */
  private onRowActivate = (
    event: CustomEvent<{ row: AgentListRow; event: Event }>
  ) => {
    const source = event.detail.event as MouseEvent;
    if (source.defaultPrevented) return;
    if (source.metaKey || source.ctrlKey || source.shiftKey) return;
    if (typeof source.button === 'number' && source.button !== 0) return;
    this.navigateToCardTarget(event.detail.row.detailUrl);
  };

  private renderAgentCard(item: any, windowKey?: string) {
    const isFlow =
      'flow_status' in item || ('name' in item && !('display_name' in item));
    const agent = isFlow ? null : (item as ManagedAgentSummary);
    const flowNode = isFlow ? (item as any) : null;
    const itemId = isFlow ? item.id : agent?.id;
    const detailUrl = isFlow
      ? `/console/flows/${encodeURIComponent(item.id)}`
      : `/console/agents/${encodeURIComponent(agent!.id)}`;
    const actions = this.getCardActions(item);
    const liveActivity = this.liveActivity[itemId];
    const liveTotal =
      (liveActivity?.modelCalls || 0) + (liveActivity?.toolCalls || 0);

    const isGlowing =
      liveActivity?.lastActivityAt &&
      Date.now() - parseUTCDate(liveActivity.lastActivityAt).getTime() < 2000;

    const displayName = isFlow ? item.name : agent?.display_name;
    const agentKind = isFlow
      ? 'flow'
      : agent?.agent_kind || agent?.session_source_type;
    const sessionSourceId = isFlow
      ? flowNode?.description || ''
      : agent?.session_source_id;
    const totalRequests = isFlow
      ? flowExecutions(flowNode)
      : agent && agentUsageRead(agent)
        ? agent.total_requests
        : null;
    const estimatedCost = isFlow
      ? flowSpendOf(flowNode, this.costVisible())
      : agentSpendOf(agent, this.costVisible());
    const costWithheld = estimatedCost.kind === 'withheld';
    const model = agent
      ? this.getAgentModelPresentation(agent)
      : {
          modelId: flowNode?.ai_model_id || null,
          label: flowNode?.ai_model_id || 'No model',
          title: flowNode?.ai_model_id || '',
        };
    const lastSeen = isFlow
      ? flowNode?.execution_stats?.last_seen_at
      : agent?.last_seen_at;
    // No aria-selected on the card: its role is link, which does not carry
    // selection, so assistive tech would ignore it. The checkbox's own state
    // and accessible name are the signal.
    return html`
      <sl-card
        class="agent-card ${liveTotal > 0 ? 'live' : ''} ${
          isGlowing ? 'glowing' : ''
        }"
        data-selection-id=${itemId}
        data-window=${windowKey ?? nothing}
        role="link"
        tabindex="0"
        @click=${() => this.navigateToCardTarget(detailUrl)}
        @keydown=${(event: KeyboardEvent) =>
          this.handleCardKeydown(event, detailUrl)}
      >
        <div class="card-stack">
          <div class="title-row">
            <div class="card-identity">
              ${
                isFlow
                  ? nothing
                  : html`
                      <div
                        class="card-select"
                        @click=${(event: Event) => event.stopPropagation()}
                        @keydown=${(event: Event) => event.stopPropagation()}
                      >
                        <list-select-checkbox
                          item-id=${itemId}
                          label=${`Select ${displayName}`}
                          ?checked=${this.selection.isSelected(itemId)}
                          ?disabled=${this.selection.busy}
                          @selection-toggle=${this.selection.handleToggleEvent}
                        ></list-select-checkbox>
                      </div>
                    `
              }
              ${
                isFlow
                  ? html`<img
                      src="/images/flow.svg"
                      class="flow-icon"
                      style="width: 24px; height: 24px; flex-shrink: 0; margin-top: 2px;"
                      alt="Flow"
                    />`
                  : renderAgentIcon(
                      agentKind,
                      'font-size: 24px; color: var(--sl-color-neutral-800); margin-top: 2px;'
                    )
              }
              <div class="identity-stack">
                <a
                  class="agent-name"
                  href=${detailUrl}
                  title=${displayName}
                  @click=${(event: Event) => event.stopPropagation()}
                  @pointerdown=${(event: Event) => event.stopPropagation()}
                  >${displayName}</a
                >
                <div class="agent-meta">
                  ${isFlow ? 'Flow' : this.getSourceLabel(agentKind)}${
                    agent && this.defaultNameHostname(agent)
                      ? ` · ${this.defaultNameHostname(agent)}`
                      : ''
                  }
                </div>
                ${
                  !isFlow && agent
                    ? this.renderAgentIdentityBadges(agent)
                    : null
                }
              </div>
            </div>
            <div class="card-buttons">
              ${
                !isFlow
                  ? this.renderAgentTalkButton(agent, 'agents-card')
                  : html`
                      <sl-badge
                        pill
                        variant=${
                          !isFlow
                            ? ''
                            : flowNode?.flow_status === 'active'
                              ? 'success'
                              : 'neutral'
                        }
                        >${
                          !isFlow
                            ? ''
                            : flowNode?.flow_status === 'active'
                              ? 'Active'
                              : 'Inactive'
                        }</sl-badge
                      >
                    `
              }
              ${
                liveTotal
                  ? html`<sl-badge variant="success" pill
                      >Live ${liveTotal}</sl-badge
                    >`
                  : null
              }
              ${
                actions.length
                  ? html`
                      <div
                        class="card-actions"
                        @click=${(event: Event) => event.stopPropagation()}
                        @keydown=${(event: Event) => event.stopPropagation()}
                      >
                        <resource-actions
                          .actions=${actions}
                          menu-only
                        ></resource-actions>
                      </div>
                    `
                  : null
              }
            </div>
          </div>

          <details
            class="card-details"
            ?open=${this.openCardDetails.has(itemId)}
            @toggle=${(event: Event) => {
              if ((event.currentTarget as HTMLDetailsElement).open)
                this.openCardDetails.add(itemId);
              else this.openCardDetails.delete(itemId);
            }}
            @click=${(event: Event) => event.stopPropagation()}
            @keydown=${(event: Event) => event.stopPropagation()}
          >
            <summary>Configuration and latest message</summary>
            <p>
              ${this.getSourceLabel(agentKind)}${sessionSourceId ? ` · ${sessionSourceId}` : ''}
            </p>
            ${
              isFlow && flowNode?.agent_type
                ? html`
                    <div
                      style="font-size: 0.85rem; color: var(--sl-color-neutral-700); margin-bottom: 8px; display: flex; align-items: center; gap: 6px;"
                    >
                      ${renderAgentIcon(
                        flowNode.agent_type,
                        'color: var(--sl-color-primary-500); width: 14px; height: 14px;'
                      )}
                      <strong>Agent Type:</strong> ${flowNode.agent_type}
                    </div>
                  `
                : ''
            }
            ${
              (isFlow && flowNode?.ai_model_id) ||
              (!isFlow &&
                ((agent as any)?.ai_model_id ||
                  (agent as any)?.configured_model_alias ||
                  (agent as any)?.latest_model_alias))
                ? html`
                    <div
                      style="font-size: 0.85rem; color: var(--sl-color-neutral-700); margin-bottom: 8px; display: flex; align-items: center; gap: 6px;"
                    >
                      <sl-icon
                        name="cpu"
                        style="color: var(--sl-color-primary-500);"
                      ></sl-icon>
                      <strong>Model:</strong>
                      ${
                        model.modelId
                          ? html`<a
                              href=${consoleHref(`/console/ai-models/${encodeURIComponent(model.modelId)}`)}
                              @pointerdown=${(event: Event) => event.stopPropagation()}
                              @click=${(event: Event) => event.stopPropagation()}
                              >${model.label}</a
                            >`
                          : html`<span>${model.label}</span>`
                      }
                    </div>
                  `
                : ''
            }
            <div
              style="font-size: 0.85rem; color: var(--sl-color-neutral-600); margin-bottom: 12px;"
            >
              ${isFlow ? '' : this.getOnboardingDescription(agent!)}
            </div>

            ${
              !isFlow && agent && this.isModelTrafficFailing(agent)
                ? html`
                    <div class="model-traffic-failing">
                      Model traffic failing:
                      <a
                        href=${
                          agent.runtime_session_id
                            ? consoleHref(
                                `/console/runtime-sessions?sessionId=${encodeURIComponent(
                                  agent.runtime_session_id
                                )}`
                              )
                            : `/console/agents/${encodeURIComponent(agent.id)}`
                        }
                        @pointerdown=${(e: Event) => e.stopPropagation()}
                        @click=${(e: Event) => e.stopPropagation()}
                        >see latest session</a
                      >
                    </div>
                  `
                : ''
            }
            ${
              liveActivity?.lastMessagePreview
                ? html`
                    <div
                      style="background: var(--sl-color-neutral-100); padding: 8px 12px; border-radius: var(--sl-border-radius-medium); margin-bottom: 12px; font-size: 0.85rem;"
                    >
                      <div
                        style="font-weight: 600; font-size: 0.75rem; text-transform: uppercase; color: var(--console-meta-color); margin-bottom: 4px;"
                      >
                        Latest from ${liveActivity.lastMessageSource || 'Agent'}
                      </div>
                      <div
                        style="color: var(--sl-color-neutral-800); overflow: hidden; text-overflow: ellipsis; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;"
                      >
                        ${liveActivity.lastMessagePreview}
                      </div>
                    </div>
                  `
                : ''
            }
            ${
              !isFlow
                ? html`
                    <div class="metric-row">
                      <span class="label">Preloop MCP Proxy</span>
                      <span class="value"
                        >${
                          agent!.mcp_proxy_configured ? 'Configured' : 'Missing'
                        }</span
                      >
                    </div>
                    <div class="metric-row">
                      <span class="label">Preloop Model Gateway</span>
                      <span class="value"
                        >${
                          agent!.model_gateway_configured
                            ? 'Configured'
                            : agent!.model_routing_disabled
                              ? 'Off (own model login)'
                              : 'Missing'
                        }</span
                      >
                    </div>
                  `
                : ''
            }
          </details>
          ${
            costWithheld
              ? nothing
              : html`<div class="metric-row" data-testid="card-spend">
                  <span class="label">Estimated spend</span>
                  <span class="value numeric"
                    >${this.renderSpend(estimatedCost, isFlow)}</span
                  >
                </div>`
          }

          <div class="metric-row">
            <span class="label">${isFlow ? 'Executions' : 'Requests'}</span>
            <span class="value numeric"
              >${totalRequests?.toLocaleString() ?? unavailableCount(isFlow)}</span
            >
          </div>

          <div class="metric-row">
            <span class="label">Last seen</span>
            ${this.renderRelativeTimestamp(
              liveActivity?.lastActivityAt || lastSeen,
              totalRequests,
              'value'
            )}
          </div>
        </div>
      </sl-card>
    `;
  }

  /**
   * Cards carry the same checkboxes as rows, in the order they are painted so
   * a shift-range means what the operator sees.
   *
   * The cards come from the same row list the selection was pruned to, which
   * is the deduplicated one: an agent that is the session behind a flow is
   * already represented by that flow's card, and painting it again gave it a
   * checkbox whose id was pruned on the next pass, so ticking it undid itself.
   */
  private renderCardsView() {
    const rows = this.selectionRows;

    return html`
      <div class="cards">
        ${
          rows.length === 0 && !this.loading
            ? this.renderEmptyState()
            : this.cardWindow.render(
                rows,
                (row) => row.id,
                (line, key) =>
                  repeat(
                    line,
                    (row) => row.id,
                    (row) =>
                      this.renderAgentCard(
                        row.source,
                        row.id === key ? key : undefined
                      )
                  )
              )
        }
      </div>
      ${rows.length > 0 ? this.renderLoadMore() : nothing}
    `;
  }

  private renderCanvas() {
    const items = this.getCanvasItems({ includeExiting: false });
    const viewport =
      items.length > AGENT_PAGE_SIZE
        ? this.shadowRoot?.querySelector('.canvas-viewport')
        : null;
    const width = viewport?.clientWidth || window.innerWidth;
    const height = viewport?.clientHeight || window.innerHeight;
    return html`
      <div
        style="position: relative; flex: 1; min-height: 500px; display: flex; flex-direction: column; overflow: visible; z-index: 10;"
      >
        <div
          class="canvas-container"
          style="flex: 1; width: 100%; height: 100%;"
        >
          ${
            this.loading && !this.agents
              ? html`
                  <div
                    style="position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center; z-index: 50; background: var(--sl-panel-background-color); backdrop-filter: blur(4px);"
                  >
                    <sl-spinner style="font-size: 2rem;"></sl-spinner>
                    <div
                      style="margin-top: 16px; font-family: monospace; color: var(--sl-color-neutral-600);"
                    >
                      Loading topology data…
                    </div>
                  </div>
                `
              : ''
          }

          <div class="controls-overlay">
            <sl-tooltip content="Zoom In" placement="left">
              <sl-button
                size="medium"
                circle
                @click=${() =>
                  this.zoom(0.2, window.innerWidth / 2, window.innerHeight / 2)}
              >
                <sl-icon name="plus"></sl-icon>
              </sl-button>
            </sl-tooltip>
            <sl-tooltip content="Reset View" placement="left">
              <sl-button size="medium" circle @click=${() => this.resetView()}>
                <sl-icon name="arrows-collapse"></sl-icon>
              </sl-button>
            </sl-tooltip>
            <sl-tooltip content="Zoom Out" placement="left">
              <sl-button
                size="medium"
                circle
                @click=${() =>
                  this.zoom(
                    -0.2,
                    window.innerWidth / 2,
                    window.innerHeight / 2
                  )}
              >
                <sl-icon name="dash"></sl-icon>
              </sl-button>
            </sl-tooltip>
          </div>

          <div class="canvas-legend">
            <div class="legend-item">
              <span
                class="legend-swatch"
                style="border-top: 2px solid var(--sl-color-primary-500);"
              ></span>
              <span>Model traffic</span>
            </div>
            <div class="legend-item">
              <span
                class="legend-swatch"
                style="border-top: 2px dashed var(--sl-color-warning-500);"
              ></span>
              <span>Tool traffic</span>
            </div>
            <div class="legend-item">
              <span
                class="legend-swatch"
                style="border-top: 2px dashed var(--sl-color-neutral-400); opacity: 0.7;"
              ></span>
              <span>Unmanaged (dashed gray)</span>
            </div>
          </div>

          <div
            class="canvas-viewport"
            @wheel=${this.handleWheel}
            @pointerdown=${this.handlePointerDown}
            @pointermove=${this.handlePointerMove}
            @pointerup=${this.handlePointerUp}
            @pointercancel=${this.handlePointerUp}
            @pointerleave=${this.handlePointerUp}
          >
            <div
              style=${styleMap({
                transform: `translate(${this.translateX}px, ${this.translateY}px) scale(${this.scale})`,
              })}
              class="canvas-content"
            >
              <div class="gateway-node">
                <div
                  class="gateway-icon ${
                    Object.values(this.liveActivity).some(
                      (v) =>
                        v.lastActivityAt &&
                        Date.now() - parseUTCDate(v.lastActivityAt).getTime() <
                          2000
                    )
                      ? 'pulsing'
                      : ''
                  }"
                >
                  <sl-icon
                    src="/assets/preloop-badge.svg"
                    style="margin-left: -5px;margin-bottom: -4px;"
                  ></sl-icon>
                </div>
                <div class="gateway-label" style="text-align: center;">
                  <div>PRELOOP GATEWAY</div>
                  ${
                    this.gatewaySummary
                      ? html`
                          <div
                            style="font-size: 0.75rem; color: var(--sl-color-primary-500); margin-top: 4px; font-weight: 500; font-family: monospace;"
                          >
                            ${this.gatewaySummary.token_usage.total_tokens.toLocaleString()}
                            Tokens ·
                            ${(
                              this.gatewaySummary.token_usage.total_tokens /
                              gatewaySummaryDays(this.gatewaySummary)
                            ).toFixed(0)}
                            / day
                          </div>
                        `
                      : ''
                  }
                </div>
              </div>

              ${this.getCanvasItems({ includeExiting: true }).map(
                (item: any) => {
                  const isFlow =
                    'flow_status' in item ||
                    ('name' in item && !('display_name' in item));
                  const agent = isFlow ? null : (item as ManagedAgentSummary);
                  const flowName = isFlow ? item.name : '';
                  const flowNode = isFlow ? (item as any) : null;
                  const totalSpend = isFlow
                    ? flowSpendOf(item, this.costVisible())
                    : agentSpendOf(agent, this.costVisible());
                  const spendWithheld = totalSpend.kind === 'withheld';
                  const totalRequests = agent
                    ? agentUsageRead(agent)
                      ? agent.total_requests
                      : null
                    : flowExecutions(item);
                  const pos = this.nodePositions[item.id] || { x: 250, y: 250 };
                  const liveActivity = this.liveActivity[item.id];
                  const liveTotal = liveActivity
                    ? liveActivity.modelCalls + liveActivity.toolCalls
                    : 0;
                  const mcpEnabled = isFlow
                    ? true
                    : this.isMcpConfigured(agent as any);
                  const modelEnabled = isFlow
                    ? true
                    : this.isModelConfigured(agent as any);
                  const modelActive = !!(
                    liveActivity?.modelCalls &&
                    liveActivity?.lastActivityAt &&
                    Date.now() -
                      parseUTCDate(liveActivity.lastActivityAt).getTime() <
                      2000
                  );
                  const toolActive = !!(
                    liveActivity?.toolCalls &&
                    liveActivity?.lastActivityAt &&
                    Date.now() -
                      parseUTCDate(liveActivity.lastActivityAt).getTime() <
                      2000
                  );
                  const distance = Math.max(
                    Math.sqrt(pos.x * pos.x + pos.y * pos.y),
                    1
                  );
                  const offsetX = (-pos.y / distance) * 8;
                  const offsetY = (pos.x / distance) * 8;

                  const lines = html`
                    <svg
                      class="connection-line ${
                        this.nodeAnimationState[item.id] || ''
                      } ${this.draggingNodeId === item.id ? 'dragging' : ''}"
                      xmlns="http://www.w3.org/2000/svg"
                    >
                      <line
                        x1="${offsetX}"
                        y1="${offsetY}"
                        x2="${pos.x + offsetX}"
                        y2="${pos.y + offsetY}"
                        stroke="${
                          isFlow
                            ? 'var(--sl-color-primary-500)'
                            : modelEnabled
                              ? modelActive
                                ? 'var(--sl-color-success-500)'
                                : 'var(--sl-color-primary-500)'
                              : 'var(--sl-color-neutral-300)'
                        }"
                        stroke-width="${
                          isFlow
                            ? '2'
                            : modelActive
                              ? '3'
                              : modelEnabled
                                ? '2'
                                : '1.25'
                        }"
                        stroke-dasharray="${modelEnabled ? '0' : '6 6'}"
                        opacity="${modelEnabled ? '1' : '0.55'}"
                      />
                      <line
                        x1="${-offsetX}"
                        y1="${-offsetY}"
                        x2="${pos.x - offsetX}"
                        y2="${pos.y - offsetY}"
                        stroke="${
                          mcpEnabled
                            ? toolActive
                              ? 'var(--sl-color-warning-300)'
                              : 'var(--sl-color-warning-500)'
                            : 'var(--sl-color-neutral-300)'
                        }"
                        stroke-width="${
                          toolActive ? '3' : mcpEnabled ? '2' : '1.25'
                        }"
                        stroke-dasharray="${mcpEnabled ? '5 4' : '6 6'}"
                        opacity="${mcpEnabled ? '1' : '0.55'}"
                      />
                    </svg>
                  `;
                  // Lines can cross the viewport even when the card is outside.
                  const x = this.translateX + pos.x * this.scale;
                  const y = this.translateY + pos.y * this.scale;
                  const margin = 2 * CANVAS_CARD_HALF_WIDTH * this.scale;
                  if (
                    items.length > AGENT_PAGE_SIZE &&
                    item.id !== this.draggingNodeId &&
                    (x < -margin ||
                      x > width + margin ||
                      y < -margin ||
                      y > height + margin)
                  )
                    return lines;
                  return html`
                    ${lines}
                    <div
                      class="agent-node ${
                        this.nodeAnimationState[item.id] || ''
                      } ${this.draggingNodeId === item.id ? 'dragging' : ''} ${
                        liveActivity?.currentBubble &&
                        Date.now() - liveActivity.currentBubble.timestamp < 6000
                          ? 'has-bubble'
                          : ''
                      }"
                      style=${styleMap({
                        left: `${pos.x}px`,
                        top: `${pos.y}px`,
                      })}
                      @pointerdown=${(e: PointerEvent) =>
                        this.handleNodePointerDown(e, item.id)}
                      @pointermove=${(e: PointerEvent) =>
                        this.handleNodePointerMove(e, item.id)}
                      @pointerup=${(e: PointerEvent) =>
                        this.handleNodePointerUp(e, item.id)}
                      @pointercancel=${(e: PointerEvent) =>
                        this.handleNodePointerUp(e, item.id)}
                    >
                      ${html`
                        <sl-card>
                          <div
                            slot="header"
                            style="display: flex; justify-content: space-between; align-items: center;"
                          >
                            <div
                              style="display: flex; gap: 8px; overflow: hidden;"
                            >
                              ${
                                isFlow
                                  ? html`<img
                                      src="/images/flow.svg"
                                      class="flow-icon"
                                      style="width: 20px; height: 20px; flex-shrink: 0;"
                                      alt="Flow"
                                    />`
                                  : renderAgentIcon(
                                      agent?.agent_kind ||
                                        agent?.session_source_type,
                                      'flex-shrink: 0; color: var(--sl-color-neutral-900); width: 20px; height: 20px;'
                                    )
                              }
                              <strong
                                style="font-size: 1rem; word-break: break-word; line-height: 1.2;"
                                >${
                                  isFlow ? flowName : agent?.display_name
                                }</strong
                              >
                            </div>
                            ${
                              !isFlow
                                ? this.renderAgentTalkButton(
                                    agent,
                                    'agents-canvas'
                                  )
                                : liveTotal > 0
                                  ? html`<sl-badge variant="success" pill pulse
                                      >Live</sl-badge
                                    >`
                                  : isFlow
                                    ? html`<sl-badge variant="success" pill
                                        >Active</sl-badge
                                      >`
                                    : ''
                            }
                          </div>
                          <div
                            style="font-size: var(--sl-font-size-small); color: var(--console-meta-color); margin-bottom: 8px; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; text-overflow: ellipsis; word-break: break-word;"
                            title="${
                              isFlow
                                ? flowNode?.description || ''
                                : agent
                                  ? this.getSourceLabel(
                                      agent.agent_kind ||
                                        agent.session_source_type
                                    )
                                  : ''
                            }"
                          >
                            ${
                              isFlow
                                ? flowNode?.description || ''
                                : agent
                                  ? this.getSourceLabel(
                                      agent.agent_kind ||
                                        agent.session_source_type
                                    )
                                  : ''
                            }
                          </div>
                          ${
                            !isFlow && agent
                              ? this.renderAgentIdentityBadges(agent)
                              : null
                          }
                          ${
                            !isFlow &&
                            agent &&
                            this.isModelTrafficFailing(agent)
                              ? html`
                                  <div class="model-traffic-failing">
                                    Model traffic failing:
                                    <a
                                      href=${
                                        agent.runtime_session_id
                                          ? consoleHref(
                                              `/console/runtime-sessions?sessionId=${encodeURIComponent(
                                                agent.runtime_session_id
                                              )}`
                                            )
                                          : `/console/agents/${encodeURIComponent(
                                              agent.id
                                            )}`
                                      }
                                      @pointerdown=${(e: Event) =>
                                        e.stopPropagation()}
                                      @click=${(e: Event) =>
                                        e.stopPropagation()}
                                      >see latest session</a
                                    >
                                  </div>
                                `
                              : ''
                          }
                          ${
                            isFlow && flowNode?.agent_type
                              ? html` <div
                                  style="font-size: 0.75rem; color: var(--sl-color-neutral-600); margin-bottom: 6px; display: flex; align-items: center; gap: 4px;"
                                >
                                  ${renderAgentIcon(
                                    flowNode.agent_type,
                                    'color: var(--sl-color-primary-500); width: 14px; height: 14px;'
                                  )}
                                  ${flowNode.agent_type}
                                </div>`
                              : ''
                          }
                          ${
                            !isFlow && (agent as any)?.ai_model_id
                              ? html` <div
                                  style="font-size: 0.75rem; color: var(--sl-color-neutral-600); margin-bottom: 6px; display: flex; align-items: center; gap: 4px;"
                                >
                                  <sl-icon
                                    name="cpu"
                                    style="color: var(--sl-color-primary-500);"
                                  ></sl-icon>
                                  <a
                                    href=${consoleHref(
                                      `/console/ai-models/${encodeURIComponent(
                                        (agent as any).ai_model_id
                                      )}`
                                    )}
                                    style="max-width: 120px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: inherit; text-decoration: underline;"
                                    @click=${(e: Event) => e.stopPropagation()}
                                    >${(agent as any).ai_model_id}</a
                                  >
                                </div>`
                              : ''
                          }
                          ${
                            isFlow && flowNode?.ai_model_id
                              ? html` <div
                                  style="font-size: 0.75rem; color: var(--sl-color-neutral-600); margin-bottom: 6px; display: flex; align-items: center; gap: 4px;"
                                >
                                  <sl-icon
                                    name="cpu"
                                    style="color: var(--sl-color-primary-500);"
                                  ></sl-icon>
                                  <a
                                    href=${consoleHref(
                                      `/console/ai-models/${encodeURIComponent(
                                        flowNode.ai_model_id
                                      )}`
                                    )}
                                    style="max-width: 120px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: inherit; text-decoration: underline;"
                                    @click=${(e: Event) => e.stopPropagation()}
                                    >${flowNode.ai_model_id}</a
                                  >
                                </div>`
                              : ''
                          }
                          ${
                            !isFlow && getVisibleAgentTags(agent?.tags).length
                              ? html` <div
                                  style="display: flex; flex-wrap: wrap; gap: 4px; margin-bottom: 8px;"
                                >
                                  ${getVisibleAgentTags(agent?.tags)
                                    .slice(0, 3)
                                    .map(
                                      ([k, v]) => html`
                                        <div
                                          style="font-size: 0.65rem; background: var(--sl-color-neutral-100); padding: 2px 6px; border-radius: 10px; color: var(--sl-color-neutral-700); max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;"
                                        >
                                          <span style="opacity: 0.7">${k}</span
                                          >${
                                            v && v !== 'true'
                                              ? html`<span
                                                    style="opacity: 0.4; margin: 0 2px;"
                                                    >=</span
                                                  >${v}`
                                              : ''
                                          }
                                        </div>
                                      `
                                    )}
                                  ${
                                    getVisibleAgentTags(agent?.tags).length > 3
                                      ? html`<div
                                          style="font-size: 0.65rem; padding: 2px;"
                                        >
                                          +${
                                            getVisibleAgentTags(agent?.tags)
                                              .length - 3
                                          }
                                        </div>`
                                      : ''
                                  }
                                </div>`
                              : ''
                          }
                          ${
                            !isFlow && agent
                              ? html` <div
                                  style="font-size: 0.78rem; color: var(--sl-color-neutral-600); margin-bottom: 8px;"
                                >
                                  ${this.getOnboardingDescription(agent)}
                                </div>`
                              : ''
                          }
                          <div
                            style="display: flex; justify-content: space-between; margin-top: 12px; font-size: 0.85rem; border-top: 1px solid var(--sl-color-neutral-200); padding-top: 8px;"
                          >
                            <div style="display: flex; flex-direction: column;">
                              <span
                                style="opacity: 0.7; font-size: 0.75rem; text-transform: uppercase;"
                                >${isFlow ? 'Execs' : 'Reqs'}</span
                              >
                              <strong
                                >${
                                  totalRequests ?? unavailableCount(isFlow)
                                }</strong
                              >
                            </div>
                            ${
                              spendWithheld
                                ? nothing
                                : html`<div
                                    data-testid="canvas-spend"
                                    style="display: flex; flex-direction: column; text-align: center;"
                                  >
                                    <span
                                      style="opacity: 0.7; font-size: 0.75rem; text-transform: uppercase;"
                                      >Spend</span
                                    >
                                    <strong
                                      >${this.renderSpend(totalSpend, isFlow)}</strong
                                    >
                                  </div>`
                            }
                            <div
                              style="display: flex; flex-direction: column; text-align: right;"
                            >
                              <span
                                style="opacity: 0.7; font-size: 0.75rem; text-transform: uppercase;"
                                >Last Seen</span
                              >
                              ${this.renderRelativeTimestamp(
                                liveActivity?.lastActivityAt ||
                                  (isFlow
                                    ? item.execution_stats?.last_seen_at
                                    : agent?.last_seen_at),
                                totalRequests,
                                'canvas-last-seen'
                              )}
                            </div>
                          </div>
                        </sl-card>
                      `}
                    </div>
                  `;
                }
              )}
            </div>
          </div>
        </div>

        <!-- Speech bubbles overlay container outside the overflow-hidden boundary -->
        <div class="canvas-bubbles-overlay">
          <div
            style=${styleMap({
              position: 'absolute',
              inset: '0',
              transform: `translate(${this.translateX}px, ${this.translateY}px) scale(${this.scale})`,
              transformOrigin: '0 0',
              overflow: 'visible',
            })}
          >
            ${items.map((item) => {
              const pos = this.nodePositions[item.id];
              if (!pos) return '';
              const liveActivity = this.liveActivity[item.id];
              const isVisible =
                liveActivity?.currentBubble &&
                Date.now() - liveActivity.currentBubble.timestamp < 6000;
              if (!isVisible) return '';

              return html`
                <div
                  style=${styleMap({
                    position: 'absolute',
                    left: `${pos.x}px`,
                    top: `${pos.y}px`,
                    width: '0',
                    height: '0',
                    overflow: 'visible',
                  })}
                >
                  <div
                    class="agent-speech-bubble visible ${
                      liveActivity?.currentBubble?.source === 'Tool'
                        ? 'tool-bubble'
                        : ''
                    }"
                  >
                    <div class="speech-source">
                      ${liveActivity?.currentBubble?.source || 'Agent'}
                    </div>
                    <div class="speech-text">
                      ${liveActivity?.currentBubble?.text || ''}
                    </div>
                  </div>
                </div>
              `;
            })}
          </div>
        </div>
      </div>
    `;
  }

  async openConsoleForm({ id, signal }: FormRequest): Promise<void> {
    if (!['agent.add', 'agent.onboard'].includes(id) || signal.aborted) return;
    if (this.inventorySession) {
      if (
        !hasPermission(
          this.inventorySession.permissions,
          'manage_own_agents'
        ) ||
        (id === 'agent.onboard' &&
          !hasPermission(this.inventorySession.permissions, 'manage_agents'))
      )
        return;
      this.adding = id === 'agent.add';
    }
    this.hasAutoOpenedOnboarding = true;
    this.showOnboardingDialog = true;
    signal.addEventListener(
      'abort',
      () => {
        this.showOnboardingDialog = false;
      },
      { once: true }
    );
    await focusFormTitle(
      this,
      signal,
      this.showsProductionAdd ? 'add-agent' : undefined
    );
  }

  /**
   * Back to what opened Onboard: the page's own button, also when Add or
   * Find opened it from the header, never the document body.
   */
  private returnOnboardingFocus(adding = this.adding): void {
    if (!this.isConnected || this.resolving) return;
    if (this.inventorySession) {
      if (this.inventorySession.cache.disposed) return;
      const inventory =
        this.renderRoot.querySelector('agent-inventory')?.shadowRoot;
      const primary = inventory?.querySelector<HTMLElement>(
        '.actions sl-button[variant=primary]'
      );
      const more = inventory?.querySelector<HTMLElement>(
        '.actions sl-button[slot=trigger]'
      );
      (adding ? (primary ?? more) : (more ?? primary))?.focus({
        preventScroll: true,
      });
      return;
    }
    const buttons = [
      ...this.renderRoot.querySelectorAll<HTMLElement>('sl-button'),
    ].filter((b) => b.textContent?.trim() === 'Onboard existing agent');
    const target = this.onboardingOrigin?.isConnected
      ? this.onboardingOrigin
      : buttons[0];
    this.onboardingOrigin = undefined;
    target?.focus({ preventScroll: true });
  }

  /** The production setup replaces the wizard only in the new console. */
  private get showsProductionAdd(): boolean {
    return (
      this.adding &&
      this.productionAdd &&
      !!this.inventorySession &&
      !this.inventorySession.cache.disposed
    );
  }

  /** New console `?dialog=onboard`; `?onboard=` keeps the classic wizard. */
  private get showsGuidedOnboard(): boolean {
    const params = new URL(
      this.directoryAddress || location.href,
      location.origin
    ).searchParams;
    return (
      !!this.inventorySession &&
      !this.inventorySession.cache.disposed &&
      params.get('dialog') === 'onboard' &&
      !params.has('onboard')
    );
  }

  private renderOnboardingDialog() {
    if (this.showsGuidedOnboard)
      return html`<onboard-agents
        .session=${this.inventorySession!}
        .address=${this.directoryAddress}
        @onboard-close=${() => {
          this.showOnboardingDialog = false;
        }}
      ></onboard-agents>`;
    if (this.showsProductionAdd)
      return this.showOnboardingDialog
        ? html`<add-agent
            .session=${this.inventorySession!}
            @agent-created=${() => void this.loadAgents()}
            @other-setup=${async () => {
              this.productionAdd = false;
              await focusFormTitle(this, new AbortController().signal);
            }}
            @setup-close=${() => {
              this.showOnboardingDialog = false;
              void this.updateComplete.then(() =>
                this.returnOnboardingFocus(true)
              );
            }}
          ></add-agent>`
        : nothing;
    return html`
      <sl-dialog
        label=${this.adding ? 'Add an agent' : 'Onboard an existing agent'}
        ?open=${this.showOnboardingDialog}
        @sl-after-hide=${(e: Event) => {
          if (e.target === e.currentTarget) {
            this.showOnboardingDialog = false;
            this.returnOnboardingFocus();
          }
        }}
        style="--width: 760px;"
      >
        ${
          this.showOnboardingDialog
            ? html`
                <preloop-deploy-wizard
                  initial-path=${this.adding ? 'custom' : 'govern'}
                  remember-onboarding
                  .aiModels=${this.aiModels}
                  .computeFeatureEnabled=${this.computeFeatureEnabled}
                  .edition=${this.edition}
                  .isAdmin=${this.isAdmin}
                  @deploy-custom-agent-success=${() => {
                    if (this.inventorySession) void this.loadAgents();
                  }}
                  @deploy-agent-success=${this.handleDeployAgentSuccess}
                  @deploy-wizard-done=${() => {
                    this.showOnboardingDialog = false;
                    void this.loadAgents();
                  }}
                  @deploy-cancel=${() => {
                    this.showOnboardingDialog = false;
                  }}
                ></preloop-deploy-wizard>
              `
            : nothing
        }
      </sl-dialog>
    `;
  }

  private handleDeployAgentSuccess(event: CustomEvent): void {
    const mockAgent = visibleAgent(event.detail.agent, !!this.access?.canSpend);
    if (this.agents) {
      this.agents = {
        ...this.agents,
        items: [mockAgent, ...this.agents.items],
        total: this.agents.total + 1,
      };
    } else {
      this.agents = {
        query: null,
        agent_kind: null,
        last_seen_after: null,
        status: 'all',
        items: [mockAgent],
        total: 1,
        limit: 50,
        offset: 0,
      };
    }
    this.requestUpdate();
  }

  /**
   * The Agents frame over an optional view: shell tabs, one state sentence,
   * a switch between the list and the optional views, and Add an agent.
   *
   * @returns The header for Usage and cost, Cards or Canvas.
   */
  private renderModeHeader() {
    const permissions = currentConsoleSession()?.permissions ?? null;
    // Cost figures follow view_cost; do not promise them.
    const cost = this.costVisible();
    const views = [
      ['', 'List'],
      ['metrics', cost ? 'Usage and cost' : 'Usage'],
      ['cards', 'Cards'],
      ['canvas', 'Canvas'],
    ] as const;
    const href = (view: string): string => {
      const url = new URL(location.href);
      if (view) url.searchParams.set('view', view);
      else url.searchParams.delete('view');
      return url.pathname + url.search + url.hash;
    };
    const sentence = {
      metrics: cost
        ? 'All-time agent requests, flow executions, tokens and estimated cost.'
        : 'All-time agent requests, flow executions and tokens.',
      cards: cost
        ? 'Each agent as a card with its state, model and cost.'
        : 'Each agent as a card with its state and model.',
      canvas: 'Agents and the flows they reach, drawn as a map.',
    }[this.modeBody as 'metrics' | 'cards' | 'canvas'];
    // A narrow screen paints cards for every view; say so instead of
    // promising a table or a map that is not there.
    const narrow =
      this.effectiveView === 'cards' && this.modeBody !== 'cards'
        ? ' On a narrow screen agents show as cards.'
        : '';
    const add = hasPermission(permissions, 'manage_own_agents');
    return html`<view-header
      directory
      headerText="Agents"
      description=${sentence + narrow}
      width="extra-wide"
    >
      <div class="mode-actions" slot="main-column">
        <nav class="mode-switch" aria-label="Agents view">
          ${views.map(
            ([view, label]) =>
              html`<a
                href=${href(view)}
                data-mode=${view || 'list'}
                @click=${() => {
                  if (view !== 'metrics')
                    saveViewMode(VIEW_MODE_KEY, view || 'list');
                }}
                aria-current=${this.modeBody === view ? 'page' : nothing}
                >${label}</a
              >`
          )}
        </nav>
        ${
          add
            ? html`<sl-button
                size="small"
                variant="primary"
                href="/console/agents?dialog=add"
                >Add an agent</sl-button
              >`
            : nothing
        }
      </div>
    </view-header>`;
  }

  render() {
    if (
      this.resolving &&
      this.inlineExtensions &&
      !consoleSessionResolving() &&
      !currentConsoleSession()
    ) {
      return html`<p role="alert">
        You cannot review discoveries here. An account admin can review your
        access.
        <a href="/console">Home</a>
      </p>`;
    }
    if (this.resolving) return html`<sl-skeleton effect="none"></sl-skeleton>`;
    if (this.inlineExtensions && this.inventorySession) {
      return html`<extension-directory
        .session=${this.inventorySession}
        .address=${this.directoryAddress}
        .features=${this.featureFlags}
        @agents-action=${(event: CustomEvent<string>) => {
          if (event.detail === 'onboard')
            Router.go('/console/agents?dialog=onboard');
          else this.directoryAction(event.detail);
        }}
      ></extension-directory>`;
    }
    if (this.inlineExtensions) {
      return html`<view-header
          headerText="Extensions"
          width="extra-wide"
        ></view-header>
        <extension-inventory-settings></extension-inventory-settings>
        <extension-inventory></extension-inventory>`;
    }
    return html`
      <div
        class="page ${
          this.effectiveView === 'canvas' ? 'page-canvas-wrapper' : ''
        }"
      >
        ${this.renderOnboardingDialog()}

        <sl-dialog
          label="Deploy a new agent"
          ?open=${this.showDeployDialog}
          @sl-after-hide=${(e: Event) => {
            if (e.target === e.currentTarget) {
              this.showDeployDialog = false;
            }
          }}
          style="--width: 650px;"
        >
          ${
            this.showDeployDialog
              ? html`<preloop-deploy-wizard
                  initial-path="deploy"
                  .aiModels=${this.aiModels}
                  ?modelsFromHost=${!this.inventorySession}
                  .computeFeatureEnabled=${this.computeFeatureEnabled}
                  .edition=${this.edition}
                  .isAdmin=${this.isAdmin}
                  @deploy-flow-success=${() => {
                    this.showDeployDialog = false;
                    void this.loadAgents();
                  }}
                  @deploy-agent-success=${this.handleDeployAgentSuccess}
                  @deploy-wizard-done=${() => {
                    this.showDeployDialog = false;
                    void this.loadAgents();
                  }}
                  @deploy-cancel=${() => (this.showDeployDialog = false)}
                ></preloop-deploy-wizard>`
              : nothing
          }
        </sl-dialog>

        ${
          this.inventorySession
            ? html`
                ${new URL(this.directoryAddress, location.origin).searchParams.has('reviewType') ? keyed(this.directoryAddress, html`<discovery-type-review .session=${this.inventorySession} .address=${this.directoryAddress}></discovery-type-review>`) : nothing}
                <agent-inventory
                  .address=${this.showsGuidedOnboard ? agentListAddress(this.directoryAddress).href : this.directoryAddress}
                  .session=${this.inventorySession}
                  .features=${this.featureFlags}
                  .pending=${this.actionAgentId || ''}
                  .actions=${(agent: ManagedAgentSummary) => this.getCardActions(agent, { includeTalk: true })}
                  @agents-action=${(event: CustomEvent<string>) => this.directoryAction(event.detail)}
                ></agent-inventory>
                ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
              `
            : html`
                <div class="content-bounds ${this.pageBoxClass}">
                  ${
                    this.modeBody
                      ? this.renderModeHeader()
                      : html`${currentConsoleSession()?.enabled ? html`<a href="/console/agents">Back to all agents</a>` : nothing}
                          <view-header
                            headerText="Agents"
                            description=${!this.agents || this.agents.items.length ? '' : 'Agents connected to Preloop: their gateway credentials, MCP access, and live status. Onboard agents you already run with the CLI, or deploy new ones.'}
                            width="extra-wide"
                          >
                            <div
                              slot="main-column"
                              style="display: flex; gap: var(--sl-spacing-small); align-items: center;"
                            >
                              <sl-button
                                variant="default"
                                @click=${() => {
                                  this.showDeployDialog = true;
                                }}
                              >
                                <sl-icon
                                  slot="prefix"
                                  name="cloud-arrow-up"
                                ></sl-icon>
                                Deploy new agent
                              </sl-button>
                              <sl-button
                                variant="primary"
                                @click=${(e: Event) => {
                                  this.onboardingOrigin =
                                    e.currentTarget as HTMLElement;
                                  this.showOnboardingDialog = true;
                                }}
                              >
                                <sl-icon slot="prefix" name="plus-lg"></sl-icon>
                                Onboard existing agent
                              </sl-button>
                            </div>
                          </view-header>
                          ${isNewConsole() && this.featureFlags.preloop_agent === true ? html`<sl-button variant="text" href="/console/agents/preloop_agent">Preloop agent · Built in</sl-button>` : nothing}`
                  }

                  <sl-dialog
                    label="Extensions"
                    class="extensions-dialog"
                    style="--width: min(1400px, 96vw);"
                    ?open=${this.extensionsOpen}
                    @sl-after-hide=${(event: Event) => {
                      if (event.target === event.currentTarget)
                        this.extensionsOpen = false;
                    }}
                  >
                    ${
                      this.extensionsMounted
                        ? html`<extension-inventory-settings></extension-inventory-settings>
                            <extension-inventory></extension-inventory>`
                        : nothing
                    }
                  </sl-dialog>
                  <list-toolbar
                    .search=${this.searchQuery}
                    searchPlaceholder='Search name, tags:env=prod, owner:"Jane Doe"'
                    toggleLabel="Agents view"
                    .view=${this.currentView}
                    .views=${this.modeBody ? [] : AGENTS_VIEW_MODES}
                    ?selecting=${this.selection.count > 0}
                    @search-change=${this.handleSearchChange}
                    @view-change=${this.handleViewChange}
                  >
                    ${
                      this.modeBody
                        ? nothing
                        : html`<sl-button
                            class="extensions-entry"
                            @click=${this.openExtensions}
                          >
                            <sl-icon slot="prefix" name="puzzle"></sl-icon>
                            Extensions
                            (${this.extensionCountUnavailable ? 'count unavailable' : (this.extensionCount ?? '…')})
                          </sl-button>`
                    }
                    <sl-dropdown stay-open-on-select>
                      <sl-button slot="trigger" caret variant="default">
                        Agent kinds
                        (${
                          this.agentKinds.length ===
                          AVAILABLE_AGENT_KINDS.length
                            ? 'All'
                            : this.agentKinds.length
                        })
                      </sl-button>
                      <div
                        style="padding: var(--sl-spacing-medium); background: var(--sl-panel-background-color); border: solid 1px var(--sl-panel-border-color); border-radius: var(--sl-border-radius-medium); box-shadow: var(--sl-shadow-large); display: flex; flex-direction: column; gap: var(--sl-spacing-small); min-width: 200px;"
                      >
                        <sl-checkbox
                          .checked=${
                            this.agentKinds.length ===
                            AVAILABLE_AGENT_KINDS.length
                          }
                          .indeterminate=${
                            this.agentKinds.length > 0 &&
                            this.agentKinds.length <
                              AVAILABLE_AGENT_KINDS.length
                          }
                          @sl-change=${(e: any) =>
                            this.handleAgentKindChange('all', e.target.checked)}
                        >
                          Select all
                        </sl-checkbox>
                        <sl-divider
                          style="margin: var(--sl-spacing-x-small) 0;"
                        ></sl-divider>
                        ${AVAILABLE_AGENT_KINDS.map(
                          (kind) => html`
                            <sl-checkbox
                              .checked=${this.agentKinds.includes(kind.value)}
                              @sl-change=${(e: any) =>
                                this.handleAgentKindChange(
                                  kind.value,
                                  e.target.checked
                                )}
                            >
                              ${kind.label}
                            </sl-checkbox>
                          `
                        )}
                      </div>
                    </sl-dropdown>

                    <sl-select
                      class="last-seen-filter"
                      label="Last seen"
                      value=${this.lastSeenAfter}
                      @sl-change=${this.handleLastSeenAfterChange}
                    >
                      <sl-option value="all">All time</sl-option>
                      <sl-option value="last_10_minutes"
                        >Last 10 minutes</sl-option
                      >
                      <sl-option value="last_1_hour">Last 1 hour</sl-option>
                      <sl-option value="last_24_hours">Last 24 hours</sl-option>
                      <sl-option value="last_7_days">Last 7 days</sl-option>
                    </sl-select>
                    ${this.effectiveView === 'canvas' ? this.renderLoadMore() : nothing}
                    <span slot="count">${this.resultsLabel}</span>
                    ${this.renderKindFilterNotice()}
                    ${
                      // The numbers are lifetime totals; the Last seen filter picks
                      // which agents are listed, not the window they cover (B-02).
                      this.effectiveView === 'list' && this.resultsLabel
                        ? html`<span
                            slot="count"
                            class="usage-window"
                            data-testid="agents-usage-window"
                            title=${
                              this.costVisible()
                                ? 'Agent requests, flow executions, tokens and spend are totals over all time'
                                : 'Agent requests, flow executions and tokens are totals over all time'
                            }
                          >
                            · all time</span
                          >`
                        : nothing
                    }
                    ${this.renderBulkBar()}
                  </list-toolbar>
                  ${
                    this.showingAgentSnapshot
                      ? html`<p role="status">
                          ${
                            this.error
                              ? 'Showing saved agents. Refresh failed.'
                              : 'Showing saved agents while refreshing.'
                          }
                        </p>`
                      : nothing
                  }
                  ${
                    this.error
                      ? html`<sl-alert open variant="danger" class="mx-6 mb-4"
                          >${this.error}</sl-alert
                        >`
                      : null
                  }
                </div>

                ${
                  this.effectiveView === 'canvas'
                    ? this.renderCanvas()
                    : this.effectiveView === 'list'
                      ? this.renderListView()
                      : this.renderCardsView()
                }
                ${
                  this.effectiveView === 'canvas' || this.modeBody
                    ? nothing
                    : html`<div class="content-bounds ${this.pageBoxClass}">
                        <discovered-agents-panel
                          hideExtensions
                        ></discovered-agents-panel>
                        ${
                          this.featureFlags.copilot_seat_activity === true
                            ? html`<copilot-activity-panel
                                enabled
                                inventory
                              ></copilot-activity-panel>`
                            : nothing
                        }
                      </div>`
                }
              `
        }
      </div>
    `;
  }
}
