import '../../components/builtin-agent-settings';
import { consoleSessionReady } from '../../console-session';
import { isNewConsole } from '../../utils/console-preferences';
import { consoleHref } from '../../console-route-aliases';
import { confirmAgentOffboard } from '../../components/agent-offboard-dialog';
import { claimedBadge } from '../../utils/claimed-identity';
import '../../components/approval-readiness';
import { REST_API_PREFIX } from '../../api-path';
import { formatRelativeTime } from '../../utils/date';
import { formatCount, formatCountExact } from '../../utils/count-format';
import { ConsoleStatus } from '../../controllers/console-status';
import { parseUTCDate } from '../../utils/date';
import { formatUsd, formatUsdExact } from '../../utils/money';
import {
  agentSpend,
  type AgentAccess,
  readAgentAccess,
  visibleAgent,
  watchAgentAccess,
  forgetAgentSnapshots,
  renderSpend,
  spendFigure,
} from './agent-spend';
import { subscriptionEstimate } from '../../utils/subscription-estimate';
import {
  LitElement,
  css,
  html,
  unsafeCSS,
  TemplateResult,
  nothing,
  PropertyValues,
} from 'lit';
import { customElement, property, state } from 'lit/decorators.js';

import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import '@shoelace-style/shoelace/dist/components/details/details.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import '@shoelace-style/shoelace/dist/components/tooltip/tooltip.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import '../../components/governance-rule-set-editor.ts';
import '../../components/budget-policy-editor.ts';
import '../../components/tools-editor-component.ts';
import '../../components/tool-cost-flags-panel.ts';
import '../../components/preloop-session-observer.ts';
import { WITHHELD_SESSION_COST } from '../../utils/session-observer';
import '../../components/token-figures.ts';
import '../../components/view-header.ts';
import '../../components/resource-actions.ts';
import '../../components/agent-notes-tab';
import '../../components/agent-credentials-card';
import '../../components/upstream-connections';
import type { AgentCredentialsCard } from '../../components/agent-credentials-card';
import type { ManagedAgentCredentialCreateResult } from '../../api';
import type { AgentNotesTab } from '../../components/agent-notes-tab';
import { NOTES_FIRST_PAGE } from '../../components/agent-notes-tab';
import '../../components/talk-button.ts';
import '../../components/time-range-select.ts';
import '../../components/confirm-dialog.ts';
import '../../components/agent-manual-setup.ts';
import type { ManualSetupCancelledDetail } from '../../components/agent-manual-setup';
import { confirmDialog } from '../../components/confirm-dialog';
import type { ResourceAction } from '../../components/resource-actions.ts';
import { actionsFor } from '../../actions';
import {
  AGENT_LIFECYCLE_WORDING,
  agentLifecycleReason,
  type AgentLifecycleMove,
} from '../../actions/agent-actions';
import {
  fetchWithAuth,
  getApprovalWorkflows,
  getAgentGovernance,
  getAccountGovernanceDefaults,
  getAccountAgent,
  getFeatures,
  getAIModels,
  getTools,
  getMCPServers,
  removeAccountAgent,
  updateAgentGovernance,
  updateAccountAgent,
  getFlows,
  getUserProfile,
  listOperatorNotesPage,
} from '../../api';
import '../../components/owner-consent-control';
import {
  SESSION_CONSENT_LABEL,
  SESSION_CONSENT_OPTIONS,
  SESSION_CONSENT_OWNER_ONLY,
  type SessionStartConsent,
} from '../../utils/owner-consent';
import type {
  ManagedAgentDetailResponse,
  ManagedAgentDevice,
  ManagedAgentModelBindingSummary,
  ManagedAgentServerActivitySummary,
  ManagedAgentSummary,
  ManagedAgentToolActivitySummary,
  ManagedAgentUsageAggregate,
  ManagedAgentUsageByModel,
  RuntimeSessionActivityItem,
  RuntimeSessionSummary,
  SubjectGovernanceConfig,
} from '../../types';
import type { AccessRuleSummary } from '../../components/governance-rule-set-editor';
import consoleStyles from '../../styles/console-styles.css?inline';
import { userHref } from '../../utils/user-href';
import {
  deviceLabel,
  fleetHref,
  osLabel,
  runnerStateChip,
} from '../../device-fleet-api';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import {
  normalizeScopedToolRules,
  serializeScopedToolRules,
  type ScopedToolRules,
} from '../../utils/scoped-governance';
import { getAgentControlState } from '../../utils/agent-control';
import { isCliOnboardableAgentKind } from '../../utils/agent-kinds';
import { renderAgentIcon } from '../../utils/agent-icons';
import {
  findModelForAllowedEntry,
  gatewayAliasForModel,
} from '../../utils/model-allowlist';
import { hasInAppHistory } from '../../utils/in-app-history';
import {
  REMOVE_AGENT_CONSEQUENCE,
  getAgentLifecycleLabel,
  getAgentLifecycleVariant,
  getAgentSourceLabel,
  getAgentStatusChip,
  getSystemAgentTags,
  getVisibleAgentTags,
  WAITING_FOR_LOCAL_CONFIG,
  WAITING_FOR_LOCAL_CONFIG_LABEL,
} from '../../utils/agent-display';
import { consoleDialogStyles } from '../../styles/console-dialog';
import '../../components/capability-extension';
import '../../components/desktop-view';
import '../../components/desktop-enable';
import '../../components/extension-inventory';
import '../../components/extension-context';
import {
  canResumeSetup,
  gatewayExample,
  setupUrl,
} from '../../utils/agent-setup';
import { currentConsoleSession } from '../../console-session';
import { isNewConsole } from '../../utils/console-preferences';
import { hasPermission } from '../../permissions';
import {
  type DesktopEndpoint,
  canTakeDesktopControl,
  listOnlineDesktopEndpoints,
} from '../../desktop-api';

function withoutSessionSpend(
  session: RuntimeSessionSummary
): RuntimeSessionSummary {
  return { ...session, ...WITHHELD_SESSION_COST };
}

interface GovernanceToolDefinition {
  name: string;
  description?: string;
  schema?: Record<string, unknown>;
}

/** The subset of an account AI model the allowlist editor keys on. */
type AllowedModelCandidate = {
  id: string;
  name: string;
  provider_name?: string;
  model_identifier?: string;
  meta_data?: Record<string, unknown> | null;
};

/**
 * The spend window offered on the summary strip. Same vocabulary and same
 * control as the Overview usage card, so "30d" means the same thing and looks
 * the same wherever it is offered.
 */
/** Sessions per page on the agent page (and per "Load more"). */
export const AGENT_SESSION_PAGE = 20;
/** The server's largest session page (`session_limit` <= 100). */
const AGENT_SESSION_MAX_PAGE = 100;
/** Live events coalesce for this long before a refresh. */
const LIVE_REFRESH_DEBOUNCE_MS = 250;
/** At most one live refresh per this interval on a busy agent. */
export const LIVE_REFRESH_INTERVAL_MS = 15_000;

const SPEND_RANGE_OPTIONS: Array<{ value: string; label: string }> = [
  { value: 'day', label: '24h' },
  { value: 'week', label: '7d' },
  { value: 'month', label: '30d' },
  { value: 'year', label: '1y' },
];

/**
 * A uuid anywhere in an identifier, including a prefixed one
 * ("agent-1f8c...", "flow-execution/1f8c..."), so the strip can shorten the
 * uuid and keep the part that carries meaning.
 */
const UUID_IN_IDENTIFIER =
  /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i;

@customElement('agent-detail-view')
export class AgentDetailView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @property({ type: String })
  agentId = '';

  @state()
  private extensionsOpened = false;

  @state()
  private credentialsOpened = false;

  @state()
  private extensionCount: { count: number; more: boolean } | null = null;

  @state()
  private agent: ManagedAgentSummary | null = null;

  @state()
  private aggregate: ManagedAgentUsageAggregate | null = null;

  // Section reads race the lightweight identity. A refusal on any one of
  // them wins over earlier figures until the next full detail load.
  @state() private spendWithheld = false;
  @state() private sessionsWithheld = false;

  private access: AgentAccess | null = null;
  private stopWatchingAccess?: () => void;

  private get hideCost(): boolean {
    return (
      this.spendWithheld ||
      !this.agent ||
      !!this.agent.cost_withheld ||
      !!this.agent.is_shared
    );
  }

  private clearSpend(): void {
    this.spendWithheld = true;
    this.aggregate = null;
    this.usageByModel = [];
    if (this.agent) this.agent = visibleAgent(this.agent, false);
    this.sessions = this.sessions.map(withoutSessionSpend);
  }

  private clearSessions(withheld = true): void {
    this.sessionsWithheld = withheld;
    this.sessions = [];
    this.sessionTotal = null;
    this.sessionsLoading = this.sessionsLoadingMore = false;
    this.sessionsError = null;
    this.activityByServer = [];
    this.activityByTool = [];
    this.liveActivity = { modelCalls: 0, toolCalls: 0, lastActivityAt: null };
    if (this.selectedSessionId) {
      const url = new URL(window.location.href);
      if (url.searchParams.get('session') === this.selectedSessionId) {
        url.searchParams.delete('session');
        window.history.replaceState(window.history.state, '', url);
      }
      this.selectedSessionId = null;
    }
  }

  private checkAccess(
    detail: ManagedAgentDetailResponse | null,
    access: AgentAccess
  ): void {
    if (!access.canReadSessions || detail?.sessions_withheld)
      this.clearSessions();
    if (
      !access.canSpend ||
      detail?.agent?.cost_withheld ||
      detail?.agent?.is_shared
    ) {
      if (!this.spendWithheld)
        forgetAgentSnapshots(access.scope ?? this.access?.scope ?? null);
      this.clearSpend();
    }
    this.access = access;
  }

  /** Machines the agent is reported on; empty when unknown. */
  @state()
  private devices: ManagedAgentDevice[] = [];

  @state()
  private usageByModel: ManagedAgentUsageByModel[] = [];

  @state()
  private activityByServer: ManagedAgentServerActivitySummary[] = [];

  @state()
  private activityByTool: ManagedAgentToolActivitySummary[] = [];

  @state()
  private sessions: RuntimeSessionSummary[] = [];

  /** Sessions across all pages; null until known (or on an older server). */
  @state() private sessionTotal: number | null = null;
  /** True while the first session page of this agent is being read. */
  @state() private sessionsLoading = false;
  @state() private sessionsLoadingMore = false;
  @state() private sessionsError: string | null = null;
  /** The per-model usage read failed; the Models tab says so. */
  @state() private usageError: string | null = null;
  /**
   * Tab sections already read for this agent and range. The header is one
   * light call; each tab reads its own section the first time it opens.
   */
  private loadedSections = new Set<'sessions' | 'usage_by_model'>();
  private sectionGeneration = 0;
  /** When the last live refresh ran, to space them out on a busy agent. */
  private lastLiveRefreshAt = 0;

  @state()
  private activeTab:
    | 'sessions'
    | 'tools'
    | 'models'
    | 'vnc'
    | 'desktop'
    | 'ssh'
    | 'dashboard'
    | 'associated-flows'
    | 'extensions'
    | 'credentials'
    | 'notes' = 'sessions';

  /**
   * First page of this agent's notes, read after the header so the tab can
   * say "Notes (N)". The notes themselves render only in the Notes tab.
   */
  @state() private notesPage: {
    notes: import('../../types').OperatorNote[];
    total: number;
  } | null = null;
  private notesPageAgentId = '';
  /**
   * Bumped when a note is sent so a notes read that started earlier cannot
   * put the pre-send page back.
   */
  private notesSendEpoch = 0;
  /** The tab label's count; follows sends without replacing the page. */
  @state() private notesTotal: number | null = null;

  /**
   * Online desktop endpoints linked to this agent (#870). Empty while the
   * server has desktop views off or absent, which hides the Desktop tab.
   */
  @state() private desktopEndpoints: DesktopEndpoint[] = [];
  @state() private canControlDesktop = false;
  /** `manage_agents`: may enable a desktop on the agent's host (#1566). */
  @state() private canManageAgents = false;
  @state() private canViewApprovalReadiness = false;

  @state()
  private associatedFlows: any[] = [];
  @state() private associatedFlowsLoaded = false;
  @state() private associatedFlowsLoading = false;
  @state() private associatedFlowsError: string | null = null;

  @state()
  private sshTerminalOutput: string[] = [
    'Preloop Secure Agent Shell (Hermes Node)',
    'Logged in as preloop-agent. System: Alpine Linux 3.19',
    'Type "help" to list available custom shell actions.',
    '',
  ];

  @state()
  private sshCommandText = '';

  @state()
  private loading = true;

  @state()
  private error: string | null = null;

  @state()
  private initialized = false;

  @state()
  private availableUsers: Array<{
    id: string;
    username: string;
    email: string;
  }> = [];

  @state()
  private mcpServers: any[] = [];

  @state()
  private selectedOwnerUserId = '';

  @state()
  private editableDisplayName = '';

  @state()
  private actionLoading = false;

  /**
   * The agent whose manual setup panel stays in the Credentials tab. Set when
   * a pending setup ends while the page is open, so the panel's own report of
   * what happened is not lost when the agent reloads without the pending state.
   */
  @state()
  private manualSetupPinnedFor: string | null = null;

  @state()
  private liveActivity = {
    modelCalls: 0,
    toolCalls: 0,
    lastActivityAt: null as string | null,
  };

  @state()
  private budgetTimeRange: 'day' | 'week' | 'month' | 'year' = 'month';

  @state()
  private governance: SubjectGovernanceConfig = {
    allowed_models: [],
    model_budgets: {},
    tool_rules: {},
    tool_enabled_overrides: {},
    approval_workflow_id: null,
    native_tool_approvals: null,
  };

  /**
   * Account-wide native tool-approval default this agent inherits when its
   * own setting is null. Loaded best-effort; null means unknown.
   */
  @state()
  private accountNativeApprovalDefault: 'enforce' | 'off' | null = null;

  @state()
  private allowedModelsText = '';

  /**
   * Last server-confirmed governance config; model-editor saves roll back to
   * this on failure so toggles never show unpersisted selections.
   */
  private confirmedGovernance: SubjectGovernanceConfig | null = null;

  /** Serializes available-model saves so rapid toggles cannot race. */
  private modelSaveChain: Promise<void> = Promise.resolve();

  @state()
  private modelBudgetsText = '{}';

  @state()
  private scopedToolRules: ScopedToolRules = {};

  @state()
  private toolEnabledOverrides: Record<string, boolean> = {};

  @state()
  private toolCatalog: GovernanceToolDefinition[] = [];

  @state()
  private approvalWorkflows: any[] = [];

  @state()
  private availableModels: any[] = [];

  @state()
  private featureFlags: { [key: string]: boolean | string[] } = {};

  @state()
  private governanceToolToAdd = '';

  @state()
  private showTagsDialog = false;

  @state()
  private tagsDialogInput = '';

  @state()
  private governanceCustomToolName = '';

  @state()
  private isFullscreen = false;

  private unsubscribeRealtime?: () => void;
  private refreshTimer: number | null = null;

  static styles = [
    consoleDialogStyles,
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }

      /* The session pane sits straight in the tab: a card here put the
         session list and transcript three surfaces deep. */
      .sessions-card.flat::part(base) {
        background: transparent;
        border: none;
        box-shadow: none;
      }

      .page,
      .stack,
      .timeline {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-large);
      }

      .summary-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
        gap: var(--sl-spacing-medium);
      }

      .header-actions {
        display: flex;
        flex-wrap: wrap;
        justify-content: flex-end;
        align-items: center;
        gap: var(--sl-spacing-small);
        flex: 1;
        min-width: min(100%, 360px);
      }

      .split-pane-layout {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-large);
      }

      .split-pane-layout > sl-card {
        max-width: 100%;
        overflow: hidden;
      }

      @media (max-width: 1000px) {
        .split-pane-layout {
          grid-template-columns: 1fr;
        }
      }

      /* Depth limit: two. A stat inside a card is spacing and type, not a
         second box with its own fill and border. */
      .stat-card {
        border: none;
        padding: var(--sl-spacing-medium);
        background: transparent;
      }

      .summary-grid .stat-card {
        border-color: transparent;
        box-shadow: none;
      }

      .stat-label,
      .meta-line,
      .timeline-meta,
      .empty-state,
      .loading-state {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
      }

      .stat-label {
        display: inline-flex;
        align-items: center;
        gap: var(--sl-spacing-2x-small);
      }

      .stat-value {
        margin-top: var(--sl-spacing-2x-small);
        font-size: 1.35rem;
        font-weight: 700;
        color: var(--sl-color-neutral-900);
      }

      .hero {
        display: flex;
        justify-content: space-between;
        align-items: start;
        gap: var(--sl-spacing-medium);
        flex-wrap: wrap;
      }

      .hero-title {
        font-size: 1.25rem;
        font-weight: 600;
        color: var(--sl-color-neutral-900);
      }

      /* Facts about the agent live on one hairline row between the header and
         the tabs (DESIGN "Strip, not cards"): kind, source id, config
         reference and status on the left, the spend the page is scoped to on
         the right. The card this replaced held two meta lines and one number
         above 100px of nothing. */
      /* One setting on a hairline row under the strip: label left, control
         and its help to the right. No card (depth limit two). */
      .consent-row {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        gap: 8px var(--sl-spacing-medium);
        padding: 12px 0;
        border-bottom: 1px solid
          var(--console-hairline, var(--sl-color-neutral-200));
        font-size: var(--console-text-body, var(--sl-font-size-small));
      }
      .consent-label {
        font-weight: 600;
        min-width: 14em;
      }
      .consent-row owner-consent-control {
        flex: 1 1 20em;
      }

      .summary-strip {
        display: grid;
        grid-template-columns: minmax(0, 1fr);
        container-type: inline-size;
        align-items: baseline;
        justify-content: space-between;
        gap: 8px var(--sl-spacing-medium);
        padding: 12px 0;
        border-top: 1px solid
          var(--console-hairline, var(--sl-color-neutral-200));
        border-bottom: 1px solid
          var(--console-hairline, var(--sl-color-neutral-200));
        color: var(--sl-color-neutral-900);
        font-size: var(--console-text-body, var(--sl-font-size-small));
        font-variant-numeric: tabular-nums;
      }

      .strip-facts {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 6px;
        min-width: 0;
      }

      .strip-facts .strip-id {
        font-family: var(--sl-font-mono);
        font-size: var(--sl-font-size-small);
        color: var(--sl-color-neutral-700);
        overflow-wrap: anywhere;
      }

      .strip-facts sl-copy-button::part(button) {
        padding: 0 2px;
      }

      .strip-devices,
      .strip-device {
        display: inline-flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 6px;
      }
      .strip-devices {
        gap: 6px 12px;
      }
      .strip-devices a {
        color: var(--console-link-color);
      }

      .strip-sep {
        color: var(--console-meta-color, var(--sl-color-neutral-500));
      }

      /* Keep a dedicated row while asynchronous totals replace placeholders. */
      .strip-spend {
        min-block-size: 4.5rem;
        align-content: center;
        min-width: 0;
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-x-small);
      }

      @container (min-width: 68rem) {
        .strip-spend {
          min-block-size: 2.5rem;
        }
      }

      .strip-spend .strip-label,
      .strip-devices .strip-label,
      .strip-spend .strip-requests {
        color: var(--console-meta-color, var(--sl-color-neutral-600));
        font-size: var(--sl-font-size-small);
      }

      .strip-spend .strip-tokens {
        display: inline-flex;
        align-items: baseline;
      }

      .strip-spend .strip-value {
        font-weight: var(--sl-font-weight-semibold);
      }

      .strip-spend .strip-estimate {
        color: var(--sl-color-neutral-600);
      }

      /* The identity trail is rare (only a re-keyed agent has one) and does
         not belong on the fact row, so it sits under it in the meta register. */
      .strip-identity {
        margin-top: var(--sl-spacing-x-small);
      }

      .section-header {
        display: flex;
        justify-content: space-between;
        align-items: center;
        gap: var(--sl-spacing-medium);
        width: 100%;
      }

      .badge-row {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-small);
      }

      /* "Recently active" is real but not live: a fainter tint of the same
         tone, no border (wave 4 depth limit). */
      .status-chip.outline::part(base),
      .live-chip.outline::part(base) {
        background-color: color-mix(
          in srgb,
          var(--sl-color-success-500) 8%,
          transparent
        );
        color: var(--sl-color-success-800);
        border-width: 0;
      }

      .capability-chip::part(base) {
        text-transform: none;
      }

      /* Tags are the operator's own labels, so they stay quiet: text with a
         leading icon, no pill at all. */
      .tag-chip::part(base) {
        background-color: transparent;
        color: var(--console-meta-color);
        border-width: 0;
        padding: 2px 0;
        text-transform: none;
        font-weight: var(--sl-font-weight-normal);
      }

      .tag-chip-value {
        opacity: 0.7;
      }

      .tag-chip sl-icon {
        font-size: 13px;
        vertical-align: -2px;
        margin-right: 3px;
      }

      .server-badges {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-2x-small);
      }

      .session-link {
        color: var(--sl-color-primary-700);
        text-decoration: none;
      }

      .session-link:hover {
        text-decoration: underline;
      }

      .timeline-item {
        border-bottom: 1px solid var(--sl-color-neutral-200);
        padding-bottom: var(--sl-spacing-medium);
      }

      .timeline-item:last-child {
        border-bottom: none;
        padding-bottom: 0;
      }

      .timeline-title {
        font-weight: 600;
        color: var(--sl-color-neutral-900);
      }

      .loading-state,
      .empty-state {
        text-align: center;
        padding: var(--sl-spacing-x-large);
      }

      .session-skeleton {
        display: grid;
        gap: var(--sl-spacing-x-small);
        max-width: 360px;
      }

      .session-skeleton sl-skeleton {
        height: 14px;
      }

      .session-skeleton sl-skeleton:nth-child(2n) {
        margin-bottom: var(--sl-spacing-medium);
      }

      .loading-state sl-spinner {
        font-size: 2rem;
        margin-bottom: var(--sl-spacing-small);
      }

      .control-row {
        display: flex;
        gap: var(--sl-spacing-small);
        flex-wrap: wrap;
        align-items: end;
      }

      .control-row sl-select {
        min-width: 220px;
      }

      /* No decorative gradient: the control card is a card like the others,
         and its subject is stated by its title. */
      .agent-control-card::part(base) {
        background: var(--console-surface);
      }

      .agent-control-panel {
        display: grid;
        grid-template-columns: minmax(0, 1fr) minmax(240px, 320px);
        gap: var(--sl-spacing-large);
        align-items: start;
      }

      .agent-control-composer {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-medium);
      }

      .agent-control-status {
        border-left: 1px solid var(--console-hairline);
        padding: var(--sl-spacing-medium);
        background: transparent;
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-small);
      }

      .agent-settings,
      .strip-technical {
        font-size: var(--console-text-meta);
      }
      .agent-settings summary,
      .strip-technical summary {
        cursor: pointer;
      }
      .agent-settings {
        margin: 8px 0;
      }
      .manual-setup {
        margin-top: var(--sl-spacing-large);
        max-width: 60rem;
      }
      .manual-setup pre {
        white-space: pre-wrap;
        overflow-wrap: anywhere;
      }
      .manual-setup h3 {
        font-size: var(--console-text-card-title);
      }
      .agent-settings p {
        margin: 8px 0;
      }
      .agent-control-status-title {
        color: var(--sl-color-neutral-900);
        font-weight: var(--sl-font-weight-semibold);
      }

      @media (max-width: 900px) {
        .agent-control-panel {
          grid-template-columns: 1fr;
        }
      }
    `,
  ];

  @state()
  private changeOwnerDialogOpen = false;

  @state()
  private updateBudgetsDialogOpen = false;

  @state()
  private budgetsDialogJson = '{}';

  @state() private selectedSessionId: string | null = null;

  @state() private builtinTab = 'activity';

  onBeforeEnter(location: { params: { agentId?: string }; search?: string }) {
    const nextAgentId = location.params.agentId ?? '';
    const changed = this.agentId !== nextAgentId;
    this.agentId = nextAgentId;

    // Honor a ?tab= deep-link (e.g. optimization "Scope tools" links here with
    // ?tab=tools to land directly on the Tools & Governance tab).
    const params = new URLSearchParams(
      location.search ?? window.location.search
    );
    this.selectedSessionId = params.get('session');
    const requestedTab = params.get('tab');
    this.builtinTab = requestedTab || 'activity';
    if (this.selectedSessionId) this.activeTab = 'sessions';
    const validTabs = [
      'sessions',
      'tools',
      'models',
      'vnc',
      'desktop',
      'ssh',
      'dashboard',
      'associated-flows',
      'notes',
      'extensions',
      'credentials',
    ];
    if (requestedTab && validTabs.includes(requestedTab)) {
      this.activeTab = requestedTab as typeof this.activeTab;
    }

    if (this.initialized && changed) {
      ++this.detailLoadGeneration;
      ++this.editorContextGeneration;
      this.editorContextRequest = null;
      this.editorContextReady = false;
      this.agent = null;
      ++this.associatedFlowsGeneration;
      this.associatedFlowsLoading = false;
      this.associatedFlowsLoaded = false;
      this.associatedFlowsError = null;
      this.associatedFlows = [];
      this.loading = true;
      void this.loadData();
    }
  }

  protected willUpdate(changed: PropertyValues): void {
    super.willUpdate(changed);
    if (changed.has('agentId')) {
      this.extensionCount = null;
      this.extensionsOpened = false;
      this.credentialsOpened = false;
      this.manualSetupPinnedFor = null;
    }
    // Mount each inventory on first use and retain it between tab switches.
    // This also preserves one-time keys and an in-progress setup on this page.
    if (this.activeTab === 'extensions') this.extensionsOpened = true;
    if (this.activeTab === 'credentials') this.credentialsOpened = true;
  }

  connectedCallback(): void {
    super.connectedCallback();
    this.stopWatchingAccess = watchAgentAccess((reason) => {
      forgetAgentSnapshots(this.access?.scope ?? null);
      this.clearSpend();
      const keepPage = reason === 'cost' && !!this.agent && !this.loading;
      if (keepPage) {
        // Re-read the sections without unmounting the observer or editors.
        // Existing rows remain masked until their own replies arrive.
        this.spendWithheld = false;
        this.loadedSections.clear();
        this.sessionsChain = null;
      } else if (reason !== 'refresh') {
        this.clearSessions();
        this.agent = null;
      }
      this.access = null;
      this.loadInFlight = null;
      ++this.spendGeneration;
      ++this.sectionGeneration;
      const generation = ++this.detailLoadGeneration;
      queueMicrotask(() => {
        if (
          this.isConnected &&
          this.agentId &&
          generation === this.detailLoadGeneration
        )
          void this.loadData(keepPage);
      });
    });
    this.connectRealtime();
    document.addEventListener('visibilitychange', this.handleVisibilityChange);
    if (!this.initialized) {
      this.initialized = true;
      if (this.agentId) {
        void this.loadData();
      }
    }
  }

  protected updated(changed: PropertyValues): void {
    super.updated(changed);
    if (
      changed.has('activeTab') &&
      this.agentId &&
      this.isConnected &&
      (this.activeTab === 'tools' || this.activeTab === 'models')
    ) {
      void this.ensureEditorContext();
    }
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.stopWatchingAccess?.();
    this.clearSpend();
    this.access = null;
    this.initialized = false;
    this.loadInFlight = null;
    ++this.sectionGeneration;
    ++this.detailLoadGeneration;
    ++this.editorContextGeneration;
    ++this.associatedFlowsGeneration;
    this.associatedFlowsLoading = false;
    this.unsubscribeRealtime?.();
    document.removeEventListener(
      'visibilitychange',
      this.handleVisibilityChange
    );
    ++this.spendGeneration;
    if (this.refreshTimer !== null) {
      window.clearTimeout(this.refreshTimer);
      this.refreshTimer = null;
    }
  }

  private connectRealtime(): void {
    const unsubscribers = [
      unifiedWebSocketManager.subscribe('managed_agents', (message) =>
        this.handleResourceEvent(message, false)
      ),
      unifiedWebSocketManager.subscribe('runtime_sessions', (message) =>
        this.handleResourceEvent(message, true)
      ),
      unifiedWebSocketManager.subscribe('agent_control', (message) =>
        this.handleAgentControlEvent(message)
      ),
      unifiedWebSocketManager.subscribe('gateway_activity', (message) =>
        this.handleGatewayActivity(message)
      ),
      unifiedWebSocketManager.subscribe('audit', (message) =>
        this.handleResourceEvent(message, false)
      ),
    ];
    this.unsubscribeRealtime = () => {
      for (const unsubscribe of unsubscribers) {
        unsubscribe();
      }
    };
    void unifiedWebSocketManager.connect();
  }

  private hiddenRefreshPending = false;
  private pendingRefreshSections = new Set<'identity' | 'sessions' | 'spend'>();
  private sectionRefreshInFlight: Promise<void> | null = null;

  private handleResourceEvent(message: any, sessionOnly: boolean): void {
    const payload = message?.payload ?? message ?? {};
    const agentEvent =
      message?.topic === 'managed_agents' ||
      String(message?.type ?? '').startsWith('managed_agent_');
    const agentIds = [
      payload.managed_agent_id,
      payload.agent_id,
      message?.managed_agent_id,
      message?.agent_id,
      payload.resource_type === 'managed_agent'
        ? payload.resource_id
        : undefined,
      ...(agentEvent
        ? [payload.id, payload.survivor_id, payload.duplicate_id]
        : []),
    ].filter((id) => typeof id === 'string' && id);
    const sessionId =
      payload.runtime_session_id ??
      message?.runtime_session_id ??
      (payload.resource_type === 'runtime_session'
        ? payload.resource_id
        : undefined);
    const matches = agentIds.length
      ? agentIds.includes(this.agentId)
      : (sessionId &&
          (sessionId === this.agent?.runtime_session_id ||
            this.sessions.some((session) => session.id === sessionId))) ||
        (this.agent &&
          payload.runtime_principal_id &&
          payload.runtime_principal_type === this.agent.session_source_type &&
          payload.runtime_principal_id === this.agent.session_source_id);
    if (!matches) return;
    this.scheduleRefresh(
      sessionOnly ? ['sessions'] : ['identity', 'sessions', 'spend']
    );
  }

  private handleVisibilityChange = (): void => {
    if (document.hidden) {
      if (this.refreshTimer !== null) {
        window.clearTimeout(this.refreshTimer);
        this.refreshTimer = null;
        this.hiddenRefreshPending = true;
      }
    } else if (this.hiddenRefreshPending) {
      this.hiddenRefreshPending = false;
      this.scheduleRefresh([]);
    }
  };

  private async refreshPendingSections(): Promise<void> {
    if (this.sectionRefreshInFlight) return;
    const sections = this.pendingRefreshSections;
    this.pendingRefreshSections = new Set();
    const request = sections.has('identity')
      ? this.loadData(true)
      : Promise.all([
          sections.has('sessions')
            ? this.loadSessions({ refresh: true })
            : Promise.resolve(),
          sections.has('spend') ? this.loadSpend() : Promise.resolve(),
        ]).then(() => undefined);
    this.sectionRefreshInFlight = request;
    try {
      await request;
    } finally {
      this.sectionRefreshInFlight = null;
      if (this.pendingRefreshSections.size && this.isConnected)
        this.scheduleRefresh([]);
    }
  }

  /**
   * Live events re-read the header and the open tab, at most once per
   * LIVE_REFRESH_INTERVAL_MS. A busy agent emits audit and session events
   * several times a second; refetching on each kept the page permanently
   * loading and multiplied the server's work by the number of viewers.
   */
  private scheduleRefresh(
    sections: Array<'identity' | 'sessions' | 'spend'> = [
      'identity',
      'sessions',
      'spend',
    ]
  ): void {
    for (const section of sections) this.pendingRefreshSections.add(section);
    if (document.hidden) {
      this.hiddenRefreshPending = true;
      return;
    }
    if (!this.agentId || this.refreshTimer !== null) {
      return;
    }
    const wait = Math.max(
      LIVE_REFRESH_DEBOUNCE_MS,
      this.lastLiveRefreshAt + LIVE_REFRESH_INTERVAL_MS - Date.now()
    );
    this.refreshTimer = window.setTimeout(() => {
      this.refreshTimer = null;
      this.lastLiveRefreshAt = Date.now();
      void this.refreshPendingSections();
    }, wait);
  }

  private detailLoadGeneration = 0;
  private associatedFlowsGeneration = 0;
  private editorContextGeneration = 0;
  private editorContextAgentId = '';
  private editorContextReadyGeneration = -1;
  private editorContextRequest: Promise<void> | null = null;
  @state() private editorContextReady = false;
  @state() private editorContextError: string | null = null;

  private loadInFlight: Promise<void> | null = null;
  private liveRefreshQueued = false;
  private explicitRefreshWaiters = 0;

  private async loadData(isSoftRefresh = false): Promise<void> {
    if (this.loadInFlight) {
      // Coalesce live events into one trailing read so changes made after the
      // current request started are delivered without concurrent page reloads.
      if (isSoftRefresh) {
        this.liveRefreshQueued = true;
        await this.loadInFlight;
        return;
      }
      this.explicitRefreshWaiters += 1;
      try {
        await this.loadInFlight;
      } finally {
        this.explicitRefreshWaiters -= 1;
      }
      return this.loadData();
    }
    this.liveRefreshQueued = false;
    const pending = this.performLoadData(isSoftRefresh);
    this.loadInFlight = pending;
    try {
      await pending;
    } finally {
      if (this.loadInFlight === pending) {
        this.loadInFlight = null;
        if (this.liveRefreshQueued && this.explicitRefreshWaiters === 0) {
          this.liveRefreshQueued = false;
          if (this.isConnected) void this.loadData(true);
        }
      }
    }
  }

  private async performLoadData(isSoftRefresh: boolean): Promise<void> {
    const generation = ++this.detailLoadGeneration;
    if (this.agentId === 'preloop_agent') {
      await consoleSessionReady();
      if (generation !== this.detailLoadGeneration) return;
      this.requestUpdate();
      return;
    }
    if (!this.agentId) {
      if (!isSoftRefresh) this.error = 'Missing agent id.';
      this.loading = false;
      return;
    }

    if (!isSoftRefresh) {
      this.loading = true;
      this.error = null;
      this.editorContextReady = false;
      ++this.editorContextGeneration;
      this.editorContextRequest = null;
      if (this.agent?.id !== this.agentId) {
        this.agent = null;
        this.associatedFlowsLoaded = false;
        this.associatedFlows = [];
      }
      this.spendWithheld = false;
      this.sessionsWithheld = false;
      this.aggregate = null;
      this.usageByModel = [];
      this.usageError = null;
      this.activityByServer = [];
      this.activityByTool = [];
      if (this.loadedSectionsAgentId !== this.agentId) {
        this.sessions = [];
        this.sessionTotal = null;
      }
      this.loadedSections = new Set();
      this.sessionsChain = null;
      this.sessionsLoadingMore = false;
      ++this.sectionGeneration;
    }

    // Identity, sessions and spend have independent critical paths.
    void this.loadActiveTabData(isSoftRefresh);
    const access = readAgentAccess();
    const identity = getAccountAgent(this.agentId, {
      include: [],
      lightweight: true,
    });
    void this.loadSpend();
    try {
      await Promise.all([
        identity.then(async (detail) => {
          const verified = await access;
          if (generation !== this.detailLoadGeneration) return;
          this.checkAccess(detail, verified);
          this.agent = visibleAgent(detail.agent, !this.spendWithheld);
          this.devices = detail.devices ?? [];
          this.selectedOwnerUserId = detail.agent.owner_user_id ?? '';
          if (!isSoftRefresh)
            this.editableDisplayName = detail.agent.display_name;
          this.loading = false;
        }),
        (isSoftRefresh
          ? Promise.resolve(this.availableUsers)
          : this.fetchUsers()
        )
          .then((users) => {
            if (generation === this.detailLoadGeneration)
              this.availableUsers = users;
          })
          .catch(() => undefined),
        getFeatures()
          .then((features) => {
            if (generation === this.detailLoadGeneration)
              this.featureFlags = features?.features || {};
          })
          .catch(() => undefined),
      ]);
      if (generation !== this.detailLoadGeneration) return;
      if (!isSoftRefresh) {
        this.liveActivity = {
          modelCalls: 0,
          toolCalls: 0,
          lastActivityAt: null,
        };
      }
      if (this.activeTab === 'tools' || this.activeTab === 'models')
        void this.ensureEditorContext(isSoftRefresh);
      if (this.activeTab === 'associated-flows')
        void this.loadAssociatedFlows(true);
      if (!isSoftRefresh) void this.loadDesktopEndpoints(generation);
      if (!isSoftRefresh) void this.loadNotesPage();
    } catch (error) {
      const verified = await access;
      if (generation !== this.detailLoadGeneration) return;
      this.checkAccess(null, verified);
      this.clearSpend();
      forgetAgentSnapshots(verified.scope);
      console.error('Failed to load managed agent detail:', error);
      if (!isSoftRefresh) {
        const message =
          error instanceof Error
            ? error.message
            : 'Failed to load managed agent';
        if (this.agent) this.editorContextError = message;
        else this.error = message;
      }
    } finally {
      if (!isSoftRefresh && generation === this.detailLoadGeneration) {
        this.loading = false;
      }
    }
  }

  private loadedSectionsAgentId = '';

  /** `start_date` of the spend range picked on the summary strip. */
  private rangeStartDate(): string | undefined {
    const day = 24 * 60 * 60 * 1000;
    const span = {
      day,
      week: 7 * day,
      month: 30 * day,
      year: 365 * day,
    }[this.budgetTimeRange];
    return span ? new Date(Date.now() - span).toISOString() : undefined;
  }

  @state() private spendLoading = false;
  @state() private spendError: string | null = null;
  private spendGeneration = 0;

  private async loadSpend(): Promise<void> {
    const generation = ++this.spendGeneration;
    const agentId = this.agentId;
    this.spendLoading = true;
    this.spendError = null;
    const access = readAgentAccess();
    try {
      const detail = await getAccountAgent(agentId, {
        lightweight: true,
        include: ['aggregate'],
        start_date: this.rangeStartDate(),
      });
      const verified = await access;
      if (generation !== this.spendGeneration || agentId !== this.agentId)
        return;
      this.checkAccess(detail, verified);
      this.aggregate = this.spendWithheld ? null : detail.aggregate;
    } catch (error) {
      const verified = await access;
      if (generation !== this.spendGeneration || agentId !== this.agentId)
        return;
      this.aggregate = null;
      this.checkAccess(null, verified);
      forgetAgentSnapshots(verified.scope);
      this.spendError =
        error instanceof Error ? error.message : 'Could not load spend';
    } finally {
      if (generation === this.spendGeneration) this.spendLoading = false;
    }
  }

  private refreshSpendRange(): void {
    void this.loadSpend();
    this.loadedSections.delete('usage_by_model');
    if (this.activeTab === 'models') void this.loadUsageByModel(true);
  }

  /** In-flight first reads, so a tab opened twice reads its section once. */
  private sectionRequests = new Map<string, Promise<void>>();

  /** Read the open tab's section, once per agent and range (or to refresh). */
  private loadActiveTabData(refresh = false): Promise<void> {
    const section =
      this.activeTab === 'sessions'
        ? 'sessions'
        : this.activeTab === 'models'
          ? 'usage_by_model'
          : null;
    if (!section) return Promise.resolve();
    const key = `${section}:${this.sectionGeneration}:${refresh}`;
    const pending = this.sectionRequests.get(key);
    if (pending) return pending;
    const request = (
      section === 'sessions'
        ? this.loadSessions({ refresh })
        : this.loadUsageByModel(refresh)
    ).finally(() => this.sectionRequests.delete(key));
    this.sectionRequests.set(key, request);
    return request;
  }

  /**
   * One page of the agent's sessions, light rows only: a session's events
   * load when the observer opens it. A refresh re-reads as many rows as are
   * shown, so "Load more" pages survive live updates.
   */
  /** Session reads run one after another, so none lands on a newer page. */
  private sessionsChain: Promise<void> | null = null;

  private loadSessions(
    options: { refresh?: boolean; more?: boolean } = {}
  ): Promise<void> {
    const generation = this.sectionGeneration;
    const agentId = this.agentId;
    const read = () => {
      if (
        this.sessionsWithheld ||
        generation !== this.sectionGeneration ||
        agentId !== this.agentId
      )
        return Promise.resolve();
      return this.readSessions(options);
    };
    // Dispatch the first page before spend. Serialize subsequent reads so a
    // refresh cannot overtake Load more and invalidate its offset.
    const next = this.sessionsChain ? this.sessionsChain.then(read) : read();
    this.sessionsChain = next.catch(() => undefined);
    return next;
  }

  /**
   * One read of the agent's session rows. A refresh re-reads the first
   * page (up to the server's 100) and keeps any rows loaded past it, so
   * "Load more" pages survive live updates.
   */
  private async readSessions(options: {
    refresh?: boolean;
    more?: boolean;
  }): Promise<void> {
    const agentId = this.agentId;
    if (!agentId) return;
    if (
      !options.refresh &&
      !options.more &&
      this.loadedSections.has('sessions')
    )
      return;
    const generation = this.sectionGeneration;
    const more = Boolean(options.more);
    const limit = more
      ? AGENT_SESSION_PAGE
      : Math.min(
          AGENT_SESSION_MAX_PAGE,
          Math.max(AGENT_SESSION_PAGE, this.sessions.length)
        );
    if (more) this.sessionsLoadingMore = true;
    else if (!options.refresh) this.sessionsLoading = true;
    this.sessionsError = null;
    const access = readAgentAccess();
    try {
      const detail = await getAccountAgent(agentId, {
        include: ['sessions'],
        lightweight: true,
        session_limit: limit,
        session_offset: more ? this.sessions.length : 0,
      });
      const verified = await access;
      if (generation !== this.sectionGeneration || agentId !== this.agentId)
        return;
      this.checkAccess(detail, verified);
      if (this.sessionsWithheld) return;
      const rows = detail.sessions;
      const total =
        typeof detail.session_total === 'number' ? detail.session_total : null;
      // Older servers can omit the section or return an empty unpaged list.
      // Evict old pages without preventing a later authorized refresh.
      if (
        !Array.isArray(rows) ||
        (!rows.length && total === null && this.sessions.length)
      ) {
        this.clearSessions(false);
      } else {
        const fresh = rows.map((row) =>
          this.spendWithheld || row.cost_withheld
            ? withoutSessionSpend(row)
            : row
        );
        // A new refusal must also remove old prices outside this page.
        const previous = fresh.some((row) => row.cost_withheld)
          ? this.sessions.map(withoutSessionSpend)
          : this.sessions;
        if (more) {
          const merged = new Map(previous.map((row) => [row.id, row]));
          for (const row of fresh) merged.set(row.id, row);
          this.sessions = [...merged.values()];
        } else {
          // New sessions may have pushed previously loaded rows past the cap.
          const head = new Set(fresh.map((row) => row.id));
          this.sessions =
            fresh.length === limit &&
            previous.length > limit &&
            total !== null &&
            total > limit
              ? [...fresh, ...previous.filter((row) => !head.has(row.id))]
              : fresh;
        }
        this.sessionTotal = total;
      }
      this.loadedSections.add('sessions');
      this.loadedSectionsAgentId = agentId;
    } catch (error) {
      const verified = await access;
      if (generation !== this.sectionGeneration || agentId !== this.agentId)
        return;
      this.checkAccess(null, verified);
      if (this.sessionsWithheld) return;
      this.sessionsError =
        error instanceof Error ? error.message : 'Could not load sessions';
    } finally {
      if (generation === this.sectionGeneration) {
        this.sessionsLoading = false;
        this.sessionsLoadingMore = false;
      }
    }
  }

  /** Per-model usage for the Models & spend tab, in the strip's range. */
  private async loadUsageByModel(refresh = false): Promise<void> {
    const agentId = this.agentId;
    if (!agentId || (!refresh && this.loadedSections.has('usage_by_model')))
      return;
    const generation = this.sectionGeneration;
    const range = this.budgetTimeRange;
    // Drop the previous failure as the read starts, so Retry does not
    // keep the old banner up while the new read is in flight.
    this.usageError = null;
    const access = readAgentAccess();
    try {
      const detail = await getAccountAgent(agentId, {
        start_date: this.rangeStartDate(),
        include: ['usage_by_model'],
        lightweight: true,
      });
      const verified = await access;
      if (
        generation !== this.sectionGeneration ||
        agentId !== this.agentId ||
        range !== this.budgetTimeRange
      )
        return;
      this.checkAccess(detail, verified);
      this.usageByModel = this.spendWithheld
        ? []
        : (detail.usage_by_model ?? []);
      this.usageError = null;
      this.loadedSections.add('usage_by_model');
    } catch (error) {
      const verified = await access;
      if (
        generation !== this.sectionGeneration ||
        agentId !== this.agentId ||
        range !== this.budgetTimeRange
      )
        return;
      this.checkAccess(null, verified);
      this.usageByModel = [];
      this.loadedSections.delete('usage_by_model');
      this.usageError =
        error instanceof Error ? error.message : 'Could not load model usage';
    }
  }

  /** Editor catalogs are needed only after opening Tools or Models. */
  private ensureEditorContext(refresh = false): Promise<void> {
    if (!this.agent || this.agent.id !== this.agentId) return Promise.resolve();
    if (this.editorContextRequest) return this.editorContextRequest;
    if (this.editorContextReady && !refresh) return Promise.resolve();
    const generation = this.editorContextGeneration;
    const agentId = this.agentId;
    const reuseCatalogs = this.editorContextReady;
    this.editorContextError = null;
    let request!: Promise<void>;
    request = (async () => {
      try {
        const [governance, tools, servers, workflows, models, defaults] =
          await Promise.all([
            getAgentGovernance(agentId),
            reuseCatalogs ? Promise.resolve(this.toolCatalog) : getTools(),
            reuseCatalogs ? Promise.resolve(this.mcpServers) : getMCPServers(),
            reuseCatalogs
              ? Promise.resolve(this.approvalWorkflows)
              : getApprovalWorkflows(),
            reuseCatalogs
              ? Promise.resolve(this.availableModels)
              : getAIModels(),
            getAccountGovernanceDefaults().catch(() => null),
          ]);
        if (
          generation !== this.editorContextGeneration ||
          agentId !== this.agentId ||
          !this.isConnected
        )
          return;
        this.availableModels = models || [];
        this.governance = governance.config;
        this.confirmedGovernance = governance.config;
        this.accountNativeApprovalDefault =
          defaults?.defaults.native_tool_approvals ?? null;
        this.scopedToolRules = normalizeScopedToolRules(
          governance.config.tool_rules
        );
        this.toolEnabledOverrides =
          governance.config.tool_enabled_overrides || {};
        this.allowedModelsText = this.formatAllowedModelsText(
          governance.config.allowed_models
        );
        this.modelBudgetsText = JSON.stringify(
          governance.config.model_budgets || {},
          null,
          2
        );
        this.toolCatalog = tools || [];
        this.mcpServers = servers || [];
        this.approvalWorkflows = workflows || [];
        this.availableModels = models || [];
        this.editorContextAgentId = agentId;
        this.editorContextReadyGeneration = generation;
        this.editorContextReady = true;
      } catch (error) {
        if (
          generation !== this.editorContextGeneration ||
          agentId !== this.agentId ||
          !this.isConnected
        )
          return;
        this.editorContextReady = false;
        this.editorContextError =
          error instanceof Error
            ? error.message
            : 'Could not load editor settings';
      } finally {
        if (this.editorContextRequest === request)
          this.editorContextRequest = null;
      }
    })();
    this.editorContextRequest = request;
    return request;
  }

  private async loadAssociatedFlows(refresh = false): Promise<void> {
    if (this.associatedFlowsLoading || (this.associatedFlowsLoaded && !refresh))
      return;
    this.associatedFlowsLoading = true;
    this.associatedFlowsError = null;
    const generation = ++this.associatedFlowsGeneration;
    const agentId = this.agentId;
    try {
      const flows = await getFlows();
      if (
        generation !== this.associatedFlowsGeneration ||
        agentId !== this.agentId ||
        !this.isConnected
      )
        return;
      this.associatedFlows = (flows || []).filter((flow: any) => {
        try {
          const config =
            typeof flow.agent_config === 'string'
              ? JSON.parse(flow.agent_config)
              : flow.agent_config;
          return (
            config?.execution_path === 'persistent' &&
            config.target_agent_id === agentId
          );
        } catch {
          return false;
        }
      });
      this.associatedFlowsLoaded = true;
    } catch (error) {
      if (
        generation !== this.associatedFlowsGeneration ||
        agentId !== this.agentId ||
        !this.isConnected
      )
        return;
      console.warn('Failed to load associated flows', error);
      this.associatedFlowsError = 'Could not load associated flows.';
    } finally {
      if (
        generation === this.associatedFlowsGeneration &&
        agentId === this.agentId
      )
        this.associatedFlowsLoading = false;
    }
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

  private getSourceLabel(sourceType: string | null | undefined): string {
    return getAgentSourceLabel(sourceType);
  }

  private getLifecycleVariant(): string {
    if (!this.agent) return 'neutral';
    return getAgentLifecycleVariant(this.agent);
  }

  /** Lifecycle, then the one agent state; never "Active now" (recency). */
  private getLifecycleLabel(): string {
    if (!this.agent) return 'Unknown';
    return getAgentLifecycleLabel(this.agent);
  }

  private getOnboardingVariant(): string {
    if (!this.agent) return 'neutral';
    if (this.agent.onboarding_state === 'fully_onboarded') return 'success';
    if (
      this.agent.onboarding_state === 'mcp_proxy_only' ||
      this.agent.onboarding_state === 'gateway_only' ||
      this.agent.onboarding_state === WAITING_FOR_LOCAL_CONFIG
    ) {
      return 'warning';
    }
    return 'neutral';
  }

  private getOnboardingLabel(): string {
    if (!this.agent) return 'Unknown';
    if (this.agent.onboarding_state === 'fully_onboarded')
      return 'Fully onboarded';
    if (this.agent.onboarding_state === 'mcp_proxy_only') return 'MCP only';
    if (this.agent.onboarding_state === 'gateway_only') return 'Gateway only';
    if (this.agent.onboarding_state === WAITING_FOR_LOCAL_CONFIG) {
      return WAITING_FOR_LOCAL_CONFIG_LABEL;
    }
    return 'Incomplete';
  }

  private getOnboardingDescription(): string {
    if (!this.agent) return 'This agent is not fully managed by Preloop yet.';
    if (this.agent.onboarding_state === 'fully_onboarded') {
      return 'Tool calls and model traffic both flow through Preloop.';
    }
    if (this.agent.onboarding_state === 'mcp_proxy_only') {
      return 'Tool calls flow through Preloop, but model traffic is still direct.';
    }
    if (this.agent.onboarding_state === 'gateway_only') {
      return 'Model traffic flows through Preloop, but MCP tool traffic is still direct.';
    }
    if (this.agent.onboarding_state === WAITING_FOR_LOCAL_CONFIG) {
      return 'Onboarding is waiting for a config change to be applied where the agent runs.';
    }
    return 'This agent is not fully managed by Preloop yet.';
  }

  private getParsedModelBudgets(): Record<
    string,
    { monthly_usd_limit?: number }
  > {
    try {
      const parsed = JSON.parse(this.modelBudgetsText || '{}');
      return parsed && typeof parsed === 'object' ? parsed : {};
    } catch {
      return {};
    }
  }

  private getConfiguredModelBindings(): ManagedAgentModelBindingSummary[] {
    return this.agent?.configured_models || [];
  }

  private getPrimaryConfiguredModelAlias(): string | null {
    const primaryBinding = this.getConfiguredModelBindings().find(
      (binding) => binding.is_primary
    );
    return (
      primaryBinding?.gateway_alias?.trim() ||
      this.agent?.configured_model_alias?.trim() ||
      null
    );
  }

  private getConfiguredModelBinding(
    model: string
  ): ManagedAgentModelBindingSummary | null {
    return (
      this.getConfiguredModelBindings().find(
        (binding) => binding.gateway_alias === model
      ) || null
    );
  }

  private getDisplayedAgentModels(): string[] {
    const configuredModel = this.getPrimaryConfiguredModelAlias();
    const budgets = this.getParsedModelBudgets();
    const models = new Set<string>();

    if (configuredModel) models.add(configuredModel);
    for (const binding of this.getConfiguredModelBindings()) {
      if (binding.gateway_alias) models.add(binding.gateway_alias);
    }

    for (const model of this.getAllowedModelAliases()) {
      if (model) models.add(model);
    }

    for (const model of Object.keys(budgets)) {
      if (model) models.add(model);
    }

    if (models.size === 0) {
      for (const usage of this.usageByModel) {
        if (usage.model_alias) models.add(usage.model_alias);
      }
    }

    return Array.from(models).sort((a, b) => {
      if (configuredModel && a === configuredModel) return -1;
      if (configuredModel && b === configuredModel) return 1;

      const usageA = this.usageByModel.find((u) => u.model_alias === a);
      const usageB = this.usageByModel.find((u) => u.model_alias === b);
      const timeA = usageA?.last_request_at
        ? parseUTCDate(usageA.last_request_at).getTime()
        : 0;
      const timeB = usageB?.last_request_at
        ? parseUTCDate(usageB.last_request_at).getTime()
        : 0;
      return timeB - timeA;
    });
  }

  private getUsageForDisplayedModel(
    model: string
  ): ManagedAgentUsageByModel | null {
    const configuredBinding = this.getConfiguredModelBinding(model);
    const isConfiguredModel = !!configuredBinding;
    const configuredModelId =
      configuredBinding?.ai_model_id?.trim() ||
      (model === this.getPrimaryConfiguredModelAlias()
        ? this.agent?.configured_model_id?.trim()
        : null);
    if (isConfiguredModel && configuredModelId) {
      return (
        this.usageByModel.find(
          (usage) =>
            usage.model_alias === model &&
            usage.ai_model_id === configuredModelId
        ) || null
      );
    }
    return (
      this.usageByModel.find((usage) => usage.model_alias === model) || null
    );
  }

  private getDisplayedModelId(model: string): string | null {
    const configuredBinding = this.getConfiguredModelBinding(model);
    if (configuredBinding?.ai_model_id?.trim()) {
      return configuredBinding.ai_model_id.trim();
    }
    if (
      model === this.getPrimaryConfiguredModelAlias() &&
      this.agent?.configured_model_id?.trim()
    ) {
      return this.agent.configured_model_id.trim();
    }
    return this.getUsageForDisplayedModel(model)?.ai_model_id?.trim() || null;
  }

  private getLiveValidationLabel(): string {
    if (!this.agent?.live_validation_supported) return 'No live check';
    if (this.agent.live_validation_status === 'passed') return 'Live validated';
    if (this.agent.live_validation_status === 'failed')
      return 'Last check failed';
    // The upstream provider refused the probe (rate limit / billing): the
    // gateway plumbing is proven but model traffic is UNVERIFIED. Never
    // present this as a check that is still in flight.
    if (this.agent.live_validation_status === 'timeout')
      return 'Live check timed out, unverified';
    if (this.agent.live_validation_status === 'throttled')
      return 'Live check throttled, unverified';
    if (this.agent.live_validation_status === 'upstream_unavailable')
      return 'Upstream refused, unverified';
    // ``not_run`` means the CLI was never invoked with ``--live-validate`` —
    // it's an opt-in step, not a check that's currently in flight.
    if (this.agent.live_validation_status === 'not_run') return 'Not checked';
    return 'Not checked';
  }

  /** The label of the spend window currently selected ("30d"). */
  private spendRangeLabel(): string {
    return (
      SPEND_RANGE_OPTIONS.find(
        (option) => option.value === this.budgetTimeRange
      )?.label || '30d'
    );
  }

  /**
   * One hairline row of facts between the header and the tabs: what kind of
   * agent this is, the id it reports itself as, the config it was enrolled
   * from, its status and its tags, then the spend for the selected window.
   *
   * DESIGN "Strip, not cards": these are facts about a thing, so they take a
   * row, not a 190px box holding one number and 100px of empty space.
   */
  private renderSummaryStrip(
    aggregate: ManagedAgentUsageAggregate | null
  ): TemplateResult | typeof nothing {
    if (!this.agent) return nothing;
    // Lightweight identity omits lifetime usage even when a separate
    // window was measured. Only that window can supply this strip.
    const spend = this.hideCost
      ? agentSpend({ ...this.agent, cost_withheld: true })
      : spendFigure(aggregate?.estimated_cost, aggregate?.unpriced_requests);
    const requests = aggregate?.total_requests ?? 0;
    const reference = this.agent.session_reference;
    return html`
      <div class="summary-strip" role="region" aria-label="Agent summary">
        <div class="strip-facts">
          <span
            >${this.getSourceLabel(
              this.agent.agent_kind || this.agent.session_source_type
            )}</span
          >
          <details class="strip-technical">
            <summary>Identity</summary>
            ${this.renderStripId(this.agent.session_source_id, 'Copy source id')}
            ${
              reference
                ? html`<span class="strip-sep" aria-hidden="true">·</span>
                    ${this.renderStripId(reference, 'Copy session reference')}`
                : nothing
            }
            ${this.renderStripDevices()} ${this.renderStripOwner()}
          </details>
          <span class="badge-row">${this.renderHeaderChips()}</span>
        </div>
        <div
          class="strip-spend"
          aria-busy=${this.spendLoading ? 'true' : 'false'}
        >
          ${this.spendLoading ? html`<span role="status">${this.aggregate ? 'Updating spend…' : 'Loading spend…'}</span>` : nothing}
          ${this.spendError ? html`<span role="status">Spend unavailable</span>` : nothing}
          <span class="strip-label"
            >Estimated spend · ${this.spendRangeLabel()}</span
          >
          <!-- Volume before money: the tokens are what the spend is made of,
               split in and out with the cache share of the input. -->
          <span class="strip-tokens" data-testid="agent-token-figures">
            ${
              aggregate
                ? html`<token-figures
                    expanded
                    .usage=${aggregate.token_usage ?? null}
                  ></token-figures>`
                : '— tokens'
            }
          </span>
          <span class="strip-value">${renderSpend(spend)}</span>
          ${
            spend.complete && spend.amount !== null
              ? this.renderWithoutSubscriptions(
                  spend.amount,
                  aggregate?.subscription_usage
                )
              : nothing
          }
          <span
            class="strip-requests"
            title=${aggregate ? `${formatCountExact(requests)} request${requests === 1 ? '' : 's'}` : 'Usage unavailable'}
            >${aggregate ? formatCount(requests) : '—'}
            request${requests === 1 ? '' : 's'}</span
          >
          <time-range-select
            ariaLabel="Estimated spend range"
            .value=${this.budgetTimeRange}
            .options=${SPEND_RANGE_OPTIONS}
            @range-change=${(event: CustomEvent<{ value: string }>) => {
              this.budgetTimeRange = event.detail
                .value as typeof this.budgetTimeRange;
              this.refreshSpendRange();
            }}
          ></time-range-select>
        </div>
      </div>
    `;
  }

  /**
   * D-05: subscription requests are $0 spend, so the strip also says what the
   * spend would have been at pay-per-use prices, as an estimate with the
   * coverage the Cost page uses. Nothing for an agent with no subscription use.
   */
  private renderWithoutSubscriptions(
    amount: number,
    usage: ManagedAgentUsageAggregate['subscription_usage']
  ): TemplateResult | typeof nothing {
    if (!usage?.request_count) return nothing;
    const estimate = subscriptionEstimate(amount, usage);
    return html`<span
      class="strip-estimate"
      data-testid="agent-without-subscriptions"
      title=${estimate.title}
      >Without subscriptions: ${estimate.text} (estimate)</span
    >`;
  }

  /**
   * Who owns the agent, linked to their person page. An agent with no owner
   * says nothing here; the actions menu is where an owner is assigned.
   */
  private renderStripOwner(): TemplateResult | typeof nothing {
    const agent = this.agent;
    if (!agent?.owner_user_id) return nothing;
    const name = agent.owner_username || agent.owner_email || 'Unknown user';
    return html`<span class="strip-sep" aria-hidden="true">·</span>
      <span class="strip-devices" data-testid="agent-owner">
        <span class="strip-label">Owner</span>
        <a href=${userHref(agent.owner_user_id)}>${name}</a>${
          agent.owner_claimed ? html` ${claimedBadge()}` : nothing
        }
      </span>`;
  }

  /**
   * Where the agent runs, as one fact per machine: hostname linked to the
   * device page, the OS, and the runner's state. Several machines are listed
   * in turn; an agent with no reported machine shows nothing rather than a
   * guess.
   */
  private renderStripDevices(): TemplateResult | typeof nothing {
    if (!this.devices.length) return nothing;
    return html`<span class="strip-sep" aria-hidden="true">·</span>
      <span class="strip-devices" data-testid="agent-devices">
        <span class="strip-label"
          >${this.devices.length === 1 ? 'Device' : 'Devices'}</span
        >
        ${this.devices.map((device) => {
          const chip = runnerStateChip(device.runner_state);
          return html`<span class="strip-device">
            <a href=${fleetHref(device.device_key)}>${deviceLabel(device)}</a>
            <span class="meta">${osLabel(device.os)}</span>
            <sl-badge class="chip" variant=${chip.variant} pill
              >${chip.label}</sl-badge
            >
          </span>`;
        })}
      </span>`;
  }

  /**
   * An identifier on the strip, shortened. DESIGN "Strip, not cards": the
   * strip never wraps a UUID, so a uuid (bare or prefixed, "agent-<uuid>")
   * shows eight characters with the whole value in the title and a copy
   * button that puts the full id on the clipboard. A short handle
   * ("claude-code-agent-1") is left alone: truncating it would lose meaning.
   */
  private renderStripId(value: string, copyLabel: string): TemplateResult {
    const match = value.match(UUID_IN_IDENTIFIER);
    if (!match) {
      return html`<span class="strip-id" title=${value}>${value}</span>`;
    }
    const shortened = `${value.slice(0, match.index)}${match[0].slice(0, 8)}\u2026`;
    return html`
      <span class="strip-id" title=${value}>${shortened}</span>
      <sl-copy-button value=${value} copy-label=${copyLabel}></sl-copy-button>
    `;
  }

  /**
   * The chips under the agent name, in one deliberate order: what the agent is
   * doing right now, then anything that is switched off and costing you
   * governance, then the operator's own labels.
   *
   * Everything here used to be a chip of its own -- onboarding state,
   * lifecycle, live check, Agent Control, enrolment method -- which produced a
   * row of five or six badges in four colours where nothing stood out. The
   * status chip now carries lifecycle and onboarding (see getAgentStatusChip),
   * capability gaps are amber and only appear when there is a gap, and tags
   * are outlined neutral so they read as labels rather than as state.
   */
  private renderHeaderChips(): TemplateResult | typeof nothing {
    if (!this.agent) return nothing;

    const liveCount =
      this.liveActivity.modelCalls + this.liveActivity.toolCalls;
    const setup = this.setupSummary(this.agent);
    let status = getAgentStatusChip(setup);
    // Calls streaming in while the page is open are fresher than the turn
    // state the page loaded with: an "Idle" chip beside them contradicts
    // them. The same staleness rule as everywhere else decides "Working".
    if (status.label === 'Idle' && liveCount > 0) {
      const fresh = getAgentStatusChip({
        ...setup,
        turn_state: 'working',
        last_activity_at: this.liveActivity.lastActivityAt,
      });
      if (fresh.label === 'Working') status = fresh;
    }
    const control = getAgentControlState(this.agent);

    const controlOff = control.visible && !control.enabled;

    return html`
      <sl-tooltip
        content=${(() => {
          // Relative first, with the absolute time after it, since a
          // tooltip has no title of its own (U-02).
          const seenAt =
            this.liveActivity.lastActivityAt || this.agent.last_seen_at;
          const lastSeen = seenAt
            ? `Last seen ${formatRelativeTime(seenAt)} (${this.formatDateTime(seenAt)})`
            : 'Last seen: never';
          // A partial-onboarding chip explains itself first; the header
          // already carries one tooltip, so the two share it.
          return status.tooltip ? `${status.tooltip} · ${lastSeen}` : lastSeen;
        })()}
      >
        <sl-badge
          class="status-chip ${status.outline ? 'outline' : ''}"
          variant=${status.variant}
          pill
          >${status.label}</sl-badge
        >
      </sl-tooltip>
      ${
        (this.agent.onboarding_state === WAITING_FOR_LOCAL_CONFIG ||
          this.canManageAgents) &&
        canResumeSetup(setup)
          ? html`<a
              data-manual-setup-link
              href=${setupUrl(this.agent.id)}
              @click=${(event: MouseEvent) => {
                if (
                  event.button ||
                  event.metaKey ||
                  event.ctrlKey ||
                  event.shiftKey ||
                  event.altKey
                )
                  return;
                event.preventDefault();
                this.activeTab = 'credentials';
                this.rememberTab('credentials');
              }}
              >Resume setup</a
            >`
          : nothing
      }
      ${this.renderDesktopBadge()}
      ${
        liveCount > 0
          ? html`<sl-tooltip
              content="Model and tool calls seen since you opened this page"
            >
              <sl-badge class="live-chip outline" variant="success" pill
                >${liveCount} ${liveCount === 1 ? 'call' : 'calls'} since
                opened</sl-badge
              >
            </sl-tooltip>`
          : nothing
      }
      ${
        controlOff
          ? html`<sl-tooltip content=${control.detail}>
              <sl-badge class="capability-chip" variant="warning" pill
                >Agent Control: off</sl-badge
              >
            </sl-tooltip>`
          : nothing
      }
      ${getVisibleAgentTags(this.agent.tags).map(
        ([key, value]) => html`
          <sl-badge class="tag-chip" variant="neutral" pill>
            <sl-icon name="tag"></sl-icon>${key}${
              value && value !== 'true'
                ? html`<span class="tag-chip-value">=${value}</span>`
                : nothing
            }
          </sl-badge>
        `
      )}
    `;
  }

  private setupSummary(agent: ManagedAgentSummary): ManagedAgentSummary {
    // The lightweight header omits usage. Reuse the separately loaded
    // aggregate or a live call as evidence for SDK agents.
    return {
      ...agent,
      total_requests: Math.max(
        agent.total_requests || 0,
        this.aggregate?.total_requests ?? 0,
        this.liveActivity.modelCalls
      ),
    };
  }

  /**
   * The change a user applies by hand when the CLI cannot write the agent's
   * config. The Credentials tab shows the instructions open below its keys.
   */
  private renderManualSetup(): TemplateResult | typeof nothing {
    const agent = this.agent;
    if (!agent) return nothing;
    if (
      agent.enrolled_via === 'operator_registration' &&
      agent.onboarding_state === 'incomplete'
    ) {
      const setup = this.setupSummary(agent);
      if (setup.total_requests || setup.last_request_at) {
        return html`<p role="status">
          Gateway call seen.
          <a
            href=${'/console/agents/' + encodeURIComponent(agent.id) + '?tab=sessions'}
            >Inspect agent sessions</a
          >
        </p>`;
      }
      if (!this.canManageAgents || !canResumeSetup(setup)) return nothing;
      const example = gatewayExample(
        `${window.location.origin}/openai/v1`,
        agent.configured_model_alias
      );
      return html`<section class="manual-setup" data-sdk-setup>
        <h3>Verify your application</h3>
        <p>
          Set PRELOOP_GATEWAY_KEY in your server environment. If you lost the
          original key, create a replacement above and revoke the old key.
        </p>
        <p>
          ${agent.configured_model_alias ? nothing : 'Replace your-model-alias with an allowed model. '}Run
          this Python example with the OpenAI SDK. One model call may incur
          charges.
        </p>
        <sl-copy-button
          .value=${example}
          copy-label="Copy test request"
        ></sl-copy-button>
        <pre>${example}</pre>
        <sl-button @click=${() => this.loadData(true)}>Check again</sl-button>
      </section>`;
    }
    const readOnly = !!(agent.read_only || agent.is_shared);
    const panel = html`<agent-manual-setup
      .agentId=${agent.id}
      .displayName=${agent.display_name}
      ?read-only=${readOnly}
      @manual-setup-cancelled=${this.handleManualSetupCancelled}
      @manual-setup-changed=${this.handleManualSetupChanged}
    ></agent-manual-setup>`;
    const pinned =
      agent.onboarding_state === WAITING_FOR_LOCAL_CONFIG ||
      this.manualSetupPinnedFor === agent.id;
    if (!pinned && agent.lifecycle_state === 'decommissioned') return nothing;
    return html`<section class="manual-setup" data-manual-setup-entry>
      <h3>Set up manually</h3>
      <p>
        For an agent whose config file is read-only or managed for you, for
        example in a container: the change to apply by hand.
      </p>
      ${panel}
    </section>`;
  }

  private handleManualSetupCancelled = (
    event: CustomEvent<ManualSetupCancelledDetail>
  ): void => {
    if (event.detail?.agentId !== this.agentId) return;
    if (event.detail.removed?.agent === 'deleted') {
      // The agent is gone: there is no page left to show.
      window.location.href = '/console/agents';
      return;
    }
    this.manualSetupPinnedFor = this.agentId;
    void this.loadData(true);
  };

  private handleManualSetupChanged = (
    event: CustomEvent<{ agentId: string }>
  ): void => {
    if (event.detail?.agentId !== this.agentId) return;
    this.manualSetupPinnedFor = this.agentId;
    void this.loadData(true);
  };

  /**
   * Loopback desktop the runtime advertised. Hidden when the agent has none.
   * With an online desktop endpoint (#870) the Desktop tab views it live.
   */
  private renderDesktopBadge(): TemplateResult | typeof nothing {
    const desktop = this.agent?.desktop;
    if (desktop !== 'vnc' && desktop !== 'rdp') return nothing;
    const kind = desktop === 'rdp' ? 'RDP' : 'VNC';
    const access =
      this.desktopEndpoints.length > 0 ? 'live view available' : 'loopback';
    return html`<sl-badge class="desktop-badge" variant="primary" pill
      >Desktop: ${kind} (${access})</sl-badge
    >`;
  }

  /**
   * Looks up online desktop endpoints for the agent. Inert by design: any
   * failure, a 404 from a server without desktop views, or none online all
   * leave the list empty and the Desktop tab hidden.
   */
  private async loadDesktopEndpoints(generation: number): Promise<void> {
    const agentId = this.agentId;
    if (!agentId) return;
    const [endpoints, profile] = await Promise.all([
      listOnlineDesktopEndpoints({ managedAgentId: agentId }),
      getUserProfile().catch(() => null),
    ]);
    if (generation !== this.detailLoadGeneration) return;
    this.desktopEndpoints = endpoints;
    this.canControlDesktop = canTakeDesktopControl(profile);
    this.canManageAgents =
      !!profile && hasPermission(profile.permissions, 'manage_agents');
    this.canViewApprovalReadiness =
      !!profile && hasPermission(profile.permissions, 'view_policies');
    this.currentUserId = profile?.id ?? null;
    if (this.activeTab === 'desktop' && endpoints.length === 0) {
      this.activeTab = 'sessions';
    }
  }

  /**
   * "Enable desktop" (#1566) for an active agent with no online desktop,
   * when the server has desktop views on and the caller may manage agents.
   * Once the endpoint registers the Desktop tab replaces it.
   */
  private renderDesktopEnable(): TemplateResult | typeof nothing {
    if (
      !this.agent ||
      this.agent.is_shared ||
      this.agent.lifecycle_state !== 'active' ||
      this.featureFlags?.desktop_views !== true ||
      !this.canManageAgents ||
      this.desktopEndpoints.length > 0
    ) {
      return nothing;
    }
    return html`<details class="agent-settings" data-testid="desktop-enable">
      <summary>Live desktop: none</summary>
      <desktop-enable
        .agentId=${this.agent.id}
        ?controlOnline=${this.agent.control_online === true}
        @desktop-installed=${() => this.followDesktopRegistration()}
      ></desktop-enable>
    </details>`;
  }

  /** The tunnel registers a few seconds after the install; look a few times. */
  private followDesktopRegistration(attempt = 0): void {
    const generation = this.detailLoadGeneration;
    void this.loadDesktopEndpoints(generation).then(() => {
      if (
        generation === this.detailLoadGeneration &&
        this.desktopEndpoints.length === 0 &&
        attempt < 10
      ) {
        window.setTimeout(
          () => this.followDesktopRegistration(attempt + 1),
          3000
        );
      }
    });
  }

  private renderDesktopTab(): TemplateResult {
    const endpoint = this.desktopEndpoints[0];
    return html`
      <sl-card class="desktop-tab" style="width: 100%;">
        <div slot="header">
          Live desktop
          <span style="color: var(--sl-color-neutral-600); font-weight: normal;"
            >${endpoint.hostname} ${endpoint.display}</span
          >
        </div>
        <desktop-view
          .endpointId=${endpoint.id}
          ?canControl=${this.canControlDesktop}
        ></desktop-view>
      </sl-card>
    `;
  }

  private handleGatewayActivity(message: any): void {
    const payload = message?.payload ?? {};
    if (!this.agent || payload.managed_agent_id !== this.agent.id) {
      return;
    }
    const type = message?.type;
    const nextActivityAt =
      payload.timestamp ??
      payload.last_activity_at ??
      this.liveActivity.lastActivityAt ??
      new Date().toISOString();
    this.liveActivity = {
      modelCalls:
        this.liveActivity.modelCalls + (type === 'model_gateway_call' ? 1 : 0),
      toolCalls: this.liveActivity.toolCalls + (type === 'mcp_call' ? 1 : 0),
      lastActivityAt: nextActivityAt,
    };
    this.agent = {
      ...this.agent,
      activity_status: 'active_now',
      last_seen_at: nextActivityAt ?? this.agent.last_seen_at,
      last_activity_at: nextActivityAt ?? this.agent.last_activity_at,
      last_request_at:
        type === 'model_gateway_call'
          ? (nextActivityAt ?? this.agent.last_request_at)
          : this.agent.last_request_at,
    };
    if (payload.cost_withheld === true) {
      forgetAgentSnapshots(this.access?.scope ?? null);
      this.clearSpend();
    }
    if (type === 'model_gateway_call' && this.aggregate && !this.hideCost) {
      // Only a refreshed aggregate can establish a missing historical subtotal.
      const subtotal = this.aggregate.estimated_cost;
      const price: unknown = payload.estimated_cost;
      const priced = typeof price === 'number' && Number.isFinite(price);
      this.aggregate = {
        ...this.aggregate,
        total_requests: this.aggregate.total_requests + 1,
        successful_requests:
          this.aggregate.successful_requests +
          ((payload.status_code ?? 200) < 400 ? 1 : 0),
        failed_requests:
          this.aggregate.failed_requests +
          ((payload.status_code ?? 200) >= 400 ? 1 : 0),
        estimated_cost:
          priced && typeof subtotal === 'number' && Number.isFinite(subtotal)
            ? subtotal + price
            : subtotal,
        unpriced_requests: priced ? this.aggregate.unpriced_requests : null,
        last_request_at: nextActivityAt ?? this.aggregate.last_request_at,
        latest_model_alias:
          (payload.model_alias as string | null) ??
          this.aggregate.latest_model_alias,
        latest_provider_name:
          (payload.provider_name as string | null) ??
          this.aggregate.latest_provider_name,
        token_usage: {
          ...(this.aggregate.token_usage || {}),
          total_tokens:
            (this.aggregate.token_usage?.total_tokens ?? 0) +
            (payload.total_tokens ?? 0),
        },
      };
    }

    this.scheduleRefresh(['sessions', 'spend']);
  }

  private handleAgentControlEvent(message: any): void {
    const payload = message?.payload ?? message;
    const agentId = payload?.managed_agent_id ?? payload?.agent_id;
    if (!this.agent || agentId !== this.agent.id) {
      return;
    }

    this.scheduleRefresh();
  }

  /** Signed-in user, so the owner alone gets the session consent select. */
  @state() private currentUserId: string | null = null;
  @state() private savingSessionConsent = false;
  @state() private sessionConsentError = '';

  private async updateAgent(
    changes: Parameters<typeof updateAccountAgent>[1]
  ): Promise<void> {
    const scope = this.access?.scope ?? null;
    await updateAccountAgent(this.agentId, changes);
    forgetAgentSnapshots(scope);
  }

  private async saveSessionConsent(value: SessionStartConsent): Promise<void> {
    if (!this.agentId) return;
    this.savingSessionConsent = true;
    this.sessionConsentError = '';
    try {
      await this.updateAgent({
        others_may_start_sessions: value,
      });
      await this.loadData();
    } catch (error) {
      this.sessionConsentError =
        error instanceof Error
          ? error.message
          : 'Could not change who may start sessions';
    } finally {
      this.savingSessionConsent = false;
    }
  }

  private renderSessionConsent(): TemplateResult | typeof nothing {
    const agent = this.agent;
    if (!agent || agent.is_shared) return nothing;
    const owner =
      this.currentUserId != null && agent.owner_user_id === this.currentUserId;
    return html`<div class="consent-row" data-testid="session-consent">
      <span class="consent-label">${SESSION_CONSENT_LABEL}</span>
      <owner-consent-control
        label=${SESSION_CONSENT_LABEL}
        value=${agent.others_may_start_sessions ?? 'ask_me'}
        .options=${SESSION_CONSENT_OPTIONS}
        ?editable=${owner && !agent.read_only}
        ?saving=${this.savingSessionConsent}
        ownerOnly=${owner ? '' : SESSION_CONSENT_OWNER_ONLY}
        error=${this.sessionConsentError}
        @consent-change=${(
          event: CustomEvent<{ value: SessionStartConsent }>
        ) => void this.saveSessionConsent(event.detail.value)}
      ></owner-consent-control>
    </div>`;
  }

  private async saveOwnerAssignment(): Promise<void> {
    if (!this.agentId) return;
    this.actionLoading = true;
    try {
      await this.updateAgent({
        owner_user_id: this.selectedOwnerUserId || null,
      });
      await this.loadData();
    } catch (error) {
      console.error('Failed to update owner:', error);
      this.error =
        error instanceof Error ? error.message : 'Failed to update owner';
    } finally {
      this.actionLoading = false;
    }
  }

  private promptChangeOwner(): void {
    const defaultVal =
      this.agent?.owner_username || this.agent?.owner_email || '';
    const user = this.availableUsers.find(
      (u) => u.username === defaultVal.trim() || u.email === defaultVal.trim()
    );
    this.selectedOwnerUserId = user
      ? user.id
      : this.availableUsers.length > 0
        ? this.availableUsers[0].id
        : '';
    this.changeOwnerDialogOpen = true;
  }

  private async saveDisplayName(): Promise<void> {
    if (!this.agentId || !this.editableDisplayName.trim()) return;
    this.actionLoading = true;
    try {
      await this.updateAgent({
        display_name: this.editableDisplayName.trim(),
      });
      await this.loadData();
    } catch (error) {
      console.error('Failed to update agent name:', error);
      this.error =
        error instanceof Error ? error.message : 'Failed to update agent name';
    } finally {
      this.actionLoading = false;
    }
  }

  private promptRename(): void {
    const newName = window.prompt(
      'Enter the new name for this agent:',
      this.editableDisplayName
    );
    if (newName !== null && newName.trim() !== '') {
      this.editableDisplayName = newName.trim();
      this.saveDisplayName();
    }
  }

  private promptEditTags(): void {
    if (!this.agent) return;
    const currentTags = getVisibleAgentTags(this.agent.tags)
      .map(([k, v]) => (v && v !== 'true' ? `${k}=${v}` : k))
      .join(' ');

    this.tagsDialogInput = currentTags;
    this.showTagsDialog = true;
  }

  private submitTagsDialog(): void {
    if (this.tagsDialogInput !== null) {
      // Server-owned identity.* tags are hidden from the editor, so carry
      // them over explicitly; the PATCH replaces the whole tag map.
      const tags: Record<string, string> = getSystemAgentTags(this.agent?.tags);
      this.tagsDialogInput.split(/\s+/).forEach((t: string) => {
        if (!t) return;
        const [k, ...vParts] = t.split('=');
        tags[k] = vParts.length > 0 ? vParts.join('=') : 'true';
      });
      void this.saveTags(tags);
    }
    this.showTagsDialog = false;
  }

  /**
   * Render re-keying history behind a collapsed disclosure.
   *
   * Re-keying records the agent's superseded principal ids as an
   * `identity.previous_ids` tag. It is useful for support, but rendering it
   * as a normal tag chip put a long comma-separated id string in the header.
   */
  private renderIdentityHistory() {
    const previousIds = (this.agent?.tags || {})['identity.previous_ids'];
    if (!previousIds) return nothing;
    const ids = previousIds
      .split(',')
      .map((id) => id.trim())
      .filter(Boolean);
    if (ids.length === 0) return nothing;
    return html`
      <details
        class="strip-identity"
        style="font-size: var(--sl-font-size-small); color: var(--sl-color-neutral-600);"
      >
        <summary style="cursor: pointer;">
          Identity history (${ids.length})
        </summary>
        <div style="display: flex; flex-wrap: wrap; gap: 4px; margin-top: 4px;">
          ${ids.map(
            (id) =>
              html`<code style="font-size: var(--sl-font-size-x-small);"
                >${id}</code
              >`
          )}
        </div>
      </details>
    `;
  }

  /**
   * Session history: a window-high master/detail panel (the list and the
   * open session scroll inside it), 20 light rows a page. Rows show as
   * skeletons until the first page arrives, so the header and the tabs never
   * wait for the list.
   */
  private renderSessionsTab(): TemplateResult {
    const total = this.sessionTotal;
    const firstLoad = this.sessionsLoading && this.sessions.length === 0;
    return html`
      <sl-card class="sessions-card flat" style="width: 100%; --padding: 0;">
        <div class="stack" style="padding: 0;">
          <div
            class="hero"
            style="margin-bottom: var(--sl-spacing-medium); display: flex; align-items: baseline; justify-content: flex-start; gap: var(--sl-spacing-small);"
          >
            <span class="meta-line" data-testid="session-count"
              >${
                total !== null
                  ? `${total} session${total === 1 ? '' : 's'}`
                  : nothing
              }</span
            >
            <sl-icon-button
              name="arrow-clockwise"
              label="Refresh sessions"
              style="font-size: 1.1rem; color: var(--console-meta-color);"
              @click=${() => void this.loadSessions({ refresh: true })}
            ></sl-icon-button>
          </div>
          ${
            this.sessionsError
              ? html`<p class="meta-line" role="alert">
                  ${this.sessionsError}
                </p>`
              : nothing
          }
          ${
            firstLoad
              ? html`<div
                  class="session-skeleton"
                  data-testid="sessions-skeleton"
                  aria-busy="true"
                  aria-label="Loading sessions"
                >
                  ${[0, 1, 2, 3, 4].map(
                    () =>
                      html`<sl-skeleton effect="pulse"></sl-skeleton
                        ><sl-skeleton
                          effect="pulse"
                          style="width: 60%;"
                        ></sl-skeleton>`
                  )}
                </div>`
              : this.sessionsWithheld
                ? nothing
                : html`<preloop-session-observer
                    scope="managed_agent"
                    .scopeId=${this.agentId}
                    .hideCost=${this.hideCost}
                    .sessions=${this.sessions}
                    .selectedSessionId=${this.selectedSessionId}
                    @session-selected=${(
                      event: CustomEvent<{ sessionId: string }>
                    ) => {
                      if (this.sessionsWithheld) return;
                      this.selectedSessionId = event.detail.sessionId;
                      const url = new URL(window.location.href);
                      url.searchParams.set('session', event.detail.sessionId);
                      window.history.replaceState(
                        window.history.state,
                        '',
                        url
                      );
                    }}
                    .talkAgent=${this.agent}
                    layout="full"
                    defaultReplayMode="timeline"
                    .features=${{
                      summaries: true,
                      optimization:
                        this.featureFlags.session_optimization === true,
                      auditLinks: true,
                      liveFollow: true,
                    }}
                  ></preloop-session-observer>`
          }
          ${
            total !== null && this.sessions.length < total
              ? html`<div style="margin-top: var(--sl-spacing-small);">
                  <sl-button
                    size="small"
                    data-testid="load-more-sessions"
                    ?loading=${this.sessionsLoadingMore}
                    @click=${() => void this.loadSessions({ more: true })}
                    >Load more sessions (${this.sessions.length} of
                    ${total})</sl-button
                  >
                </div>`
              : nothing
          }
        </div>
      </sl-card>
    `;
  }

  /** Whether a note can reach this agent (gateway or a harness hook). */
  private get canSendNotes(): boolean {
    return this.agent?.supports_operator_notes !== false;
  }

  /** Read the first notes page for the tab count; never blocks the page. */
  private async loadNotesPage(): Promise<void> {
    const agentId = this.agentId;
    if (!agentId) return;
    if (this.notesPageAgentId !== agentId) {
      this.notesPage = null;
      this.notesTotal = null;
    }
    const epoch = this.notesSendEpoch;
    try {
      const page = await listOperatorNotesPage({
        agentId,
        limit: NOTES_FIRST_PAGE,
      });
      if (epoch !== this.notesSendEpoch || agentId !== this.agentId) return;
      this.notesPageAgentId = agentId;
      this.notesPage = page;
      this.notesTotal = page.total;
    } catch {
      // No count is fine: the tab still opens and reads its own page.
      if (epoch !== this.notesSendEpoch || agentId !== this.agentId) return;
      this.notesPage = null;
      this.notesTotal = null;
    }
  }

  /** The header's "Note" action: open the Notes tab with the box focused. */
  private async openNoteComposer(): Promise<void> {
    this.activeTab = 'notes';
    this.rememberTab('notes');
    await this.updateComplete;
    const tab = this.renderRoot.querySelector<AgentNotesTab>('agent-notes-tab');
    await tab?.updateComplete;
    tab?.focusComposer();
  }

  private renderNotesTab() {
    return html`
      <sl-card class="sessions-card" style="width: 100%; --padding: 0;">
        <div style="padding: var(--sl-spacing-large);">
          <agent-notes-tab
            agent-id=${this.agentId}
            ?can-send=${this.canSendNotes}
            .initial=${
              this.notesPageAgentId === this.agentId ? this.notesPage : null
            }
            @notes-count-changed=${(event: CustomEvent<{ total: number }>) => {
              this.notesTotal = event.detail.total;
              // The page read at load is now stale: a tab mounted later
              // (after switching tabs) reads its own instead of seeding it.
              this.notesPage = null;
              this.notesSendEpoch += 1;
            }}
          ></agent-notes-tab>
        </div>
      </sl-card>
    `;
  }

  private async saveTags(tags: Record<string, string>): Promise<void> {
    if (!this.agentId) return;
    this.actionLoading = true;
    try {
      await this.updateAgent({ tags });
      await this.loadData();
    } catch (error) {
      console.error('Failed to update tags:', error);
      this.error =
        error instanceof Error ? error.message : 'Failed to update tags';
    } finally {
      this.actionLoading = false;
    }
  }

  private canSaveEditorContext(): boolean {
    return (
      this.isConnected &&
      this.editorContextReady &&
      this.editorContextAgentId === this.agentId &&
      this.editorContextReadyGeneration === this.editorContextGeneration
    );
  }

  private async saveGovernance(propagateError = false): Promise<void> {
    if (!this.canSaveEditorContext()) {
      if (propagateError)
        throw new Error('Governance is not ready. Please try again.');
      return;
    }
    this.actionLoading = true;
    const generation = this.editorContextGeneration;
    try {
      const parsedBudgets = JSON.parse(this.modelBudgetsText || '{}');
      const config: SubjectGovernanceConfig = {
        // The available-model list is managed explicitly from the Models &
        // Spend tab; budget edits must not silently rewrite it.
        allowed_models: this.governance.allowed_models || [],
        model_budgets: parsedBudgets,
        tool_rules: serializeScopedToolRules(this.scopedToolRules),
        tool_enabled_overrides: this.toolEnabledOverrides,
        approval_workflow_id: this.governance.approval_workflow_id ?? null,
        native_tool_approvals: this.governance.native_tool_approvals ?? null,
      };
      const response = await updateAgentGovernance(this.agentId, config);
      if (generation !== this.editorContextGeneration) return;
      this.governance = response.config;
      this.confirmedGovernance = response.config;
      this.scopedToolRules = normalizeScopedToolRules(
        response.config.tool_rules
      );
      this.toolEnabledOverrides = response.config.tool_enabled_overrides || {};
      this.allowedModelsText = this.formatAllowedModelsText(
        response.config.allowed_models
      );
      this.modelBudgetsText = JSON.stringify(
        response.config.model_budgets || {},
        null,
        2
      );
    } catch (error) {
      console.error('Failed to update agent governance:', error);
      this.error =
        error instanceof Error ? error.message : 'Failed to update governance';
      if (propagateError) throw error;
    } finally {
      this.actionLoading = false;
    }
  }

  /**
   * Persist an explicit available-model list for this agent through the
   * governance endpoint, preserving every other governance field.
   *
   * Updates are applied optimistically for immediate checkbox feedback, then
   * serialized through a promise chain so rapid toggles cannot resolve out of
   * order; a failed PUT rolls the editor back to the last server-confirmed
   * state instead of leaving unpersisted selections on screen.
   */
  private async saveAllowedModels(models: string[]): Promise<void> {
    if (!this.canSaveEditorContext()) {
      return;
    }
    this.governance = { ...this.governance, allowed_models: [...models] };
    this.allowedModelsText = this.formatAllowedModelsText(models);
    this.actionLoading = true;
    const generation = this.editorContextGeneration;
    const agentId = this.agentId;
    const task = this.modelSaveChain.then(() => {
      if (
        generation === this.editorContextGeneration &&
        agentId === this.agentId
      )
        return this.persistAllowedModels();
    });
    this.modelSaveChain = task.then(
      () => undefined,
      () => undefined
    );
    try {
      await task;
    } finally {
      this.actionLoading = false;
    }
  }

  private async persistAllowedModels(): Promise<void> {
    if (!this.canSaveEditorContext()) {
      return;
    }
    const generation = this.editorContextGeneration;
    try {
      const response = await updateAgentGovernance(this.agentId, {
        ...this.governance,
      });
      if (generation !== this.editorContextGeneration) return;
      this.confirmedGovernance = response.config;
      this.governance = response.config;
      this.scopedToolRules = normalizeScopedToolRules(
        response.config.tool_rules
      );
      this.toolEnabledOverrides = response.config.tool_enabled_overrides || {};
      this.allowedModelsText = this.formatAllowedModelsText(
        response.config.allowed_models
      );
      this.error = null;
    } catch (error) {
      console.error('Failed to update agent models:', error);
      this.error =
        error instanceof Error ? error.message : 'Failed to update models';
      // Roll back to the last state the server confirmed so the toggles do
      // not keep showing a selection that was never persisted.
      if (this.confirmedGovernance) {
        this.governance = { ...this.confirmedGovernance };
        this.allowedModelsText = this.formatAllowedModelsText(
          this.confirmedGovernance.allowed_models
        );
      }
    }
  }

  private handleAllowedModelToggle(modelAlias: string, checked: boolean): void {
    // While unrestricted (empty allowlist) every checkbox renders unchecked,
    // so checking a model switches the agent into restricted mode with just
    // that model. Unchecking simply removes it from the restriction. The
    // list is normalised to gateway aliases on the way out, so a legacy
    // allowlist of display names or ids is rewritten to aliases the first
    // time it is edited.
    const current = this.getAllowedModelAliases();
    let next: string[];
    if (checked) {
      if (current.includes(modelAlias)) {
        return;
      }
      next = [...current, modelAlias].sort();
    } else {
      if (!current.includes(modelAlias)) {
        return;
      }
      next = current.filter((m) => m !== modelAlias);
    }
    void this.saveAllowedModels(next);
  }

  private handleAllowedModelsTextChange(value: string): void {
    const models = Array.from(
      new Set(
        value
          .split(',')
          .map((s) => s.trim())
          .filter(Boolean)
          .map((entry) => this.resolveAllowedModelEntry(entry))
      )
    );
    void this.saveAllowedModels(models);
  }

  /**
   * The gateway alias an account model answers to: the explicit
   * ``meta_data.gateway.model_alias`` when set, else ``provider/identifier``.
   * This is the key the governance allowlist is written with, because the
   * gateway preflight keys on it and it reads as a policy.
   */
  private gatewayAliasForModel(model: AllowedModelCandidate): string {
    return gatewayAliasForModel(model);
  }

  /**
   * Find the account model one stored allowlist entry refers to.
   * Matching contract: utils/model-allowlist.ts, which mirrors
   * backend/preloop/services/model_allowlist.py. A spelling two models
   * answer to (a shared bare identifier) resolves to neither, so it is kept
   * as typed rather than narrowed to one alias.
   */
  private findModelForAllowedEntry(
    entry: string
  ): AllowedModelCandidate | null {
    return findModelForAllowedEntry(
      entry,
      this.availableModels as AllowedModelCandidate[]
    );
  }

  /** Persisted key for an allowlist entry: its model's alias, else as typed. */
  private resolveAllowedModelEntry(entry: string): string {
    const model = this.findModelForAllowedEntry(entry);
    return model ? this.gatewayAliasForModel(model) : entry.trim();
  }

  /**
   * Collect stored allowlist entries as gateway aliases, order preserved.
   * Matching contract: backend/preloop/services/model_allowlist.py
   * Non-string values are dropped, not stringified.
   */
  private collectAllowedModelAliases(entries: unknown[] | undefined): string[] {
    const aliases: string[] = [];
    for (const entry of entries || []) {
      if (typeof entry !== 'string') continue;
      const alias = this.resolveAllowedModelEntry(entry);
      if (alias && !aliases.includes(alias)) aliases.push(alias);
    }
    return aliases;
  }

  /** The current allowlist expressed as gateway aliases, order preserved. */
  private getAllowedModelAliases(): string[] {
    return this.collectAllowedModelAliases(this.governance?.allowed_models);
  }

  /** Comma-separated alias list shown in the manual override input. */
  private formatAllowedModelsText(entries: unknown[] | undefined): string {
    return this.collectAllowedModelAliases(entries).join(', ');
  }

  private saveApprovalWorkflowSelection(workflowId: string | null): void {
    if ((this.governance.approval_workflow_id ?? null) === workflowId) {
      return;
    }
    this.governance = {
      ...this.governance,
      approval_workflow_id: workflowId,
    };
    void this.saveGovernance();
  }

  private saveNativeToolApprovalsMode(mode: string): void {
    // Tri-state: '' = inherit account default, 'enforce' and 'off' are
    // explicit per-agent overrides in either direction. An explicit
    // 'enforce' shields this agent from an account default of 'off'.
    const next: 'enforce' | 'off' | null =
      mode === 'enforce' || mode === 'off' ? mode : null;
    if ((this.governance.native_tool_approvals ?? null) === next) {
      return;
    }
    this.governance = {
      ...this.governance,
      native_tool_approvals: next,
    };
    void this.saveGovernance();
  }

  /** The approvals mode in effect after inheritance resolution. */
  private effectiveNativeToolApprovals(): 'enforce' | 'off' {
    const own = this.governance.native_tool_approvals ?? null;
    if (own === 'enforce' || own === 'off') {
      return own;
    }
    return this.accountNativeApprovalDefault === 'off' ? 'off' : 'enforce';
  }

  private getGovernanceTool(toolName: string): GovernanceToolDefinition | null {
    return (
      this.toolCatalog.find((tool) => tool.name === toolName.trim()) ?? null
    );
  }

  private getAvailableGovernanceTools(): GovernanceToolDefinition[] {
    const configured = new Set(Object.keys(this.scopedToolRules));
    return this.toolCatalog.filter((tool) => !configured.has(tool.name));
  }

  private addGovernanceToolScope(): void {
    const toolName = (
      this.governanceCustomToolName.trim() || this.governanceToolToAdd.trim()
    ).trim();
    if (!toolName || this.scopedToolRules[toolName]) {
      return;
    }
    this.scopedToolRules = {
      ...this.scopedToolRules,
      [toolName]: [],
    };
    this.governanceToolToAdd = '';
    this.governanceCustomToolName = '';
  }

  private toggleToolEnabledOverride(e: CustomEvent): void {
    const { tool, isEnabled } = e.detail;
    this.toolEnabledOverrides = {
      ...this.toolEnabledOverrides,
      [tool.name]: isEnabled,
    };
    void this.saveGovernance();
  }

  private revertScopedTool(e: CustomEvent): void {
    const { tool } = e.detail;
    if (this.scopedToolRules[tool.name]) {
      delete this.scopedToolRules[tool.name];
    }
    if (tool.name in this.toolEnabledOverrides) {
      delete this.toolEnabledOverrides[tool.name];
    }
    this.scopedToolRules = { ...this.scopedToolRules };
    this.toolEnabledOverrides = { ...this.toolEnabledOverrides };
    this.saveGovernance();
  }

  private removeGovernanceToolScope(toolName: string): void {
    const nextRules = { ...this.scopedToolRules };
    delete nextRules[toolName];
    this.scopedToolRules = nextRules;
  }

  private async saveScopedToolRule(
    toolName: string,
    existingRule: AccessRuleSummary | null,
    formData: {
      action: 'allow' | 'deny' | 'require_approval';
      condition_expression: string | null;
      condition_type: 'simple' | 'cel';
      description: string | null;
      is_enabled: boolean;
      approval_workflow_id: string | null;
    },
    settlement?: { resolve?: () => void; reject?: (message: string) => void }
  ): Promise<void> {
    const previous = this.scopedToolRules;
    const currentRules = [...(this.scopedToolRules[toolName] || [])].sort(
      (left, right) => left.priority - right.priority
    );
    const nextRules = existingRule
      ? currentRules.map((rule) =>
          rule.id === existingRule.id ? { ...rule, ...formData } : rule
        )
      : [
          ...currentRules,
          {
            id: `scoped:${toolName}:${Date.now()}:${currentRules.length}`,
            priority: currentRules.length,
            ...formData,
          },
        ];
    this.scopedToolRules = {
      ...this.scopedToolRules,
      [toolName]: nextRules.map((rule, index) => ({
        ...rule,
        priority: index,
      })),
    };
    try {
      await this.saveGovernance(true);
      settlement?.resolve?.();
      this.dispatchEvent(
        new CustomEvent('show-toast', {
          detail: { message: 'Rule saved.' },
          bubbles: true,
          composed: true,
        })
      );
    } catch (err) {
      this.scopedToolRules = previous;
      settlement?.reject?.(
        err instanceof Error ? err.message : 'Failed to save rule'
      );
    }
  }

  private deleteScopedToolRule(toolName: string, ruleId: string): void {
    const nextRules = (this.scopedToolRules[toolName] || [])
      .filter((rule) => rule.id !== ruleId)
      .map((rule, index) => ({
        ...rule,
        priority: index,
      }));
    this.scopedToolRules = {
      ...this.scopedToolRules,
      [toolName]: nextRules,
    };
    void this.saveGovernance();
  }

  private reorderScopedToolRules(
    toolName: string,
    reorderedRules: { id: string; priority: number }[]
  ): void {
    const priorities = new Map(
      reorderedRules.map((rule) => [rule.id, rule.priority] as const)
    );
    const nextRules = [...(this.scopedToolRules[toolName] || [])]
      .map((rule) => ({
        ...rule,
        priority: priorities.get(rule.id) ?? rule.priority,
      }))
      .sort((left, right) => left.priority - right.priority)
      .map((rule, index) => ({
        ...rule,
        priority: index,
      }));
    this.scopedToolRules = {
      ...this.scopedToolRules,
      [toolName]: nextRules,
    };
    void this.saveGovernance();
  }

  private async refreshGovernanceWorkflows(): Promise<void> {
    try {
      this.approvalWorkflows = await getApprovalWorkflows();
    } catch (error) {
      console.error('Failed to refresh approval workflows:', error);
      this.error =
        error instanceof Error
          ? error.message
          : 'Failed to refresh approval workflows';
    }
  }

  private async removeAgent(): Promise<void> {
    if (!this.agentId || !this.agent) {
      return;
    }
    const confirmed = await confirmDialog({
      title: 'Remove agent',
      message: `Remove ${this.agent.display_name} from the managed agents list?`,
      detail: REMOVE_AGENT_CONSEQUENCE,
      confirmLabel: 'Remove agent',
      variant: 'danger',
    });
    if (!confirmed) {
      return;
    }
    this.actionLoading = true;
    try {
      const scope = this.access?.scope ?? null;
      await removeAccountAgent(this.agentId, { detachSubscriptions: true });
      forgetAgentSnapshots(scope);
      window.location.href = '/console/agents';
    } catch (error) {
      console.error('Failed to remove managed agent:', error);
      this.error =
        error instanceof Error
          ? error.message
          : 'Failed to remove managed agent';
    } finally {
      this.actionLoading = false;
    }
  }

  /**
   * Pause, resume or decommission, with the same wording the list uses so the
   * dialog does not change with the page it was opened from.
   */
  private async updateAgentLifecycle(
    lifecycleAction: AgentLifecycleMove
  ): Promise<void> {
    if (!this.agentId || !this.agent) {
      return;
    }
    const wording = AGENT_LIFECYCLE_WORDING[lifecycleAction];
    const decision =
      lifecycleAction === 'decommission'
        ? await confirmAgentOffboard(this.agentId, this.agent.display_name)
        : (await confirmDialog({
              title: `${wording.title} agent`,
              message: `${wording.title} ${this.agent.display_name}?`,
              detail: wording.detail,
              confirmLabel: wording.title,
              variant: 'primary',
            }))
          ? {}
          : null;
    if (!decision) {
      return;
    }
    this.actionLoading = true;
    try {
      await this.updateAgent({
        ...decision,
        lifecycle_action: lifecycleAction,
        reason: agentLifecycleReason(lifecycleAction, 'agent page'),
      });
      await this.loadData();
    } catch (error) {
      console.error('Failed to update managed agent lifecycle:', error);
      this.error =
        error instanceof Error
          ? error.message
          : 'Failed to update managed agent lifecycle';
    } finally {
      this.actionLoading = false;
    }
  }

  private formatDateTime(value: string | null | undefined): string {
    if (!value) {
      return 'None';
    }
    const parsed = parseUTCDate(value);
    if (Number.isNaN(parsed.getTime())) {
      return value;
    }
    return parsed.toLocaleString();
  }

  private renderTimelineItem(item: RuntimeSessionActivityItem) {
    return html`
      <div class="timeline-item">
        <div class="timeline-title">${item.title}</div>
        <div class="timeline-meta">
          ${this.formatDateTime(item.timestamp)}${
            item.status ? html` · ${item.status}` : null
          }${
            item.is_retry || (item.gateway_attempt || 1) > 1
              ? html` · retry #${item.gateway_attempt || 2}`
              : null
          }${item.summary ? html` · ${item.summary}` : null}
        </div>
      </div>
    `;
  }

  /**
   * What this agent offers, from the one registry the agents list reads
   * (`src/actions/agent-actions.ts`). The page used to keep its own array,
   * which is how it ended up without Decommission while the list row had it.
   */
  private get agentActions(): ResourceAction[] {
    if (!this.agent) return [];
    const note: ResourceAction[] = this.canSendNotes
      ? [
          {
            id: 'note',
            label: 'Note',
            icon: 'chat-left-text',
            tooltip: 'Tell the agent something before its next turn',
            onClick: () => void this.openNoteComposer(),
          },
        ]
      : [];
    const actions = actionsFor('agent', this.agent, {
      busy: this.actionLoading,
      canChangeOwner: this.featureFlags.user_management === true,
      renderTalk: (agent) => html`
        <talk-button
          .agent=${agent}
          source-context="agent-detail-view"
        ></talk-button>
      `,
      onRename: () => this.promptRename(),
      onEditTags: () => this.promptEditTags(),
      onChangeOwner: () => this.promptChangeOwner(),
      onLifecycle: (_agent, move) => {
        void this.updateAgentLifecycle(move);
      },
      onRemove: () => {
        void this.removeAgent();
      },
    });
    // After Talk (which brings its own element), before the everyday edits.
    const talkCount = actions.filter((action) => action.render).length;
    // Decommission and Remove are rare and destructive: a "More" menu at the
    // end of the row, not two red buttons at Rename's weight.
    const pinned = new Set([
      'rename',
      'edit-tags',
      'change-owner',
      'pause',
      'resume',
      'decommission',
      'remove',
    ]);
    return [
      ...actions.slice(0, talkCount),
      ...note,
      ...actions.slice(talkCount),
    ].map((action) =>
      pinned.has(action.id) ? { ...action, menu: true } : action
    );
  }

  private handleSshKeyDown(e: KeyboardEvent) {
    if (e.key === 'Enter') {
      const command = this.sshCommandText.trim();
      if (!command) return;

      this.sshTerminalOutput = [...this.sshTerminalOutput, `$ ${command}`];

      // Generate response
      let response: string[] = [];
      const lowerCmd = command.toLowerCase();
      if (lowerCmd === 'help') {
        response = [
          'Preloop Agent CLI Custom Actions:',
          '  help          - Show this command list',
          '  ls -la        - List sandboxed files and folders',
          '  git status    - Display git version control state',
          '  cat agent.log - Cat the active runtime logging outputs',
          '  clear         - Clear terminal screen',
        ];
      } else if (lowerCmd === 'clear') {
        this.sshTerminalOutput = [];
        this.sshCommandText = '';
        this.requestUpdate();
        return;
      } else if (lowerCmd === 'ls -la' || lowerCmd === 'ls') {
        response = [
          'total 32',
          'drwxr-xr-x    4 preloop  staff         128 May 31 22:50 .',
          'drwxr-xr-x   24 preloop  staff         768 May 31 22:45 ..',
          '-rwxr-xr-x    1 preloop  staff         480 May 31 22:50 preloop.py',
          '-rw-r--r--    1 preloop  staff        2048 May 31 22:50 firewall.json',
          '-rw-r--r--    1 preloop  staff         180 May 31 22:50 auth_token.jwt',
          '-rw-r--r--    1 preloop  staff       12490 May 31 22:50 agent.log',
        ];
      } else if (lowerCmd === 'git status') {
        response = [
          'On branch main',
          "Your branch is up to date with 'origin/main'.",
          '',
          'nothing to commit, working tree clean',
        ];
      } else if (lowerCmd === 'cat agent.log') {
        response = [
          '2026-05-31 22:45:01 [INFO] Starting Hermes Agent Micro-service...',
          '2026-05-31 22:45:02 [INFO] Loading configuration from firewall.json...',
          '2026-05-31 22:45:03 [INFO] Secure proxy models handshaking successful.',
          '2026-05-31 22:45:05 [INFO] Gateway authenticated via token JWT.',
          '2026-05-31 22:45:10 [INFO] Telemetry heartbeat connected successfully.',
          '2026-05-31 22:45:12 [INFO] Running passive listener queue...',
        ];
      } else {
        response = [
          `sh: command not found: ${command}`,
          'Type "help" to see available mock commands.',
        ];
      }

      this.sshTerminalOutput = [...this.sshTerminalOutput, ...response, ''];
      this.sshCommandText = '';
      this.requestUpdate();

      // Scroll to bottom of terminal
      setTimeout(() => {
        const term = this.shadowRoot?.querySelector('.ssh-terminal-body');
        if (term) term.scrollTop = term.scrollHeight;
      }, 50);
    }
  }

  private renderVNCTab() {
    const tags = this.agent?.tags || {};
    const host = tags.host || '127.0.0.1';
    const username = tags.username || 'ubuntu';
    const port = tags.port || '22';

    return html`
      <div
        class="${this.isFullscreen ? 'fullscreen-mode' : ''}"
        style="${
          this.isFullscreen
            ? `
          position: fixed;
          top: 0;
          left: 0;
          width: 100vw;
          height: 100vh;
          z-index: 99999;
          background: #0f172a;
          color: #f1f5f9;
          padding: var(--sl-spacing-2x-large);
          box-sizing: border-box;
          display: flex;
          flex-direction: column;
          gap: var(--sl-spacing-large);
          overflow: auto;
        `
            : ''
        }"
      >
        <sl-card
          style="border: none; box-shadow: 0 10px 32px rgba(19,27,46,0.03); border-radius: var(--sl-border-radius-large); background: ${
            this.isFullscreen ? '#1e293b' : 'var(--console-surface)'
          }; width: 100%;"
        >
          <div style="padding: var(--sl-spacing-large);">
            <div
              style="display: flex; justify-content: space-between; align-items: center; margin-bottom: var(--sl-spacing-large); flex-wrap: wrap; gap: var(--sl-spacing-medium);"
            >
              <div>
                <div
                  style="font-weight: 700; font-size: 1.25rem; color: ${
                    this.isFullscreen
                      ? '#ffffff'
                      : 'var(--sl-color-neutral-800)'
                  };"
                >
                  Graphical UI Access (Secure VNC Desktop)
                </div>
                <div
                  style="font-size: var(--sl-font-size-small); color: ${
                    this.isFullscreen
                      ? '#cbd5e1'
                      : 'var(--sl-color-neutral-600)'
                  }; margin-top: 4px;"
                >
                  Securely tunnel and view the graphical operational desktop
                  environment of this agent VM.
                </div>
              </div>
              <div
                style="display: flex; gap: var(--sl-spacing-small); align-items: center;"
              >
                <sl-badge variant="success">VNC Port Pre-Exposed</sl-badge>
                <sl-button
                  size="small"
                  @click=${() => {
                    this.isFullscreen = !this.isFullscreen;
                    this.requestUpdate();
                  }}
                >
                  <sl-icon
                    slot="prefix"
                    name=${
                      this.isFullscreen
                        ? 'fullscreen-exit'
                        : 'arrows-angle-expand'
                    }
                  ></sl-icon>
                  ${this.isFullscreen ? 'Exit Fullscreen' : 'Fullscreen'}
                </sl-button>
              </div>
            </div>

            <div
              style="display: flex; flex-direction: column; gap: var(--sl-spacing-large);"
            >
              <div
                style="background: ${
                  this.isFullscreen ? '#0f172a' : 'var(--sl-color-neutral-50)'
                }; padding: var(--sl-spacing-large); border-radius: var(--sl-border-radius-medium); border: 1px solid ${
                  this.isFullscreen ? '#334155' : 'var(--sl-color-neutral-200)'
                };"
              >
                <div
                  style="font-weight: 600; font-size: var(--sl-font-size-small); color: ${
                    this.isFullscreen
                      ? '#38bdf8'
                      : 'var(--sl-color-primary-700)'
                  }; margin-bottom: var(--sl-spacing-medium); text-transform: uppercase;"
                >
                  Step 1: Securely Tunnel VNC Port (5901)
                </div>
                <p
                  style="font-size: var(--sl-font-size-small); line-height: 1.5; color: ${
                    this.isFullscreen
                      ? '#cbd5e1'
                      : 'var(--sl-color-neutral-600)'
                  };"
                >
                  Establish an SSH tunnel to forward traffic on the target
                  server port 5901 to your local workstation's port 5901:
                </p>
                <div
                  style="display: flex; align-items: center; gap: var(--sl-spacing-small); background: ${
                    this.isFullscreen
                      ? '#1e293b'
                      : 'var(--sl-color-neutral-100)'
                  }; padding: var(--sl-spacing-small) var(--sl-spacing-medium); border-radius: var(--sl-border-radius-medium); border: 1px solid ${
                    this.isFullscreen
                      ? '#475569'
                      : 'var(--sl-color-neutral-300)'
                  }; margin-top: var(--sl-spacing-small);"
                >
                  <code
                    style="font-family: var(--sl-font-mono); font-size: 0.85rem; color: ${
                      this.isFullscreen
                        ? '#38bdf8'
                        : 'var(--sl-color-neutral-800)'
                    }; flex: 1; overflow-x: auto; white-space: nowrap;"
                  >
                    ssh -L 5901:127.0.0.1:5901 ${username}@${host} -p ${port} -N
                  </code>
                  <sl-copy-button
                    value="ssh -L 5901:127.0.0.1:5901 ${username}@${host} -p ${port} -N"
                  ></sl-copy-button>
                </div>
              </div>

              <div
                style="background: ${
                  this.isFullscreen ? '#0f172a' : 'var(--sl-color-neutral-50)'
                }; padding: var(--sl-spacing-large); border-radius: var(--sl-border-radius-medium); border: 1px solid ${
                  this.isFullscreen ? '#334155' : 'var(--sl-color-neutral-200)'
                };"
              >
                <div
                  style="font-weight: 600; font-size: var(--sl-font-size-small); color: ${
                    this.isFullscreen
                      ? '#38bdf8'
                      : 'var(--sl-color-primary-700)'
                  }; margin-bottom: var(--sl-spacing-medium); text-transform: uppercase;"
                >
                  Step 2: Connect Local VNC Client
                </div>
                <p
                  style="font-size: var(--sl-font-size-small); line-height: 1.5; color: ${
                    this.isFullscreen
                      ? '#cbd5e1'
                      : 'var(--sl-color-neutral-600)'
                  }; margin: 0;"
                >
                  Once the port forwarding tunnel is running, open any standard
                  VNC viewer client (e.g. RealVNC, TigerVNC, or built-in macOS
                  Screen Sharing) and connect to:
                </p>
                <div
                  style="display: flex; align-items: center; gap: var(--sl-spacing-small); background: ${
                    this.isFullscreen
                      ? '#1e293b'
                      : 'var(--sl-color-neutral-100)'
                  }; padding: var(--sl-spacing-small) var(--sl-spacing-medium); border-radius: var(--sl-border-radius-medium); border: 1px solid ${
                    this.isFullscreen
                      ? '#475569'
                      : 'var(--sl-color-neutral-300)'
                  }; margin-top: var(--sl-spacing-small);"
                >
                  <code
                    style="font-family: var(--sl-font-mono); font-size: 0.85rem; color: ${
                      this.isFullscreen
                        ? '#38bdf8'
                        : 'var(--sl-color-neutral-800)'
                    }; flex: 1; overflow-x: auto; white-space: nowrap;"
                  >
                    vnc://localhost:5901
                  </code>
                  <sl-copy-button value="vnc://localhost:5901"></sl-copy-button>
                </div>
              </div>
            </div>
          </div>
        </sl-card>
      </div>
    `;
  }

  private renderSSHTab() {
    const tags = this.agent?.tags || {};
    const host = tags.host || '127.0.0.1';
    const username = tags.username || 'ubuntu';
    const port = tags.port || '22';

    return html`
      <div
        class="${this.isFullscreen ? 'fullscreen-mode' : ''}"
        style="${
          this.isFullscreen
            ? `
          position: fixed;
          top: 0;
          left: 0;
          width: 100vw;
          height: 100vh;
          z-index: 99999;
          background: #0f172a;
          color: #f1f5f9;
          padding: var(--sl-spacing-2x-large);
          box-sizing: border-box;
          display: flex;
          flex-direction: column;
          gap: var(--sl-spacing-large);
          overflow: auto;
        `
            : ''
        }"
      >
        <sl-card
          style="border: none; box-shadow: 0 10px 32px rgba(19,27,46,0.03); border-radius: var(--sl-border-radius-large); background: ${
            this.isFullscreen ? '#1e293b' : 'var(--console-surface)'
          }; width: 100%;"
        >
          <div style="padding: var(--sl-spacing-large);">
            <div
              style="display: flex; justify-content: space-between; align-items: center; margin-bottom: var(--sl-spacing-large); flex-wrap: wrap; gap: var(--sl-spacing-medium);"
            >
              <div>
                <div
                  style="font-weight: 700; font-size: 1.25rem; color: ${
                    this.isFullscreen
                      ? '#ffffff'
                      : 'var(--sl-color-neutral-800)'
                  };"
                >
                  Command Terminal (SSH Access)
                </div>
                <div
                  style="font-size: var(--sl-font-size-small); color: ${
                    this.isFullscreen
                      ? '#cbd5e1'
                      : 'var(--sl-color-neutral-600)'
                  }; margin-top: 4px;"
                >
                  Connect directly to the governed agent VM node.
                </div>
              </div>
              <div
                style="display: flex; gap: var(--sl-spacing-small); align-items: center;"
              >
                <sl-badge variant="primary">SSH Ready</sl-badge>
                <sl-button
                  size="small"
                  @click=${() => {
                    this.isFullscreen = !this.isFullscreen;
                    this.requestUpdate();
                  }}
                >
                  <sl-icon
                    slot="prefix"
                    name=${
                      this.isFullscreen
                        ? 'fullscreen-exit'
                        : 'arrows-angle-expand'
                    }
                  ></sl-icon>
                  ${this.isFullscreen ? 'Exit Fullscreen' : 'Fullscreen'}
                </sl-button>
              </div>
            </div>

            <div
              style="display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: var(--sl-spacing-large); margin-bottom: var(--sl-spacing-large);"
            >
              <div
                style="background: ${
                  this.isFullscreen ? '#0f172a' : 'var(--sl-color-neutral-50)'
                }; padding: var(--sl-spacing-large); border-radius: var(--sl-border-radius-medium); border: 1px solid ${
                  this.isFullscreen ? '#334155' : 'var(--sl-color-neutral-200)'
                };"
              >
                <div
                  style="font-weight: 600; font-size: var(--sl-font-size-small); color: ${
                    this.isFullscreen
                      ? '#38bdf8'
                      : 'var(--sl-color-primary-700)'
                  }; margin-bottom: var(--sl-spacing-medium); text-transform: uppercase;"
                >
                  Connection Details
                </div>
                <div
                  style="display: flex; flex-direction: column; gap: var(--sl-spacing-small); font-size: var(--sl-font-size-small);"
                >
                  <div style="display: flex; justify-content: space-between;">
                    <span style="color: var(--console-meta-color);">Host:</span>
                    <strong style="font-family: monospace;">${host}</strong>
                  </div>
                  <div style="display: flex; justify-content: space-between;">
                    <span style="color: var(--console-meta-color);">Port:</span>
                    <strong style="font-family: monospace;">${port}</strong>
                  </div>
                  <div style="display: flex; justify-content: space-between;">
                    <span style="color: var(--console-meta-color);"
                      >Username:</span
                    >
                    <strong style="font-family: monospace;">${username}</strong>
                  </div>
                  <div style="display: flex; justify-content: space-between;">
                    <span style="color: var(--console-meta-color);"
                      >Authentication:</span
                    >
                    <strong>SSH Key / Password</strong>
                  </div>
                </div>
              </div>

              <div
                style="background: ${
                  this.isFullscreen ? '#0f172a' : 'var(--sl-color-neutral-50)'
                }; padding: var(--sl-spacing-large); border-radius: var(--sl-border-radius-medium); border: 1px solid ${
                  this.isFullscreen ? '#334155' : 'var(--sl-color-neutral-200)'
                }; display: flex; flex-direction: column; justify-content: space-between;"
              >
                <div>
                  <div
                    style="font-weight: 600; font-size: var(--sl-font-size-small); color: ${
                      this.isFullscreen
                        ? '#38bdf8'
                        : 'var(--sl-color-primary-700)'
                    }; margin-bottom: var(--sl-spacing-small); text-transform: uppercase;"
                  >
                    Quick Connect Command
                  </div>
                  <p
                    style="font-size: var(--sl-font-size-small); margin: 0 0 var(--sl-spacing-medium) 0; color: ${
                      this.isFullscreen
                        ? '#cbd5e1'
                        : 'var(--sl-color-neutral-600)'
                    };"
                  >
                    Run this command in your local terminal to establish an
                    interactive SSH session.
                  </p>
                </div>
                <div
                  style="display: flex; align-items: center; gap: var(--sl-spacing-small); background: ${
                    this.isFullscreen
                      ? '#1e293b'
                      : 'var(--sl-color-neutral-100)'
                  }; padding: var(--sl-spacing-small) var(--sl-spacing-medium); border-radius: var(--sl-border-radius-medium); border: 1px solid ${
                    this.isFullscreen
                      ? '#475569'
                      : 'var(--sl-color-neutral-300)'
                  };"
                >
                  <code
                    style="font-family: var(--sl-font-mono); font-size: 0.85rem; color: ${
                      this.isFullscreen
                        ? '#38bdf8'
                        : 'var(--sl-color-neutral-800)'
                    }; flex: 1; overflow-x: auto; white-space: nowrap;"
                  >
                    ssh ${username}@${host} -p ${port}
                  </code>
                  <sl-copy-button
                    value="ssh ${username}@${host} -p ${port}"
                  ></sl-copy-button>
                </div>
              </div>
            </div>

            <div
              style="background: ${
                this.isFullscreen ? '#1e293b' : 'var(--sl-color-neutral-50)'
              }; padding: var(--sl-spacing-large); border-radius: var(--sl-border-radius-medium); border: 1px solid ${
                this.isFullscreen ? '#334155' : 'var(--sl-color-neutral-200)'
              };"
            >
              <h4
                style="margin: 0 0 var(--sl-spacing-small) 0; font-weight: 600; color: ${
                  this.isFullscreen ? '#ffffff' : 'var(--sl-color-neutral-800)'
                };"
              >
                How to access pre-exposed VNC / Web services
              </h4>
              <p
                style="margin: 0; font-size: var(--sl-font-size-small); line-height: 1.5; color: ${
                  this.isFullscreen ? '#cbd5e1' : 'var(--sl-color-neutral-600)'
                };"
              >
                Since VNC and Agent Web UIs are typically hosted internally
                within the isolated VM node sandbox for security, you should
                tunnel the ports securely using local port forwarding. E.g., to
                access a web dashboard on port 8000, run:
                <code
                  style="display: block; margin: var(--sl-spacing-small) 0; padding: var(--sl-spacing-small); background: ${
                    this.isFullscreen
                      ? '#0f172a'
                      : 'var(--sl-color-neutral-100)'
                  }; border-radius: 4px; font-family: var(--sl-font-mono); font-size: 0.85rem; color: ${
                    this.isFullscreen
                      ? '#38bdf8'
                      : 'var(--sl-color-neutral-800)'
                  };"
                >
                  ssh -L 8000:localhost:8000 ${username}@${host} -p ${port} -N
                </code>
                Then navigate to
                <a
                  href="http://localhost:8000"
                  target="_blank"
                  style="color: var(--sl-color-primary-600); font-weight: 500;"
                  >http://localhost:8000</a
                >
                on your browser.
              </p>
            </div>
          </div>
        </sl-card>
      </div>
    `;
  }

  private renderDashboardTab() {
    const tags = this.agent?.tags || {};
    const host = tags.host || '127.0.0.1';
    const username = tags.username || 'ubuntu';
    const port = tags.port || '22';

    return html`
      <div
        class="${this.isFullscreen ? 'fullscreen-mode' : ''}"
        style="${
          this.isFullscreen
            ? `
          position: fixed;
          top: 0;
          left: 0;
          width: 100vw;
          height: 100vh;
          z-index: 99999;
          background: #0f172a;
          color: #f1f5f9;
          padding: var(--sl-spacing-2x-large);
          box-sizing: border-box;
          display: flex;
          flex-direction: column;
          gap: var(--sl-spacing-large);
          overflow: auto;
        `
            : ''
        }"
      >
        <sl-card
          style="border: none; box-shadow: 0 10px 32px rgba(19,27,46,0.03); border-radius: var(--sl-border-radius-large); background: ${
            this.isFullscreen ? '#1e293b' : 'var(--console-surface)'
          }; width: 100%;"
        >
          <div style="padding: var(--sl-spacing-large);">
            <div
              style="display: flex; justify-content: space-between; align-items: center; margin-bottom: var(--sl-spacing-large); flex-wrap: wrap; gap: var(--sl-spacing-medium);"
            >
              <div>
                <div
                  style="font-weight: 700; font-size: 1.25rem; color: ${
                    this.isFullscreen
                      ? '#ffffff'
                      : 'var(--sl-color-neutral-800)'
                  };"
                >
                  Agent Web UI Portal Access
                </div>
                <div
                  style="font-size: var(--sl-font-size-small); color: ${
                    this.isFullscreen
                      ? '#cbd5e1'
                      : 'var(--sl-color-neutral-600)'
                  }; margin-top: 4px;"
                >
                  Access the web-based operational dashboards served directly
                  from the agent runtime.
                </div>
              </div>
              <div
                style="display: flex; gap: var(--sl-spacing-small); align-items: center;"
              >
                <sl-badge variant="neutral">Sandbox Port Forwarding</sl-badge>
                <sl-button
                  size="small"
                  @click=${() => {
                    this.isFullscreen = !this.isFullscreen;
                    this.requestUpdate();
                  }}
                >
                  <sl-icon
                    slot="prefix"
                    name=${
                      this.isFullscreen
                        ? 'fullscreen-exit'
                        : 'arrows-angle-expand'
                    }
                  ></sl-icon>
                  ${this.isFullscreen ? 'Exit Fullscreen' : 'Fullscreen'}
                </sl-button>
              </div>
            </div>

            <div
              style="display: flex; flex-direction: column; gap: var(--sl-spacing-large);"
            >
              <div
                style="background: ${
                  this.isFullscreen ? '#0f172a' : 'var(--sl-color-neutral-50)'
                }; padding: var(--sl-spacing-large); border-radius: var(--sl-border-radius-medium); border: 1px solid ${
                  this.isFullscreen ? '#334155' : 'var(--sl-color-neutral-200)'
                };"
              >
                <div
                  style="font-weight: 600; font-size: var(--sl-font-size-small); color: ${
                    this.isFullscreen
                      ? '#38bdf8'
                      : 'var(--sl-color-primary-700)'
                  }; margin-bottom: var(--sl-spacing-medium); text-transform: uppercase;"
                >
                  Port Forwarding Instructions
                </div>
                <p
                  style="font-size: var(--sl-font-size-small); line-height: 1.5; color: ${
                    this.isFullscreen
                      ? '#cbd5e1'
                      : 'var(--sl-color-neutral-600)'
                  };"
                >
                  The agent serves its Web UI inside the isolated VM node
                  sandbox (typically on port 8080/8000). Establish an SSH tunnel
                  to access it securely from your local browser:
                </p>
                <div
                  style="display: flex; align-items: center; gap: var(--sl-spacing-small); background: ${
                    this.isFullscreen
                      ? '#1e293b'
                      : 'var(--sl-color-neutral-100)'
                  }; padding: var(--sl-spacing-small) var(--sl-spacing-medium); border-radius: var(--sl-border-radius-medium); border: 1px solid ${
                    this.isFullscreen
                      ? '#475569'
                      : 'var(--sl-color-neutral-300)'
                  }; margin-top: var(--sl-spacing-small);"
                >
                  <code
                    style="font-family: var(--sl-font-mono); font-size: 0.85rem; color: ${
                      this.isFullscreen
                        ? '#38bdf8'
                        : 'var(--sl-color-neutral-800)'
                    }; flex: 1; overflow-x: auto; white-space: nowrap;"
                  >
                    ssh -L 8080:127.0.0.1:8080 ${username}@${host} -p ${port} -N
                  </code>
                  <sl-copy-button
                    value="ssh -L 8080:127.0.0.1:8080 ${username}@${host} -p ${port} -N"
                  ></sl-copy-button>
                </div>
              </div>

              <div
                style="background: ${
                  this.isFullscreen ? '#0f172a' : 'var(--sl-color-neutral-50)'
                }; padding: var(--sl-spacing-large); border-radius: var(--sl-border-radius-medium); border: 1px solid ${
                  this.isFullscreen ? '#334155' : 'var(--sl-color-neutral-200)'
                };"
              >
                <div
                  style="font-weight: 600; font-size: var(--sl-font-size-small); color: ${
                    this.isFullscreen
                      ? '#38bdf8'
                      : 'var(--sl-color-primary-700)'
                  }; margin-bottom: var(--sl-spacing-medium); text-transform: uppercase;"
                >
                  Access Dashboard
                </div>
                <p
                  style="font-size: var(--sl-font-size-small); line-height: 1.5; color: ${
                    this.isFullscreen
                      ? '#cbd5e1'
                      : 'var(--sl-color-neutral-600)'
                  }; margin-bottom: var(--sl-spacing-medium);"
                >
                  Once the tunnel is connected, access the web control panel of
                  the agent at:
                </p>
                <div
                  style="display: flex; gap: var(--sl-spacing-medium); align-items: center;"
                >
                  <sl-button
                    href="http://localhost:8080"
                    target="_blank"
                    variant="primary"
                    size="small"
                  >
                    <sl-icon slot="suffix" name="box-arrow-up-right"></sl-icon>
                    Open Web UI (localhost:8080)
                  </sl-button>
                </div>
              </div>
            </div>
          </div>
        </sl-card>
      </div>
    `;
  }

  private renderFlowsTab() {
    if (!this.associatedFlowsLoaded) {
      return html`<p role="status">
        ${this.associatedFlowsError || 'Loading associated flows…'}
      </p>`;
    }
    return html`
      <sl-card
        style="border: none; box-shadow: 0 10px 32px rgba(19,27,46,0.03); border-radius: var(--sl-border-radius-large); background: var(--console-surface); width: 100%;"
      >
        <div style="padding: var(--sl-spacing-large);">
          <div
            style="display: flex; justify-content: space-between; align-items: center; margin-bottom: var(--sl-spacing-medium);"
          >
            <div
              style="font-weight: 700; font-size: 1.15rem; color: var(--sl-color-neutral-800);"
            >
              Flows using this agent
            </div>
            ${
              this.associatedFlows.length > 0
                ? html`
                    <a
                      href="/console/flows/new?agent_id=${this.agentId}"
                      style="text-decoration: none;"
                    >
                      <sl-button variant="primary" size="small">
                        <sl-icon name="plus-lg" slot="prefix"></sl-icon>
                        Create flow
                      </sl-button>
                    </a>
                  `
                : nothing
            }
          </div>

          ${
            this.associatedFlows.length === 0
              ? html`
                  <div
                    style="
                    text-align: center;
                    padding: var(--sl-spacing-3x-large);
                    background: var(--sl-color-neutral-50);
                    border-radius: var(--sl-border-radius-medium);
                    color: var(--console-meta-color);
                  "
                  >
                    <sl-icon
                      name="diagram-3"
                      style="font-size: 2.5rem; margin-bottom: var(--sl-spacing-medium); opacity: 0.6;"
                    ></sl-icon>
                    <p
                      style="margin: 0; font-size: var(--sl-font-size-medium);"
                    >
                      No flow uses this agent yet.
                    </p>
                    <p
                      style="margin: 4px 0 0 0; font-size: var(--sl-font-size-small); color: var(--console-meta-color);"
                    >
                      Add it as a step in a flow to have it run on a schedule or
                      on an event.
                    </p>
                    <a
                      href="/console/flows/new?agent_id=${this.agentId}"
                      style="text-decoration: none; display: inline-block; margin-top: var(--sl-spacing-large);"
                    >
                      <sl-button variant="primary" size="small"
                        >Create flow</sl-button
                      >
                    </a>
                  </div>
                `
              : html`
                  <div
                    style="display: flex; flex-direction: column; gap: var(--sl-spacing-medium);"
                  >
                    ${this.associatedFlows.map(
                      (flow) => html`
                        <div
                          style="
                        background: var(--console-surface);
                        border: 1px solid var(--console-hairline);
                        border-radius: var(--sl-border-radius-medium);
                        padding: var(--sl-spacing-large);
                        display: flex;
                        justify-content: space-between;
                        align-items: center;
                        box-shadow: 0 2px 4px rgba(19,27,46,0.01);
                      "
                        >
                          <div>
                            <div
                              style="font-weight: 600; font-size: var(--sl-font-size-medium); color: var(--sl-color-neutral-800); display: flex; align-items: center; gap: 8px;"
                            >
                              <sl-icon
                                name=${flow.icon || 'diagram-3'}
                                style="color: var(--sl-color-primary-500);"
                              ></sl-icon>
                              ${flow.name}
                            </div>
                            <div
                              style="font-size: var(--sl-font-size-small); color: var(--console-meta-color); margin-top: 4px;"
                            >
                              ${flow.description || 'No description provided.'}
                            </div>
                            <div
                              style="font-size: var(--sl-font-size-x-small); color: var(--console-meta-color); margin-top: 6px; display: flex; gap: 12px;"
                            >
                              <span
                                >Trigger:
                                <strong
                                  >${
                                    flow.trigger_event_source === 'webhook'
                                      ? 'Webhook'
                                      : 'Tracker'
                                  }</strong
                                ></span
                              >
                              <span
                                >Status:
                                <strong
                                  >${
                                    flow.is_enabled ? 'Enabled' : 'Disabled'
                                  }</strong
                                ></span
                              >
                            </div>
                          </div>
                          <a
                            href="/console/flows/${flow.id}"
                            style="text-decoration: none;"
                          >
                            <sl-button size="small">Configure Flow</sl-button>
                          </a>
                        </div>
                      `
                    )}
                  </div>
                `
          }
        </div>
      </sl-card>
    `;
  }

  /**
   * Back returns to the page the reader came from when the router navigated
   * here from inside the console. Opened directly, from a shared link or a
   * new tab there is nothing in-app behind it, so the button's own link to
   * the Agents list is used instead of leaving the console.
   */
  private handleBack = (event: Event): void => {
    if (!hasInAppHistory()) return;
    event.preventDefault();
    window.history.back();
  };

  /** Writes the open tab to `?tab=` so a reload or a shared link keeps it. */
  private rememberTab(tab: string): void {
    const url = new URL(window.location.href);
    if (url.searchParams.get('tab') === tab) return;
    url.searchParams.set('tab', tab);
    window.history.replaceState(
      window.history.state,
      '',
      `${url.pathname}${url.search}${url.hash}`
    );
  }

  /** An error or a missing agent, with a way back to the list. */
  private renderLoadProblem(body: unknown) {
    return html`
      <view-header headerText="Agent">
        <div slot="top" style="margin-bottom: var(--sl-spacing-small);">
          <sl-button
            variant="text"
            size="small"
            href="/console/agents"
            style="margin-left: -12px;"
          >
            <sl-icon slot="prefix" name="arrow-left"></sl-icon> Back to Agents
          </sl-button>
        </div>
      </view-header>
      <div class="page" style="padding-top: 0;">${body}</div>
    `;
  }

  /** Shared action for setup panels that need a freshly created agent key. */
  async openCreateCredential(): Promise<ManagedAgentCredentialCreateResult | null> {
    if (this.agent?.is_shared) return null;
    this.activeTab = 'credentials';
    this.rememberTab('credentials');
    await this.updateComplete;
    return (
      this.renderRoot
        .querySelector<AgentCredentialsCard>('agent-credentials-card')
        ?.openCreate() ?? null
    );
  }

  /**
   * Render extensions reported for this agent's kind.
   *
   * The managed agent is not linked to a reporting device, so rows are
   * scoped to the agent kind across the account, and the caption says so.
   *
   * Returns:
   *   TemplateResult | typeof nothing: The section, or nothing without a kind.
   */
  private renderExtensions(): TemplateResult | typeof nothing {
    const kind =
      this.agent?.agent_kind || this.agent?.session_source_type || '';
    if (!kind) return nothing;
    const session = currentConsoleSession();
    if (isNewConsole() && session?.enabled) {
      return this.activeTab === 'extensions'
        ? html`<extension-context
            data-testid="agent-extensions"
            .session=${session}
            .agentId=${this.agentId}
            @extensions-loaded=${(
              e: CustomEvent<{ count: number; more: boolean }>
            ) => {
              this.extensionCount = e.detail;
            }}
          ></extension-context>`
        : nothing;
    }
    return html`<section
      data-testid="agent-extensions"
      ?hidden=${this.activeTab !== 'extensions'}
    >
      <p data-testid="agent-extensions-caption">
        Extensions reported for ${kind} agents in this account.
        <a href=${consoleHref('/console/agents?section=extensions')}
          >Open the account inventory</a
        >.
      </p>
      <extension-inventory
        .agentKind=${kind}
        emptyText=${`No device has reported extensions for ${kind} agents.`}
        @extensions-loaded=${(
          event: CustomEvent<{ count: number; more: boolean }>
        ) => {
          this.extensionCount = event.detail;
        }}
      ></extension-inventory>
    </section>`;
  }

  render() {
    if (this.agentId === 'preloop_agent')
      return !isNewConsole()
        ? html`<a href="/console/agents">Agents</a>`
        : html`<builtin-agent-settings
            .tab=${this.builtinTab}
          ></builtin-agent-settings>`;
    if (this.loading) {
      return html`
        <div class="loading-state">
          <sl-spinner></sl-spinner>
          <div>Loading agent details…</div>
        </div>
      `;
    }

    if (this.error) {
      return this.renderLoadProblem(
        html`<sl-alert open variant="danger" role="alert" data-agent-error>
          <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
          <strong>Could not load this agent</strong><br />
          ${this.error}
          <div style="margin-top: var(--sl-spacing-small);">
            <sl-button size="small" @click=${() => void this.loadData()}>
              <sl-icon slot="prefix" name="arrow-clockwise"></sl-icon>
              Try again
            </sl-button>
          </div>
        </sl-alert>`
      );
    }

    if (!this.agent) {
      return this.renderLoadProblem(
        html`<div class="empty-state" data-agent-not-found>
          Agent not found. It may have been removed, or you may not have access
          to it.
        </div>`
      );
    }

    const aggregate = this.aggregate;
    // Resolved once per render instead of once per model row.
    const allowedModelAliases = this.getAllowedModelAliases();

    return html`
      <view-header headerText=${this.agent.display_name}>
        <div slot="top" style="margin-bottom: var(--sl-spacing-small);">
          <sl-button
            variant="text"
            size="small"
            href="/console/agents"
            class="back-button"
            @click=${this.handleBack}
            style="margin-left: -12px;"
          >
            <sl-icon slot="prefix" name="arrow-left"></sl-icon> Back
          </sl-button>
        </div>
        <div
          slot="title-prefix"
          style="display: flex; align-items: center; color: var(--sl-color-neutral-900);"
        >
          ${renderAgentIcon(
            this.agent.agent_kind || this.agent.session_source_type,
            'font-size: 1.2em; display: block;'
          )}
        </div>
        <div slot="main-column" class="header-actions">
          <capability-extension
            name="resource-access"
            style="display: contents;"
            .context=${{
              kind: 'managed_agent',
              resourceId: this.agent.id,
              sharedFrom: this.agent.is_shared
                ? this.agent.owner_name
                : undefined,
              readOnly: this.agent.read_only || this.agent.is_shared,
            }}
          ></capability-extension>
          <resource-actions .actions=${this.agentActions}></resource-actions>
        </div>
      </view-header>
      <div class="page" style="padding-top: 0;">
        ${this.renderSummaryStrip(aggregate)} ${this.renderDesktopEnable()}
        ${
          this.canViewApprovalReadiness &&
          this.activeTab !== 'tools' &&
          this.agent.lifecycle_state === 'active'
            ? html`
                <approval-readiness
                  compact
                  .agentId=${this.agentId}
                ></approval-readiness>
              `
            : nothing
        }
        ${
          this.agent.agent_kind === 'cursor'
            ? html`
                <p data-cursor-runner-route>
                  Run flows with the signed-in Cursor CLI on your machine's
                  runner. Cursor does not use Existing agent mode.
                  <a href="/console/flows/new?agent_type=cursor"
                    >Create flow with Cursor on my runner</a
                  >
                  ·
                  <a href=${consoleHref('/console/runners')}
                    >Check runners and consent</a
                  >. Cursor runs are not gateway metered; flow token and spend
                  limits do not apply.
                </p>
              `
            : nothing
        }
        <details class="agent-settings">
          <summary>
            ${this.agent.is_shared ? nothing : html`Session permissions: ${SESSION_CONSENT_OPTIONS.find((option) => option.value === (this.agent?.others_may_start_sessions ?? 'ask_me'))?.label} ·`}
            Identity and validation
          </summary>
          <p>
            ${this.getLiveValidationLabel()}${this.agent.last_validated_at ? ` · ${formatRelativeTime(this.agent.last_validated_at)}` : ''}
          </p>
          ${this.renderSessionConsent()} ${this.renderIdentityHistory()}
        </details>

        <!-- Sub-view Tab Navigation -->
        ${(() => {
          const tags = this.agent?.tags || {};
          const supportsSSH =
            this.agent?.enrolled_via === 'kube_virt' ||
            this.agent?.enrolled_via === 'ssh' ||
            this.agent?.session_source_type === 'kube_virt' ||
            this.agent?.session_source_type === 'ssh' ||
            (tags && (tags.compute === 'kube_virt' || tags.compute === 'ssh'));
          const isVncEnabled = tags && tags.vnc === 'true';
          const controlEnabled = getAgentControlState(this.agent).enabled;

          return html`
            <div
              style="margin-top: var(--sl-spacing-small); margin-bottom: var(--sl-spacing-small); border-bottom: 1px solid var(--sl-color-neutral-200); padding-bottom: 4px;"
            >
              <sl-tab-group
                @sl-tab-show=${(e: any) => {
                  this.activeTab = e.detail.name as typeof this.activeTab;
                  this.rememberTab(this.activeTab);
                  if (this.activeTab === 'tools' || this.activeTab === 'models')
                    void this.ensureEditorContext();
                  if (this.activeTab === 'associated-flows')
                    void this.loadAssociatedFlows();
                  void this.loadActiveTabData();
                }}
                style="--indicator-color: var(--sl-color-primary-600);"
              >
                <sl-tab
                  slot="nav"
                  panel="sessions"
                  ?active=${this.activeTab === 'sessions'}
                  >Session history</sl-tab
                >
                <sl-tab
                  slot="nav"
                  panel="tools"
                  ?active=${this.activeTab === 'tools'}
                  >Tools & governance</sl-tab
                >
                <sl-tab
                  slot="nav"
                  panel="models"
                  ?active=${this.activeTab === 'models'}
                  >Models & spend</sl-tab
                >

                ${
                  this.desktopEndpoints.length > 0
                    ? html`<sl-tab
                        slot="nav"
                        panel="desktop"
                        ?active=${this.activeTab === 'desktop'}
                        >Desktop</sl-tab
                      >`
                    : nothing
                }
                ${
                  supportsSSH
                    ? html`
                        <sl-tab
                          slot="nav"
                          panel="ssh"
                          ?active=${this.activeTab === 'ssh'}
                          >Command terminal (SSH)</sl-tab
                        >
                        ${
                          isVncEnabled
                            ? html`
                                <sl-tab
                                  slot="nav"
                                  panel="vnc"
                                  ?active=${this.activeTab === 'vnc'}
                                  >Graphical UI (VNC)</sl-tab
                                >
                              `
                            : nothing
                        }
                        <sl-tab
                          slot="nav"
                          panel="dashboard"
                          ?active=${this.activeTab === 'dashboard'}
                          >Agent web UI</sl-tab
                        >
                      `
                    : nothing
                }
                ${
                  controlEnabled
                    ? html`
                        <sl-tab
                          slot="nav"
                          panel="associated-flows"
                          ?active=${this.activeTab === 'associated-flows'}
                          >Associated
                          flows${this.associatedFlowsLoaded ? ` (${this.associatedFlows.length})` : ''}</sl-tab
                        >
                      `
                    : nothing
                }
                ${
                  this.canSendNotes || (this.notesTotal ?? 0) > 0
                    ? html`<sl-tab
                        slot="nav"
                        panel="notes"
                        data-testid="notes-tab"
                        ?active=${this.activeTab === 'notes'}
                        >Notes${
                          this.notesTotal !== null
                            ? ` (${this.notesTotal})`
                            : ''
                        }</sl-tab
                      >`
                    : nothing
                }
                ${
                  this.agent?.agent_kind || this.agent?.session_source_type
                    ? html`<sl-tab
                        slot="nav"
                        panel="extensions"
                        ?active=${this.activeTab === 'extensions'}
                        >Extensions${this.extensionCount ? ` (${this.extensionCount.count}${this.extensionCount.more ? '+' : ''})` : ''}</sl-tab
                      >`
                    : nothing
                }
                <sl-tab
                  slot="nav"
                  panel="credentials"
                  ?active=${this.activeTab === 'credentials'}
                  >Credentials</sl-tab
                >
              </sl-tab-group>
            </div>

            ${this.activeTab === 'sessions' ? this.renderSessionsTab() : nothing}
            ${
              this.activeTab === 'tools' &&
              this.agent?.id &&
              !this.agent.is_shared
                ? html`<upstream-connections
                    .principalId=${this.agent.id}
                  ></upstream-connections>`
                : nothing
            }
            ${
              (this.activeTab === 'tools' || this.activeTab === 'models') &&
              !this.editorContextReady
                ? html`<p role="status">
                    ${this.editorContextError || 'Loading governance and model settings…'}
                  </p>`
                : nothing
            }
            ${
              this.activeTab === 'tools' && this.editorContextReady
                ? html`
                    <sl-card
                      class="tools-card"
                      style="width: 100%; overflow: auto; max-height: 800px; display: flex; flex-direction: column; border: none; box-shadow: 0 10px 32px rgba(19,27,46,0.03); border-radius: var(--sl-border-radius-large);"
                    >
                      <div
                        class="stack"
                        style="overflow-y: auto; overflow-x: hidden; height: 100%; padding: var(--sl-spacing-large);"
                      >
                        <div
                          class="hero"
                          style="flex-shrink: 0; margin-bottom: var(--sl-spacing-medium);"
                        >
                          <div
                            style="display: flex; justify-content: space-between; align-items: center; width: 100%;"
                          >
                            <div>
                              <div class="hero-title">Tools & governance</div>
                              <div class="meta-line">
                                Agent-specific configurations overrides applying
                                only to this agent.
                              </div>
                            </div>
                          </div>
                        </div>

                        <div
                          class="stat-card"
                          style="display: flex; flex-direction: column; gap: var(--sl-spacing-small); flex-shrink: 0; margin-bottom: var(--sl-spacing-medium);"
                        >
                          <div
                            style="display: flex; align-items: center; justify-content: space-between; gap: var(--sl-spacing-medium);"
                          >
                            <div>
                              <div
                                class="stat-label"
                                style="display: flex; align-items: center; gap: 6px;"
                              >
                                <sl-icon name="shield-lock"></sl-icon>
                                Native tool approvals
                              </div>
                              <div class="meta-line">
                                Whether this agent's native tool calls (e.g.
                                shell commands, file edits) require human
                                approval, and which workflow decides. The
                                account default is configured in
                                ${
                                  isNewConsole()
                                    ? html`<a href="/console/tools/native"
                                          >Native tools</a
                                        >.
                                        ${this.agentId && currentConsoleSession()?.enabled && hasPermission(currentConsoleSession()?.permissions, 'manage_tools') ? html`<a href=${'/console/rules/edit?agent_id=' + encodeURIComponent(this.agentId) + '&back=' + encodeURIComponent(location.pathname + location.search)}>Write a rule for this agent</a>` : nothing}`
                                    : html`<a href="/console/tools">Tools</a>.`
                                }
                              </div>
                            </div>
                            <div
                              style="display: flex; align-items: center; gap: var(--sl-spacing-medium); flex-shrink: 0;"
                            >
                              <sl-select
                                aria-label="Native tool approval mode"
                                id="agent-native-tool-approvals-mode"
                                size="small"
                                hoist
                                style="min-width: 250px;"
                                .value=${
                                  this.governance.native_tool_approvals ?? ''
                                }
                                @sl-change=${(e: Event) => {
                                  this.saveNativeToolApprovalsMode(
                                    (e.target as HTMLSelectElement).value
                                  );
                                }}
                              >
                                <sl-option value="">
                                  Inherit account default
                                  (${
                                    this.accountNativeApprovalDefault === 'off'
                                      ? 'currently: Off'
                                      : this.accountNativeApprovalDefault ===
                                          'enforce'
                                        ? 'currently: Enforce'
                                        : 'Enforce'
                                  })
                                </sl-option>
                                <sl-option value="enforce">
                                  Enforce: always require approval
                                </sl-option>
                                <sl-option value="off">
                                  Off: auto-approve (recorded)
                                </sl-option>
                              </sl-select>
                              <sl-select
                                aria-label="Approval workflow"
                                id="agent-approval-workflow-select"
                                size="small"
                                hoist
                                style=${
                                  this.effectiveNativeToolApprovals() === 'off'
                                    ? 'min-width: 280px; opacity: 0.5;'
                                    : 'min-width: 280px;'
                                }
                                ?disabled=${
                                  this.effectiveNativeToolApprovals() === 'off'
                                }
                                .value=${
                                  this.governance.approval_workflow_id ?? ''
                                }
                                @sl-change=${(e: Event) => {
                                  const value = (e.target as HTMLSelectElement)
                                    .value;
                                  this.saveApprovalWorkflowSelection(
                                    value || null
                                  );
                                }}
                              >
                                <sl-option value=""
                                  >Account default workflow</sl-option
                                >
                                ${this.approvalWorkflows.map(
                                  (workflow: any) => html`
                                    <sl-option value=${workflow.id}>
                                      ${workflow.name}${
                                        workflow.is_default
                                          ? ' (account default)'
                                          : ''
                                      }
                                    </sl-option>
                                  `
                                )}
                              </sl-select>
                            </div>
                          </div>
                          ${
                            this.canViewApprovalReadiness
                              ? html`<approval-readiness
                                  .agentId=${this.agentId}
                                  .workflowId=${this.governance.approval_workflow_id || ''}
                                  .enforced=${this.effectiveNativeToolApprovals() !== 'off'}
                                ></approval-readiness>`
                              : nothing
                          }
                          ${
                            this.effectiveNativeToolApprovals() === 'off'
                              ? html`
                                  <sl-alert
                                    id="agent-native-tool-approvals-off-note"
                                    variant="warning"
                                    open
                                  >
                                    <sl-icon
                                      slot="icon"
                                      name="exclamation-triangle"
                                    ></sl-icon>
                                    Approvals are bypassed server-side: Preloop
                                    now auto-approves this agent's escalated
                                    tool calls without asking anyone. They are
                                    still recorded in Approvals, marked
                                    auto-approved and excluded from your
                                    approval stats, so you keep the audit trail.
                                    ${
                                      // The local hook, and the command that
                                      // removes it, only exist for agents the
                                      // CLI onboarded. A custom agent has no
                                      // hook to disable, so telling its owner
                                      // to re-onboard would send them at a
                                      // command that cannot find it.
                                      isCliOnboardableAgentKind(
                                        this.agent?.agent_kind ||
                                          this.agent?.session_source_type
                                      )
                                        ? html`The local hook installed at
                                            onboarding still adds a network
                                            round-trip to Preloop on every tool
                                            call.
                                            <sl-details
                                              summary="How to fully disable the hook locally"
                                              style="margin-top: var(--sl-spacing-small);"
                                            >
                                              <div class="meta-line">
                                                Re-onboard without approvals:
                                                <code
                                                  >preloop agents offboard
                                                  &lt;agent&gt;</code
                                                >
                                                then
                                                <code
                                                  >preloop agents onboard
                                                  &lt;agent&gt;</code
                                                >
                                                without
                                                <code>--approvals</code>. Or
                                                remove the hook entry by hand:
                                                delete the Preloop PreToolUse
                                                entry from
                                                <code
                                                  >~/.claude/settings.json</code
                                                >
                                                (Claude Code), or the Preloop
                                                entries in
                                                <code
                                                  >~/.cursor/hooks.json</code
                                                >
                                                (Cursor) /
                                                <code>~/.codex/hooks.json</code>
                                                (Codex CLI).
                                              </div>
                                            </sl-details>`
                                        : html`This agent is started by you, so
                                          there is no Preloop hook on a machine
                                          to remove.`
                                    }
                                  </sl-alert>
                                `
                              : nothing
                          }
                        </div>

                        <tools-editor-component
                          mode="scoped"
                          ?collapseByDefault=${true}
                          .tools=${this.toolCatalog}
                          .mcpServers=${this.mcpServers}
                          .scopedToolRules=${this.scopedToolRules}
                          .toolEnabledOverrides=${this.toolEnabledOverrides}
                          .approvalPolicies=${this.approvalWorkflows}
                          .features=${this.featureFlags}
                          @save-rule=${(e: CustomEvent) =>
                            this.saveScopedToolRule(
                              e.detail.tool.name,
                              e.detail.existingRule || e.detail.rule,
                              e.detail.formData,
                              e.detail
                            )}
                          @delete-rule=${(e: CustomEvent) =>
                            this.deleteScopedToolRule(
                              e.detail.tool.name,
                              e.detail.rule.id
                            )}
                          @reorder-rules=${(e: CustomEvent) =>
                            this.reorderScopedToolRules(
                              e.detail.tool.name,
                              e.detail.reorderedRules
                            )}
                          @toggle-enabled=${this.toggleToolEnabledOverride}
                          @revert-tool=${this.revertScopedTool}
                          @policy-created=${() => this.loadData()}
                        ></tools-editor-component>
                      </div>
                    </sl-card>
                  `
                : nothing
            }
            ${
              this.activeTab === 'models' && this.usageError
                ? html`<p role="alert" data-testid="usage-error">
                    Could not load spend per model (${this.usageError}). The
                    amounts below are not current.
                    <sl-button
                      size="small"
                      variant="text"
                      @click=${() => void this.loadUsageByModel(true)}
                      >Retry</sl-button
                    >
                  </p>`
                : nothing
            }
            ${
              this.activeTab === 'models' && this.editorContextReady
                ? html`
                    <sl-card
                      class="sessions-card"
                      style="width: 100%; --padding: 0;"
                    >
                      <div
                        class="stack"
                        style="padding: var(--sl-spacing-large);"
                      >
                        <div
                          class="hero"
                          style="margin-bottom: var(--sl-spacing-large);"
                        >
                          <div
                            style="display: flex; justify-content: space-between; align-items: center; width: 100%;"
                          >
                            <div>
                              <div class="hero-title">Models & spend</div>
                              <div class="meta-line">
                                Update the models this agent can use and set
                                monthly spend limits per model.
                              </div>
                            </div>
                            ${
                              isNewConsole() && currentConsoleSession()?.enabled
                                ? html`<sl-button
                                    size="small"
                                    ?disabled=${!hasPermission(currentConsoleSession()?.permissions, 'manage_budgets')}
                                    href=${'/console/spend/budgets?dialog=set&subject_type=managed_agent&subject_id=' + encodeURIComponent(this.agentId)}
                                    >Set a budget</sl-button
                                  >`
                                : html` <sl-button
                                    size="small"
                                    @click=${() => {
                                      this.budgetsDialogJson =
                                        this.modelBudgetsText;
                                      this.updateBudgetsDialogOpen = true;
                                    }}
                                  >
                                    <sl-icon
                                      slot="prefix"
                                      name="pencil"
                                    ></sl-icon>
                                    Edit Budgets
                                  </sl-button>`
                            }
                          </div>
                        </div>
                        <div
                          class="stack"
                          style="gap: var(--sl-spacing-medium);"
                        >
                          ${this.getDisplayedAgentModels().map(
                            (model: string) => {
                              const currentBudgets =
                                this.getParsedModelBudgets();
                              const budget = currentBudgets[model] || {};
                              const usage = this.hideCost
                                ? null
                                : this.getUsageForDisplayedModel(model);
                              const figure =
                                usage &&
                                spendFigure(
                                  usage.estimated_cost,
                                  usage.subscription_request_count === null &&
                                    !usage.unpriced_request_count
                                    ? null
                                    : usage.unpriced_request_count
                                );
                              const modelId = this.getDisplayedModelId(model);
                              return html`
                                <div
                                  class="stat-card"
                                  style="display: flex; gap: var(--sl-spacing-medium); align-items: center; justify-content: space-between;"
                                >
                                  <div class="stat-label">
                                    <sl-icon
                                      name="robot"
                                      style="margin-right: 4px;"
                                    ></sl-icon>
                                    ${
                                      modelId
                                        ? html`<a
                                            href=${consoleHref(
                                              `/console/ai-models/${encodeURIComponent(
                                                modelId
                                              )}`
                                            )}
                                            class="session-link"
                                            style="font-weight: 500;"
                                            >${model}</a
                                          >`
                                        : html`<span style="font-weight: 500;"
                                            >${model}</span
                                          >`
                                    }
                                  </div>
                                  ${
                                    usage || budget.monthly_usd_limit
                                      ? html`<div style="font-size: 0.9em;">
                                          <!-- Tokens lead the cost here too. -->
                                          ${
                                            usage
                                              ? html`<token-figures
                                                    .usage=${
                                                      usage.token_usage ?? null
                                                    }
                                                  ></token-figures
                                                  ><span
                                                    style="color: var(--console-meta-color);"
                                                  >
                                                    ·
                                                  </span>`
                                              : ''
                                          }
                                          ${
                                            figure
                                              ? html`<span
                                                  style="color: var(--sl-color-primary-600); font-weight: 600;"
                                                  >${renderSpend(figure)}${figure.amount === null ? nothing : ' spent'}</span
                                                >`
                                              : ''
                                          }
                                          ${
                                            usage && budget.monthly_usd_limit
                                              ? ' / '
                                              : ''
                                          }
                                          ${
                                            budget.monthly_usd_limit
                                              ? html`<span
                                                  style="color: var(--sl-color-neutral-600);"
                                                  >${html`<span title=${formatUsdExact(budget.monthly_usd_limit)}>${formatUsd(budget.monthly_usd_limit)}</span>`}
                                                  budget</span
                                                >`
                                              : ''
                                          }
                                        </div>`
                                      : ''
                                  }
                                </div>
                              `;
                            }
                          )}
                        </div>
                        <div
                          style="margin-top: var(--sl-spacing-large); padding-top: var(--sl-spacing-large); border-top: 1px solid var(--sl-color-neutral-200); display: flex; flex-direction: column; gap: var(--sl-spacing-small);"
                        >
                          <div class="hero-title" id="available-models-title">
                            Available models
                          </div>
                          <div class="meta-line" id="available-models-status">
                            ${
                              (this.governance.allowed_models || []).length ===
                              0
                                ? this.getConfiguredModelBindings().length > 0
                                  ? html`No explicit allowlist: this agent uses
                                    its configured models (the
                                    ${this.getConfiguredModelBindings().length}
                                    bound at onboarding or picked in the agent)
                                    and nothing else. Check models to replace
                                    that default with an explicit list.`
                                  : html`Every model is currently allowed: this
                                    agent has no configured models yet. Check a
                                    model to restrict this agent to selected
                                    models only.`
                                : html`This agent may only use the checked
                                  models.`
                            }
                          </div>
                          <div
                            style="display: flex; flex-direction: column; gap: var(--sl-spacing-x-small); max-height: 260px; overflow-y: auto;"
                          >
                            ${this.availableModels.map((model: any) => {
                              const alias = this.gatewayAliasForModel(model);
                              // While unrestricted (empty list) every box
                              // renders unchecked; checking one switches to
                              // restricted mode instead of faking "checked
                              // because everything is allowed".
                              const isChecked =
                                allowedModelAliases.includes(alias);
                              return html`
                                <sl-checkbox
                                  data-model-allow-toggle=${alias}
                                  ?checked=${isChecked}
                                  @sl-change=${(e: Event) =>
                                    this.handleAllowedModelToggle(
                                      alias,
                                      (e.target as HTMLInputElement).checked
                                    )}
                                >
                                  ${model.name}
                                  ${
                                    alias !== model.name
                                      ? html`<span
                                          class="meta-line"
                                          style="margin: 0 0 0 var(--sl-spacing-x-small); display: inline;"
                                          >${alias}</span
                                        >`
                                      : nothing
                                  }
                                </sl-checkbox>
                              `;
                            })}
                            ${
                              this.availableModels.length === 0
                                ? html`<div
                                    class="meta-line"
                                    style="margin: 0;"
                                  >
                                    No models configured yet. Add one with the
                                    model list below.
                                  </div>`
                                : nothing
                            }
                          </div>
                          <sl-input
                            label="Allowed models"
                            placeholder="provider/model-name, ..."
                            .value=${this.allowedModelsText}
                            @sl-change=${(e: Event) => {
                              this.handleAllowedModelsTextChange(
                                (e.target as HTMLInputElement).value
                              );
                            }}
                          ></sl-input>
                          <div
                            id="allowed-models-help"
                            style="font-size: 0.8rem; color: var(--console-meta-color);"
                          >
                            The authoritative comma separated list of gateway
                            aliases behind the checkboxes above, including
                            aliases not offered as checkboxes. Model names and
                            ids typed here are converted to aliases on save.
                            ${
                              /* Must agree with the status line above: with
                                 bindings, an empty list keeps the agent on
                                 its configured models (#2589). */
                              this.getConfiguredModelBindings().length > 0
                                ? 'Leave empty to keep the default above: only the configured models.'
                                : 'Leave empty to allow every model.'
                            }
                          </div>
                        </div>
                      </div>
                    </sl-card>
                    <div style="margin-top: var(--sl-spacing-large);">
                      <div
                        class="hero-title"
                        style="margin-bottom: var(--sl-spacing-small);"
                      >
                        Expensive tool definitions
                      </div>
                      <tool-cost-flags-panel></tool-cost-flags-panel>
                    </div>
                  `
                : nothing
            }
            ${this.activeTab === 'vnc' ? this.renderVNCTab() : nothing}
            ${
              this.activeTab === 'desktop' && this.desktopEndpoints.length > 0
                ? this.renderDesktopTab()
                : nothing
            }
            ${this.activeTab === 'ssh' ? this.renderSSHTab() : nothing}
            ${
              this.activeTab === 'dashboard'
                ? this.renderDashboardTab()
                : nothing
            }
            ${
              this.activeTab === 'associated-flows'
                ? this.renderFlowsTab()
                : nothing
            }
            ${this.activeTab === 'notes' ? this.renderNotesTab() : nothing}
            ${this.extensionsOpened ? this.renderExtensions() : nothing}
            ${
              this.credentialsOpened
                ? html`<section
                    data-credentials-tab
                    ?hidden=${this.activeTab !== 'credentials'}
                  >
                    ${
                      this.agent?.is_shared
                        ? nothing
                        : html`<agent-credentials-card
                              .agentId=${this.agent!.id}
                              .lifecycleState=${this.agent!.lifecycle_state}
                            ></agent-credentials-card>
                            ${
                              this.activeTab === 'credentials'
                                ? html`<upstream-connections
                                    .principalId=${this.agent!.id}
                                  ></upstream-connections>`
                                : nothing
                            }`
                    }
                    ${this.renderManualSetup()}
                  </section>`
                : nothing
            }
          `;
        })()}
      </div>

      <!-- Change Owner Dialog -->
      <sl-dialog
        class="owner-dialog"
        label="Change Owner"
        ?open=${this.changeOwnerDialogOpen}
        @sl-after-hide=${(e: Event) => {
          if (e.target === e.currentTarget) {
            this.changeOwnerDialogOpen = false;
          }
        }}
      >
        <sl-select
          label="Select New Owner"
          value=${this.selectedOwnerUserId || ''}
          @sl-change=${(e: any) => {
            this.selectedOwnerUserId = e.target.value;
          }}
          hoist
        >
          ${this.availableUsers.map(
            (u) => html`
              <sl-option value=${u.id}>${u.username} (${u.email})</sl-option>
            `
          )}
        </sl-select>
        <div slot="footer">
          <sl-button
            variant="primary"
            @click=${() => {
              this.saveOwnerAssignment();
              this.changeOwnerDialogOpen = false;
            }}
            >Confirm</sl-button
          >
          <sl-button
            @click=${() => {
              this.changeOwnerDialogOpen = false;
            }}
            >Cancel</sl-button
          >
        </div>
      </sl-dialog>

      ${
        isNewConsole() && currentConsoleSession()?.enabled
          ? nothing
          : html`
              <!-- Update Budgets Dialog -->
              <sl-dialog
                class="budgets-dialog"
                label="Update Budgets"
                ?open=${this.updateBudgetsDialogOpen}
                @sl-after-hide=${(e: Event) => {
                  if (e.target === e.currentTarget) {
                    this.updateBudgetsDialogOpen = false;
                  }
                }}
                style="--width: 600px;"
              >
                <budget-policy-editor
                  subjectType="managed_agent"
                  .subjectId=${this.agentId || ''}
                ></budget-policy-editor>
                <div slot="footer">
                  <sl-button
                    @click=${() => {
                      this.updateBudgetsDialogOpen = false;
                    }}
                    >Close</sl-button
                  >
                </div>
              </sl-dialog>
            `
      }
      ${this.renderTagsDialog()}
    `;
  }

  private renderTagsDialog(): TemplateResult {
    return html`
      <sl-dialog
        label="Edit Tags"
        ?open=${this.showTagsDialog}
        @sl-request-close=${(e: CustomEvent) => {
          if (e.detail.source === 'overlay') {
            e.preventDefault();
          } else {
            this.showTagsDialog = false;
          }
        }}
      >
        <div style="margin-bottom: var(--sl-spacing-medium);">
          Enter tags separated by space. Use 'key=value' for key-value pairs, or
          just 'key' for boolean tags.
        </div>
        <sl-input
          aria-label="Agent tags"
          placeholder="e.g. env=prod target=aws db"
          .value=${this.tagsDialogInput}
          @input=${(e: Event) =>
            (this.tagsDialogInput = (e.target as HTMLInputElement).value)}
          @keydown=${(e: KeyboardEvent) => {
            if (e.key === 'Enter') {
              this.submitTagsDialog();
            }
          }}
        ></sl-input>
        <sl-button
          slot="footer"
          variant="default"
          @click=${() => (this.showTagsDialog = false)}
        >
          Cancel
        </sl-button>
        <sl-button
          slot="footer"
          variant="primary"
          @click=${() => this.submitTagsDialog()}
        >
          Save
        </sl-button>
      </sl-dialog>
    `;
  }
}
