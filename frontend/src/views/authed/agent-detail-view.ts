import { memberName, ownerName } from '../../utils/member-name';
import {
  COMBINED_NOTICE,
  GovernanceConflictError,
  mergeGovernance,
  saveGovernanceChange,
  type GovernanceState,
} from '../../utils/governance-change';
import {
  readRouteFacts,
  routeChoiceLabel,
  routesCollide,
  type RouteFacts,
} from '../../utils/approval-route-choice';
import { onLiveReturn } from '../../utils/live-return';
import { pageCrumb } from '../../components/page-crumb';
import { pageFrameStyles } from '../../styles/page-frame';
import { canReviewToolRule } from '../../utils/rule-authority';
import '../../components/builtin-agent-settings';
import '../../components/agent-page-activity';
import { takeAgentPageReturn } from '../../components/agent-page-activity';
import {
  AgentPageReadError,
  invalidateAgentPage,
  forgetAgentCopies,
  beginAgentSessions,
  readAgentCases,
  readAgentFacts,
  readAgentIdentity,
  readAgentTotals,
  readNewestSession,
  type AgentActivity,
} from '../../agent-page-api';
import type { SessionRow } from '../../session-reader-api';
import {
  AGENT_PAGE_TABS,
  AGENT_RANGES,
  agentPagePlace,
  agentRangeLabel,
  agentRangeWindow,
  readAgentRange,
  type AgentPagePanel,
  type AgentPageTab,
  type AgentRangeChoice,
  type AgentRangeKey,
  type AgentSessionFilter,
} from '../../utils/agent-page';
import { pageTitle } from '../../utils/page-title';
import { Router } from '../../router';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import '@shoelace-style/shoelace/dist/components/divider/divider.js';
import { openSessionWindow, sessionCaseHref } from '../../utils/session-window';
import { talkRoutePath } from '../../utils/talk-window';
import '../../components/effective-access-preview';
import {
  consoleSessionReady,
  consoleSessionResolving,
  currentConsoleSession,
} from '../../console-session';
import { isNewConsole } from '../../utils/console-preferences';
import { consoleHref } from '../../console-route-aliases';
import { confirmAgentOffboard } from '../../components/agent-offboard-dialog';
import { confirmAgentRemoval } from '../../components/agent-remove-dialog';
import { claimedBadge } from '../../utils/claimed-identity';
import {
  CLAUDE_PROMPT_CHOICES,
  CLAUDE_PROMPTS_ANCHOR,
  claudePromptChoice,
} from '../../utils/claude-prompts';
import '../../components/approval-readiness';
import { REST_API_PREFIX } from '../../api-path';
import { formatRelativeTime } from '../../utils/date';
import { formatCount, formatCountExact } from '../../utils/count-format';
import { ConsoleStatus } from '../../controllers/console-status';
import { parseUTCDate } from '../../utils/date';
import { formatUsd, formatUsdExact } from '../../utils/money';
import {
  aggregateSpend,
  modelSpendOf,
  modelSpendWords,
  spendWords,
} from '../../utils/agent-spend';
import {
  type AgentAccess,
  readAgentAccess,
  visibleAgent,
  watchAgentAccess,
  forgetAgentSnapshots,
} from './agent-spend';
import { costLabel, type CostLabel } from '../../utils/cost-label';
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
import {
  credentialStatus,
  type AgentCredentialsCard,
} from '../../components/agent-credentials-card';
import type { ManagedAgentCredentialCreateResult } from '../../api';
import type { AgentNotesTab } from '../../components/agent-notes-tab';
import { NOTES_FIRST_PAGE } from '../../components/agent-notes-tab';
import '../../components/talk-button.ts';
import '../../components/time-range-select.ts';
import '../../components/confirm-dialog.ts';
import '../../components/refused-attempts';
import '../../components/agent-manual-setup.ts';
import type { ManualSetupCancelledDetail } from '../../components/agent-manual-setup';
import { confirmDialog } from '../../components/confirm-dialog';
import type { ResourceAction } from '../../components/resource-actions.ts';
import { actionsFor } from '../../actions';
import {
  AGENT_LIFECYCLE_WORDING,
  agentLifecycleReason,
  isAgentStopped,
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
  confirmAgentPrivateServers,
  updateAccountAgent,
  getFlows,
  getUserProfile,
  listOperatorNotesPage,
  listManagedAgentCredentials,
} from '../../api';
import '../../components/owner-consent-control';
import {
  SESSION_CONSENT_LABEL,
  SESSION_CONSENT_OPTIONS,
  SESSION_CONSENT_OWNER_ONLY,
  type SessionStartConsent,
} from '../../utils/owner-consent';
import type {
  AgentToolLimit,
  ManagedAgentDetailResponse,
  ManagedAgentPrivateServers,
  ManagedAgentToolSetup,
  ManagedAgentDevice,
  ManagedAgentModelBindingSummary,
  ManagedAgentServerActivitySummary,
  ManagedAgentSummary,
  ManagedAgentToolActivitySummary,
  ManagedAgentUsageAggregate,
  ManagedAgentUsageByModel,
  RuntimeSessionActivityItem,
  RuntimeSessionSummary,
  ClaudeCodePrompts,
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
  isClaudeRelease,
  newerClaudeRelease,
  gatewayAliasForModel,
} from '../../utils/model-allowlist';
import { hasInAppHistory } from '../../utils/in-app-history';
import {
  getAgentLifecycleLabel,
  getAgentLifecycleVariant,
  getAgentSourceLabel,
  getAgentStatusChip,
  getSystemAgentTags,
  getVisibleAgentTags,
  ORGANIZATION_MANAGED,
  WAITING_FOR_LOCAL_CONFIG,
  WAITING_FOR_LOCAL_CONFIG_LABEL,
} from '../../utils/agent-display';
import { consoleDialogStyles } from '../../styles/console-dialog';
import { preloadExtension } from '../../components/capability-extension';
import '../../components/desktop-view';
import '../../components/desktop-enable';
import '../../components/extension-inventory';
import '../../components/extension-context';
import {
  canResumeSetup,
  connectSnippets,
  gatewayExample,
  setupUrl,
} from '../../utils/agent-setup';
import { flagsToolCosts } from '../../capabilities';
import { hasPermission, type UserPermissions } from '../../permissions';
import {
  AgentAccessError,
  previewAgentOwner,
  readSavedAgentAccess,
  type AgentAccessComparison,
} from '../../services/agent-access';
import { outcomeLabel } from '../../components/what-this-allows';
import { keyed } from 'lit/directives/keyed.js';
import { ApiError } from '../../api';
import '../../components/agent-key-compare';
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
const PANEL_TITLES: Record<AgentPagePanel, string> = {
  notes: 'Notes',
  desktop: 'Desktop',
  ssh: 'Command terminal (SSH)',
  vnc: 'Graphical UI (VNC)',
  dashboard: 'Agent web UI',
  'associated-flows': 'Associated flows',
};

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
    if (withheld) {
      ++this.newestGeneration;
      this.newestSession = null;
      this.newestLoaded = false;
      currentConsoleSession()?.cache.invalidate(
        'agent-sessions',
        'agent-newest-session'
      );
    }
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
      forgetAgentCopies('agent-totals');
      this.clearSpend();
    }
    this.access = access;
  }

  /** Machines the agent is reported on; empty when unknown. */
  @state()
  private devices: ManagedAgentDevice[] = [];

  /** The address of a tools-only agent; null for every other agent. */
  @state()
  private toolSetup: ManagedAgentToolSetup | null = null;
  @state() private privateServers: ManagedAgentPrivateServers | null = null;
  @state() private confirmingPrivate = false;
  @state() private privateServersError = '';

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
  @state() private primaryAdmin = false;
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
  /**
   * New console: the owner change compared with saved access before it is
   * saved. Discarded on cancel; nothing is written until Confirm.
   */
  @state() private ownerReview: {
    owner: string;
    loading: boolean;
    revision: string;
    rows: AgentAccessComparison[];
    error: string;
    /** The comparison itself is not permitted: say so, keep the old save. */
    unavailable: boolean;
    /** Why the last Confirm did not save; the dialog stays open. */
    saveError?: string;
  } | null = null;
  private ownerReviewRead?: AbortController;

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
    claude_code_prompts: null,
  };

  /**
   * Account-wide native tool-approval default this agent inherits when its
   * own setting is null. Loaded best-effort; null means unknown.
   */
  @state()
  private accountNativeApprovalDefault: 'enforce' | 'off' | null = null;

  /** Account default for Claude Code's own prompts; unset means ask. */
  @state()
  private accountClaudeCodePrompts: ClaudeCodePrompts | null = null;
  private linkedSettingShown: string | null = null;

  @state()
  private allowedModelsText = '';

  /**
   * Last server-confirmed governance config; model-editor saves roll back to
   * this on failure so toggles never show unpersisted selections.
   */
  private confirmedGovernance: GovernanceState | null = null;
  /** The newest settings this page sent, stored or still on their way. */
  private submittedGovernance: SubjectGovernanceConfig | null = null;

  /** Serializes available-model saves so rapid toggles cannot race. */
  private governanceSaveChain: Promise<void> = Promise.resolve();

  @state()
  private modelBudgetsText = '{}';

  @state()
  private scopedToolRules: ScopedToolRules = {};

  @state()
  private toolEnabledOverrides: Record<string, boolean> = {};

  @state()
  private toolCatalog: GovernanceToolDefinition[] = [];
  /** What the agent's tool sets leave it. Shown in the new console only. */
  @state() private toolLimit: AgentToolLimit | null = null;
  @state() private toolLimitUnknown = false;

  @state()
  private approvalWorkflows: any[] = [];
  /** Who each route asks; read only when two routes share a name. */
  @state() private routeFacts: ReadonlyMap<string, RouteFacts> = new Map();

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

      /* Each choice explains itself on its own line below its name. */
      .claude-prompts sl-option::part(base) {
        flex-wrap: wrap;
      }
      .claude-prompts sl-option::part(label) {
        flex: 1 1 calc(100% - 3em);
      }
      .claude-prompts sl-option::part(suffix) {
        display: block;
        flex: 0 0 100%;
        min-width: 0;
        padding-inline-start: 1.75rem;
        white-space: normal;
      }
      .claude-prompts sl-option [slot='suffix'] {
        display: block;
        margin: 0;
        /* Inherits the option's colour, so it stays readable when marked. */
        font-size: var(--console-text-meta, 13px);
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
      .private-servers {
        display: flex;
        flex: 1 1 20em;
        flex-wrap: wrap;
        align-items: center;
        gap: 8px var(--sl-spacing-medium);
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

      .ap-tool-limit {
        margin: 0 0 var(--sl-spacing-medium);
        font-size: var(--console-text-body);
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
      .setup-snippet {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
      }
      [data-tool-check] {
        margin-inline-start: var(--sl-spacing-small);
      }
      .setup-snippet h4 {
        margin: 0;
        font-size: inherit;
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
    // New console agent page (ap-*): header, six facts, five tabs, cards.
    css`
      .ap-page {
        color: var(--console-body-color);
      }
      .ap-page > .page-top {
        margin-bottom: var(--sl-spacing-medium);
      }
      .ap-page a {
        color: var(--console-link-color);
        text-decoration: none;
      }
      .ap-page a:hover {
        text-decoration: underline;
      }
      .ap-page a:focus-visible,
      .ap-page button:focus-visible,
      .ap-page select:focus-visible {
        outline: var(--sl-focus-ring);
        outline-offset: var(--sl-focus-ring-offset);
      }
      .ap-head-facts a,
      .ap-head-facts span {
        white-space: nowrap;
      }
      .ap-hold {
        visibility: hidden;
      }
      .ap-wait {
        width: 9rem;
        height: var(--page-control);
      }
      .ap-problem {
        color: var(--sl-color-warning-700);
        font-weight: 600;
      }
      .ap-range {
        display: inline-flex;
        flex-wrap: wrap;
        gap: 8px;
        align-items: center;
      }
      .ap-custom {
        display: inline-flex;
        gap: 6px;
        align-items: center;
      }
      .ap-custom input,
      .ap-button {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        gap: 8px;
        min-height: var(--page-control);
        padding: 0 12px;
        border-radius: var(--sl-border-radius-medium);
        border: 1px solid var(--console-button-border);
        background: var(--console-button-face);
        color: var(--console-body-color) !important;
        font: inherit;
        font-size: var(--console-text-body);
        cursor: pointer;
        white-space: nowrap;
        text-decoration: none !important;
        transition: background-color var(--sl-transition-fast);
      }
      .ap-button:hover {
        background: var(--console-button-face-hover);
        border-color: var(--console-button-border-hover);
      }
      .ap-button:active {
        transform: translateY(1px);
      }
      .ap-button[disabled] {
        opacity: 0.5;
        cursor: not-allowed;
      }
      .ap-primary {
        background: var(--sl-color-primary-600);
        border-color: var(--sl-color-primary-600);
        color: var(--sl-color-neutral-0) !important;
      }
      .ap-primary:hover {
        background: var(--sl-color-primary-500);
        border-color: var(--sl-color-primary-500);
      }
      .ap-link-button {
        border: 0;
        padding: 0;
        background: none;
        color: var(--console-link-color);
        font: inherit;
        cursor: pointer;
      }
      .ap-notice {
        margin: 0 0 16px;
        padding: 10px 14px;
        border-radius: var(--console-card-radius);
        background: var(--console-surface-raised);
      }
      .ap-stale {
        margin: 8px 0 0;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .ap-facts {
        background: var(--console-surface);
        border: var(--console-card-border);
        box-shadow: var(--console-card-shadow);
        border-radius: var(--console-card-radius);
        padding: 16px 18px;
        margin-bottom: 20px;
      }
      .ap-facts dl {
        display: grid;
        grid-template-columns: repeat(6, minmax(0, 1fr));
        gap: 12px 16px;
        margin: 0;
      }
      .ap-fact dt {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        margin-bottom: 4px;
      }
      .ap-fact dd {
        margin: 0;
        font-size: var(--console-text-card-title);
        font-weight: 600;
        font-variant-numeric: tabular-nums;
      }
      .ap-fact small {
        display: block;
        font-size: var(--console-text-meta);
        font-weight: 400;
        color: var(--console-meta-color);
      }
      .ap-fact sl-skeleton {
        width: 4rem;
      }
      /* The price arrives after the rest and may bring two lines about a
         subscription. Their room is held, so nothing below moves. */
      .ap-fact.cost {
        min-height: calc(
          (var(--console-text-meta) * 3 + var(--console-text-card-title)) *
            1.25 + 4px
        );
      }
      @media (max-width: 1099px) {
        .ap-facts dl {
          grid-template-columns: repeat(7, minmax(0, 1fr));
        }
        .ap-fact.cost {
          grid-column: span 2;
        }
      }
      .ap-count {
        color: var(--console-meta-color);
        font-weight: 400;
      }
      .owner-dialog .ap-meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .ap-owner-compare {
        list-style: none;
        margin: var(--sl-spacing-small) 0 0;
        padding: 0;
      }
      .ap-owner-compare li {
        display: flex;
        flex-wrap: wrap;
        justify-content: space-between;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
        padding-block: var(--sl-spacing-x-small);
        border-bottom: 1px solid var(--console-hairline);
        overflow-wrap: anywhere;
      }
      .ap-panel-head {
        display: flex;
        align-items: baseline;
        justify-content: space-between;
        gap: 12px;
        margin-bottom: 12px;
      }
      .ap-panel-head h2,
      .ap-card h2 {
        font-size: var(--console-text-card-title);
        font-weight: 600;
        margin: 0;
      }
      .ap-card {
        background: var(--console-surface);
        border: var(--console-card-border);
        box-shadow: var(--console-card-shadow);
        border-radius: var(--console-card-radius);
        margin-bottom: 16px;
        overflow: hidden;
      }
      .ap-pad {
        padding: 16px 18px;
      }
      .ap-pad > h2 {
        margin-bottom: 8px;
      }
      .ap-card-head {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 12px;
        flex-wrap: wrap;
        padding: 14px 18px;
        border-bottom: 1px solid var(--console-hairline);
      }
      .ap-card-tools {
        display: flex;
        align-items: center;
        gap: 12px;
      }
      .ap-list {
        list-style: none;
        margin: 0;
        padding: 0;
      }
      .ap-row {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 16px;
        padding: 12px 18px;
        border-bottom: 1px solid var(--console-hairline);
        min-height: 3.5rem;
        box-sizing: border-box;
      }
      .ap-row:last-child {
        border-bottom: 0;
      }
      .ap-row-main {
        min-width: 0;
        display: flex;
        flex-direction: column;
        gap: 4px;
      }
      .ap-row-title {
        font-size: var(--console-text-body);
        overflow-wrap: anywhere;
      }
      .ap-row-meta {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .ap-row-side {
        display: flex;
        align-items: center;
        gap: 12px;
        flex-shrink: 0;
      }
      .ap-window {
        display: inline-flex;
        align-items: center;
        min-height: 2.25rem;
        padding: 0 12px;
        border-radius: var(--sl-border-radius-medium);
        border: 1px solid var(--console-button-border);
        background: var(--console-button-face);
        color: var(--console-body-color) !important;
        font-size: var(--console-text-meta);
        white-space: nowrap;
        text-decoration: none !important;
      }
      .ap-window:hover {
        background: var(--console-button-face-hover);
      }
      .ap-empty {
        padding: 16px 18px;
        color: var(--console-meta-color);
        font-size: var(--console-text-body);
      }
      .ap-danger::part(label) {
        color: var(--sl-color-danger-600);
      }
      @media (max-width: 1099px) {
      }
      @media (max-width: 767px) {
        .ap-facts dl {
          grid-template-columns: repeat(3, minmax(0, 1fr));
        }
        /* The facts take two lines here; the placeholder holds both. */
        .ap-page .page-head .page-state {
          min-height: 40px;
        }
        /* Range, access and tags, then More: three lines of controls. The
           middle one comes last, so its place is held. */
        .page-head .page-actions.with-access {
          min-height: 135px;
          align-content: flex-start;
        }
        .ap-row,
        .ap-card-head {
          padding-left: 14px;
          padding-right: 14px;
        }
        .ap-row[data-testid='agent-case'],
        .ap-row[data-testid='agent-session'] {
          flex-direction: column;
          align-items: stretch;
          gap: 8px;
        }
        .ap-row[data-testid='agent-case'] .ap-row-side,
        .ap-row[data-testid='agent-session'] .ap-row-side {
          justify-content: flex-start;
        }
      }
      @media (prefers-reduced-motion: reduce) {
        .ap-button {
          transition: none;
        }
        .ap-button:active {
          transform: none;
        }
      }
    `,
    pageFrameStyles,
  ];

  @state()
  private changeOwnerDialogOpen = false;

  @state()
  private updateBudgetsDialogOpen = false;

  @state()
  private budgetsDialogJson = '{}';

  @state() private selectedSessionId: string | null = null;

  @state() private builtinTab = 'activity';

  // New console page state. The classic `activeTab` still decides which
  // shared body renders; the five tabs and More panels are derived from it.
  @state() private pageIdentity = false;
  @state() private pageRange: AgentRangeChoice = { key: 'last-30' };
  @state() private pageCustomDraft: { from: string; to: string } | null = null;
  @state() private pageStatus: AgentSessionFilter = '';
  @state() private pageActivity: AgentActivity | null = null;
  @state() private pageActivityLoading = false;
  @state() private pageActivityError = '';
  /** The counts of the range, read beside the cases. */
  @state() private pageFacts: AgentActivity | null = null;
  @state() private pageFactsError = '';
  @state() private newestSession: SessionRow | null = null;
  @state() private newestLoaded = false;
  @state() private headerRules: number | null = null;
  @state() private headerConnections: number | null = null;
  /** The two counts are still to come. Their place in the line is held. */
  @state() private headerPending = true;
  @state() private pageNotice = '';
  private pageGeneration = 0;
  private pageActivityController: AbortController | null = null;
  @state() private assignmentTarget = '';
  @state() private assignmentStatus: 'checking' | 'ready' | 'unavailable' =
    'checking';
  private newestGeneration = 0;
  /** Cost came from the address before the permissions did. */
  private costUnchecked = false;
  private pagePermission(name: string): boolean {
    const session = currentConsoleSession();
    return (
      !!session?.enabled &&
      !session.cache.disposed &&
      hasPermission(session.permissions, name)
    );
  }

  private get pageTabs(): typeof AGENT_PAGE_TABS {
    return AGENT_PAGE_TABS.filter(
      (tab) => tab.id !== 'cost' || this.pagePermission('view_cost')
    );
  }

  private pendingReturnFocus: string | null = null;

  /** Spend for this agent over the period this page shows. */
  private spendHref(): string {
    const { key } = this.pageRange;
    const window = agentRangeWindow(this.pageRange);
    return (
      '/console/spend?' +
      new URLSearchParams({
        agent: this.agentId,
        ...(key === 'custom' && window.end
          ? { start_date: window.start, end_date: window.end }
          : { range: key }),
      })
    );
  }

  onBeforeEnter(location: { params: { agentId?: string }; search?: string }) {
    const nextAgentId = location.params.agentId ?? '';
    const changed = this.agentId !== nextAgentId;
    this.agentId = nextAgentId;

    // Honor a ?tab= deep-link (e.g. optimization "Scope tools" links here with
    // ?tab=tools to land directly on the Tools & Governance tab).
    const params = new URLSearchParams(
      location.search ?? window.location.search
    );
    this.assignmentTarget = params.get('assign') || '';
    if (isNewConsole() && nextAgentId !== 'preloop_agent') {
      // The new page has no second session viewer: an old session-selected
      // link opens that session in Live, replacing this address.
      const session = params.get('session');
      if (
        session &&
        this.pagePermission('view_runtime_sessions') &&
        /^[A-Za-z0-9_.:-]{1,200}$/.test(session)
      ) {
        const target = sessionCaseHref(session, { mode: 'live' });
        window.history.replaceState(window.history.state, '', target);
        window.dispatchEvent(new PopStateEvent('popstate'));
        return;
      }
      const place = agentPagePlace(params.get('tab'));
      // On a reload this runs before the permissions are known. Keep the tab
      // the address names; `willUpdate` drops Cost if they rule it out.
      this.costUnchecked = place.tab === 'cost';
      this.activeTab = place.classic;
      this.pageIdentity = false;
      this.pageRange = readAgentRange(params.toString());
      const status = params.get('status');
      this.pageStatus =
        status === 'live' || status === 'idle' || status === 'ended'
          ? status
          : '';
      this.selectedSessionId = null;
      if (this.initialized && changed) this.resetForAgent();
      return;
    }
    this.selectedSessionId = params.get('session');
    const requestedTab =
      isNewConsole() &&
      nextAgentId !== 'preloop_agent' &&
      params.get('tab') === 'access'
        ? 'tools'
        : params.get('tab');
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

    if (this.initialized && changed) this.resetForAgent();
  }

  /** Forget the previous agent and read the next one. */
  private resetForAgent(): void {
    {
      ++this.pageGeneration;
      this.pageActivity = this.pageFacts = null;
      this.pageActivityError = this.pageFactsError = '';
      this.newestSession = null;
      this.newestLoaded = false;
      this.headerRules = null;
      this.headerConnections = null;
      this.headerPending = true;
      this.pageNotice = '';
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
    if (this.costUnchecked && currentConsoleSession()) {
      this.costUnchecked = false;
      if (this.activeTab === 'models' && !this.pagePermission('view_cost'))
        this.activeTab = 'sessions';
    }
    // Mount each inventory on first use and retain it between tab switches.
    // This also preserves one-time keys and an in-progress setup on this page.
    if (this.activeTab === 'extensions') this.extensionsOpened = true;
    if (this.activeTab === 'credentials') this.credentialsOpened = true;
  }

  /** The header will hold access and tags, which take a line on a phone. */
  @state() private accessControls = false;

  connectedCallback(): void {
    super.connectedCallback();
    if (isNewConsole())
      void preloadExtension('resource-access').then(
        (has) => (this.accessControls = has)
      );
    const retire = (): void => {
      ++this.pageGeneration;
      ++this.newestGeneration;
      ++this.detailLoadGeneration;
      ++this.spendGeneration;
      this.pageActivityController?.abort();
      this.clearSpend();
      this.pageActivity = this.pageFacts = null;
      this.aggregate = null;
      this.newestSession = null;
      this.headerConnections = this.headerRules = null;
      this.pendingReturnFocus = null;
      // Per-model spend was read under the old access: drop it and any
      // reply still in flight, and read it again if allowed.
      ++this.sectionGeneration;
      this.usageByModel = [];
      this.modelCostWithheld = false;
      this.loadedSections.delete('usage_by_model');
      this.requestUpdate();
    };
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
    }, retire);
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
    if (isNewConsole() && this.agentId !== 'preloop_agent') {
      if (this.agent && this.agent.id === this.agentId)
        document.title = pageTitle(this.agent.display_name);
      if (changed.has('agent') && this.agent && !changed.get('agent'))
        this.restoreReturnFocus();
      // Tell the frame the title exists so a keyboard entry or a cold load
      // can land on it. The frame leaves a row or composer already focused.
      const heading = this.renderRoot.querySelector('h1[data-agent-heading]');
      if (heading && heading !== this.announcedHeading) {
        this.announcedHeading = heading;
        this.dispatchEvent(
          new CustomEvent('console-view-heading-ready', {
            bubbles: true,
            composed: true,
          })
        );
      }
    }
    if (
      changed.has('activeTab') &&
      this.agentId &&
      this.isConnected &&
      (this.activeTab === 'tools' || this.activeTab === 'models')
    ) {
      void this.ensureEditorContext();
    }
    this.showLinkedSetting();
  }

  /** A link from one of Claude Code's prompts lands on its setting, once. */
  private showLinkedSetting(): void {
    if (location.hash !== `#${CLAUDE_PROMPTS_ANCHOR}`) return;
    if (this.linkedSettingShown === this.agentId || !this.editorContextReady)
      return;
    const control = this.renderRoot.querySelector<HTMLElement>(
      '#agent-claude-code-prompts'
    );
    if (!control) return;
    this.linkedSettingShown = this.agentId;
    requestAnimationFrame(() => {
      control.scrollIntoView({ block: 'center' });
      control.focus({ preventScroll: true });
    });
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.pageActivityController?.abort();
    ++this.pageGeneration;
    ++this.newestGeneration;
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
      onLiveReturn(() => this.scheduleRefresh()),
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
            ? isNewConsole()
              ? this.refreshPageSessions()
              : this.loadSessions({ refresh: true })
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
      this.modelCostWithheld = false;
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

    this.assignmentStatus = 'checking';
    // Identity, sessions and spend have independent critical paths.
    void this.loadActiveTabData(isSoftRefresh);
    const access = readAgentAccess();
    const read = this.readIdentity();
    // A return paints the kept identity at once. The live answer replaces it.
    const kept = !isSoftRefresh && !this.agent ? read.hit?.value : undefined;
    if (kept) {
      this.agent = kept.agent;
      this.devices = kept.devices ?? [];
      this.toolSetup = kept.tool_setup ?? null;
      this.privateServers = kept.private_servers ?? null;
      this.selectedOwnerUserId = kept.agent.owner_user_id ?? '';
      this.editableDisplayName = kept.agent.display_name;
      this.loading = false;
    }
    const identity = read.refresh;
    void this.loadSpend();
    if (isNewConsole()) {
      if (isSoftRefresh) {
        void this.refreshPageSessions();
        void this.loadHeaderFacts();
      } else void this.openPage(identity, generation);
    }
    try {
      await Promise.all([
        identity.then(async (detail) => {
          const verified = await access;
          if (generation !== this.detailLoadGeneration) return;
          if (detail.agent.id !== this.agentId)
            throw Error('Agent unavailable.');
          this.assignmentStatus = 'ready';
          this.checkAccess(detail, verified);
          this.agent = visibleAgent(detail.agent, !this.spendWithheld);
          this.devices = detail.devices ?? [];
          this.toolSetup = detail.tool_setup ?? null;
          this.privateServers = detail.private_servers ?? null;
          this.selectedOwnerUserId = detail.agent.owner_user_id ?? '';
          // Keep a name the person began to edit on the kept copy.
          if (
            !isSoftRefresh &&
            (!kept || this.editableDisplayName === kept.agent.display_name)
          )
            this.editableDisplayName = detail.agent.display_name;
          this.loading = false;
        }),
        // Only the Change owner dialog of the new page needs the people.
        (isSoftRefresh || isNewConsole()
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
      this.assignmentStatus = 'unavailable';
      // A copy the server no longer confirms does not stay on screen.
      forgetAgentCopies('agent-identity', 'agent-totals');
      if (kept) this.agent = null;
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

  /** Only the new page keeps copies. A withheld price is never kept. */
  private readIdentity(): ReturnType<typeof readAgentIdentity> {
    if (!isNewConsole())
      return {
        refresh: getAccountAgent(this.agentId, {
          include: [],
          lightweight: true,
        }),
      };
    const spend = this.pagePermission('view_cost');
    return readAgentIdentity(this.agentId, (detail) => ({
      ...detail,
      agent: visibleAgent(detail.agent, spend),
    }));
  }

  /** `start_date` of the spend range picked on the summary strip. */
  private rangeStartDate(): string | undefined {
    if (isNewConsole()) return agentRangeWindow(this.pageRange).start;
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
  private spendController?: AbortController;

  private async loadSpend(): Promise<void> {
    const generation = ++this.spendGeneration;
    // A read under way may be older than what made this one necessary.
    this.spendController?.abort();
    const controller = (this.spendController = new AbortController());
    if (isNewConsole() && !this.pagePermission('view_cost')) {
      this.aggregate = null;
      this.spendLoading = false;
      return;
    }
    const agentId = this.agentId;
    this.spendLoading = true;
    this.spendError = null;
    const access = readAgentAccess();
    try {
      let read: ReturnType<typeof readAgentTotals>;
      if (isNewConsole()) {
        read = readAgentTotals(
          agentId,
          agentRangeWindow(this.pageRange),
          (detail) =>
            detail.agent?.cost_withheld || detail.agent?.is_shared
              ? { ...detail, aggregate: null }
              : detail,
          controller.signal
        );
        if (read.hit && !this.spendWithheld)
          this.aggregate = read.hit.value.aggregate;
      } else {
        read = {
          refresh: getAccountAgent(agentId, {
            lightweight: true,
            include: ['aggregate'],
            start_date: this.rangeStartDate(),
          }),
        };
      }
      const detail = await read.refresh;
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
    // The new page lists five sessions through its own read; it never pages
    // the classic session history behind a viewer.
    if (
      isNewConsole() &&
      (this.activeTab === 'sessions' ||
        (this.activeTab === 'models' && !this.pagePermission('view_cost')))
    )
      return Promise.resolve();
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

  /** The server withheld cost from the last per-model read. */
  @state() private modelCostWithheld = false;

  /**
   * The profile's permissions, read for a classic page with no live console
   * session; `undefined` until the profile has been read.
   */
  @state() private profilePermissions: UserPermissions | undefined = undefined;

  /**
   * A permission for a classic page: the live session's when one exists, the
   * profile's otherwise, and no while either is still unknown. A server
   * without roles (null permissions) allows everything, as before.
   */
  private classicPermission(name: string): boolean {
    const session = currentConsoleSession();
    if (session) return hasPermission(session.permissions, name);
    if (consoleSessionResolving() || this.profilePermissions === undefined)
      return false;
    return hasPermission(this.profilePermissions, name);
  }

  /**
   * Whether the Models tab may show spend: the reader's live `view_cost`
   * (session in the new console; session or profile in the classic one), and
   * in both modes no withheld mark from the server. A positive amount the
   * server sent without a withheld mark is still not shown to a reader who
   * lacks `view_cost`.
   */
  private modelCostVisible(): boolean {
    if (
      this.spendWithheld ||
      this.modelCostWithheld ||
      this.agent?.cost_withheld === true
    )
      return false;
    return isNewConsole()
      ? this.pagePermission('view_cost')
      : this.classicPermission('view_cost');
  }

  /**
   * A classic page that has not read the profile yet does not know whether
   * spend is hidden, so it says nothing either way until it does.
   */
  private modelCostAccessUnknown(): boolean {
    return (
      !isNewConsole() &&
      !currentConsoleSession() &&
      this.profilePermissions === undefined
    );
  }

  /** Whether the reader may manage budgets, in either console. */
  private budgetManager(): boolean {
    return isNewConsole()
      ? hasPermission(currentConsoleSession()?.permissions, 'manage_budgets')
      : this.classicPermission('manage_budgets');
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
            refresh
              ? getAgentGovernance(agentId)
              : this.takeGovernance(agentId),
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
        this.toolLimit = isNewConsole()
          ? (governance.tool_limit ?? null)
          : null;
        this.toolLimitUnknown =
          isNewConsole() && !!governance.tool_limit_unknown;
        this.governance = governance.config;
        this.confirmedGovernance = governance;
        this.submittedGovernance = governance.config;
        this.accountNativeApprovalDefault =
          defaults?.defaults.native_tool_approvals ?? null;
        this.accountClaudeCodePrompts =
          defaults?.defaults.claude_code_prompts ?? null;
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
        void this.loadRouteFacts();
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
    if (this.agent.onboarding_state === 'organization_managed')
      return ORGANIZATION_MANAGED.label;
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
    if (this.agent.onboarding_state === 'organization_managed')
      return ORGANIZATION_MANAGED.tooltip;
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
    if (this.agent.live_validation_status === 'usage_pending')
      return 'Gateway responded, usage unverified';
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
    const requests = aggregate?.total_requests;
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
          <span class="strip-value"
            >${aggregate ? this.renderAggregateSpend(aggregate) : '—'}</span
          >
          ${this.renderWithoutSubscriptions(aggregate)}
          <span
            class="strip-requests"
            title=${requests != null ? `${formatCountExact(requests)} request${requests === 1 ? '' : 's'}` : 'Usage unavailable'}
            >${requests != null ? formatCount(requests) : '—'}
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
   * Subscription requests are not billed one by one, so the strip also says
   * what they would have cost at list price. Nothing for an agent with none.
   */
  /** The strip's spend: a lower bound or "Unpriced", never a false zero. */
  private renderAggregateSpend(aggregate: ManagedAgentUsageAggregate) {
    const words = this.spendLabel(aggregate);
    return html`<span data-testid="agent-spend" title=${words.title}
      >${words.text}</span
    >`;
  }

  /** Billed, covered by a subscription, or without a price. */
  private spendLabel(aggregate: ManagedAgentUsageAggregate): CostLabel {
    return costLabel({
      amount: aggregate.estimated_cost,
      requests: aggregate.total_requests,
      unpriced: aggregate.unpriced_requests,
      covered: this.spendWithheld ? undefined : aggregate.subscription_usage,
    });
  }

  private renderWithoutSubscriptions(
    aggregate: ManagedAgentUsageAggregate | null
  ): TemplateResult | typeof nothing {
    if (!aggregate?.subscription_usage?.request_count || this.spendWithheld)
      return nothing;
    const { note, title } = this.spendLabel(aggregate);
    if (!note) return nothing;
    return html`<span
      class="strip-estimate"
      data-testid="agent-without-subscriptions"
      title=${title}
      >${note}</span
    >`;
  }

  /**
   * Who owns the agent, linked to their person page. An agent with no owner
   * says nothing here; the actions menu is where an owner is assigned.
   */
  private renderStripOwner(): TemplateResult | typeof nothing {
    const agent = this.agent;
    if (!agent?.owner_user_id) return nothing;
    const name = ownerName(agent) || 'Unknown user';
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

  private setupSummary(
    agent: ManagedAgentSummary
  ): ManagedAgentSummary & { tools_connected: boolean } {
    // The lightweight header omits usage. Reuse the separately loaded
    // aggregate or a live call as evidence for SDK agents.
    return {
      ...agent,
      total_requests: Math.max(
        agent.total_requests || 0,
        this.aggregate?.total_requests ?? 0,
        this.liveActivity.modelCalls
      ),
      tools_connected: !!(
        this.toolSetup &&
        (this.toolSetup.last_used_at || this.liveActivity.toolCalls)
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
      if (this.toolSetup) return this.renderToolSetup(agent, this.toolSetup);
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
      ${this.renderOnboardResume(agent, readOnly)} ${panel}
    </section>`;
  }

  /**
   * A tools-only agent has no model to call: it needs the address of its tools
   * and a client that reads its key, the same two things Add agent showed.
   */
  private renderToolSetup(
    agent: ManagedAgentSummary,
    setup: ManagedAgentToolSetup
  ): TemplateResult | typeof nothing {
    if (!this.canManageAgents || agent.is_shared || agent.read_only)
      return nothing;
    if (!setup.endpoint)
      return html`<section class="manual-setup" data-tool-setup>
        <h3>Connect the agent to its tools</h3>
        <p>
          This agent no longer uses the tools it was created with, or they are
          turned off. Check its tools on this page before connecting it.
        </p>
      </section>`;
    const url = window.location.origin + setup.endpoint;
    const snippets = connectSnippets(url);
    const copyable = (id: string, title: string, text: string) =>
      html`<div class="setup-snippet">
          <h4>${title}</h4>
          <sl-copy-button
            .value=${text}
            copy-label=${'Copy ' + id}
          ></sl-copy-button>
        </div>
        <pre data-tool-snippet=${id} tabindex="0">${text}</pre>`;
    return html`<section class="manual-setup" data-tool-setup>
      <h3>Connect the agent to its tools</h3>
      <p role="status" data-tool-state>
        ${
          this.liveActivity.toolCalls
            ? 'Connected. A tool call arrived.'
            : setup.last_used_at
              ? `Connected. The key was used ${this.formatDateTime(setup.last_used_at)}.`
              : 'Waiting for the first tool call.'
        }
      </p>
      ${copyable('endpoint', 'Tool endpoint', url)}
      ${copyable('client', 'MCP client', snippets.client)}
      ${copyable('check', 'Terminal check', snippets.terminal)}
      <p>
        The snippets read the key from PRELOOP_API_KEY. The key was shown once.
        If you lost it, create a replacement above and revoke the old key.
      </p>
      <sl-button @click=${() => this.loadData(true)}>Check again</sl-button>
      ${
        setup.operation_id
          ? html`<a
              data-tool-check
              href=${consoleHref(
                '/console/agents?dialog=add&operation=' +
                  encodeURIComponent(setup.operation_id)
              )}
              >Open the setup check</a
            >`
          : nothing
      }
    </section>`;
  }

  /**
   * New console: a CLI agent still waiting for its settings resumes in Onboard
   * agents. Only the agent id goes in the address; the key stays in memory.
   *
   * @param agent - The agent shown on this page.
   * @param readOnly - Whether this person sees the agent read-only.
   * @returns The link, or nothing when the agent or person is not eligible.
   */
  private renderOnboardResume(
    agent: { id: string; onboarding_state?: string | null },
    readOnly: boolean
  ): TemplateResult | typeof nothing {
    if (
      !isNewConsole() ||
      !currentConsoleSession()?.enabled ||
      readOnly ||
      !this.canManageAgents ||
      agent.onboarding_state !== WAITING_FOR_LOCAL_CONFIG
    )
      return nothing;
    const params = new URLSearchParams({
      dialog: 'onboard',
      source: 'cli',
      step: '2',
      agent: agent.id,
    });
    return html`<p>
      <a data-onboard-resume href=${'/console/agents?' + params.toString()}
        >Continue in Onboard agents</a
      >
    </p>`;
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
    this.profilePermissions = profile ? (profile.permissions ?? null) : [];
    this.canControlDesktop = canTakeDesktopControl(profile);
    this.primaryAdmin = !!(profile?.is_account_owner || profile?.is_superuser);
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
        // A call with tokens and no price is not a free call.
        unpriced_requests:
          // An explicit null; a payload masked for a reader without
          // view_cost has no figure at all and is not counted.
          'estimated_cost' in payload &&
          payload.estimated_cost === null &&
          Number(payload.total_tokens ?? 0) > 0 &&
          payload.cost_source !== 'subscription' &&
          typeof this.aggregate.unpriced_requests === 'number'
            ? this.aggregate.unpriced_requests + 1
            : !priced &&
                'estimated_cost' in payload &&
                payload.cost_source !== 'subscription' &&
                (payload.estimated_cost !== null ||
                  Number(payload.total_tokens ?? 0) > 0)
              ? null
              : this.aggregate.unpriced_requests,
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

  /**
   * New console: a session permission change waits for Save, checked against
   * the saved access revision. Cancel discards it without a write.
   */
  @state() private consentReview: {
    value: SessionStartConsent;
    loading: boolean;
    revision: string;
    error: string;
    /** The revision cannot be read here: save as before, without it. */
    unavailable: boolean;
  } | null = null;
  private consentReviewRead?: AbortController;
  /** Bumped on cancel so the select shows the saved value again. */
  @state() private consentResets = 0;

  private discardConsentReview(): void {
    this.consentReviewRead?.abort();
    this.consentReviewRead = undefined;
    this.consentReview = null;
    this.consentResets++;
  }

  private async reviewSessionConsent(
    value: SessionStartConsent,
    error = ''
  ): Promise<void> {
    if (!this.agentId) return;
    this.consentReviewRead?.abort();
    const read = new AbortController();
    this.consentReviewRead = read;
    const agentId = this.agentId;
    this.sessionConsentError = '';
    this.consentReview = {
      value,
      loading: true,
      revision: '',
      error,
      unavailable: false,
    };
    try {
      const saved = await readSavedAgentAccess(agentId, read.signal);
      if (read.signal.aborted || agentId !== this.agentId) return;
      this.consentReview = {
        ...this.consentReview,
        loading: false,
        revision: saved.revision,
      };
    } catch (failure) {
      if (read.signal.aborted || agentId !== this.agentId) return;
      const status = failure instanceof AgentAccessError ? failure.status : 0;
      const unavailable = status === 403 || status === 404;
      this.consentReview = {
        ...this.consentReview,
        loading: false,
        unavailable,
        error: unavailable
          ? error
          : failure instanceof Error
            ? failure.message
            : 'Could not load a reliable preview.',
      };
    }
  }

  private async saveReviewedConsent(): Promise<void> {
    const review = this.consentReview;
    if (!this.agentId || !review || review.loading) return;
    if (!review.revision && !review.unavailable) return;
    this.savingSessionConsent = true;
    try {
      await this.updateAgent({
        others_may_start_sessions: review.value,
        ...(review.revision ? { access_revision: review.revision } : {}),
      });
      this.consentReview = null;
      await this.loadData();
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) {
        // Saved access moved since the review: read it again, keep the edit.
        void this.reviewSessionConsent(
          review.value,
          'Access changed since you reviewed it. Check the change again.'
        );
      } else if (this.consentReview === review) {
        this.consentReview = {
          ...review,
          error:
            error instanceof Error
              ? error.message
              : 'Could not change who may start sessions',
        };
      }
    } finally {
      this.savingSessionConsent = false;
    }
  }

  private async updateAgent(
    changes: Parameters<typeof updateAccountAgent>[1]
  ): Promise<void> {
    const scope = this.access?.scope ?? null;
    await updateAccountAgent(this.agentId, changes);
    forgetAgentSnapshots(scope);
  }

  private async saveSessionConsent(value: SessionStartConsent): Promise<void> {
    if (!this.agentId) return;
    if (this.comparesOwner) return this.reviewSessionConsent(value);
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

  private async confirmPrivateServers(): Promise<void> {
    const id = this.agentId;
    if (!id || this.confirmingPrivate) return;
    this.confirmingPrivate = true;
    this.privateServersError = '';
    try {
      const saved = await confirmAgentPrivateServers(id);
      if (this.agentId === id) this.privateServers = saved;
    } catch (error) {
      if (this.agentId === id)
        this.privateServersError =
          error instanceof Error
            ? error.message
            : 'Could not confirm this agent';
    } finally {
      this.confirmingPrivate = false;
    }
  }

  /** Tell the owner whether this agent reaches the servers only they can use. */
  private renderPrivateServers(): TemplateResult | typeof nothing {
    const state = this.privateServers;
    if (!state || !this.agent) return nothing;
    return html`<div class="consent-row" data-testid="private-servers">
      <span class="consent-label">Your private servers</span>
      <div class="private-servers">
        <span
          >${state.available ? 'This agent can use them.' : state.reason}</span
        >
        ${
          state.can_confirm
            ? html`<sl-button
                size="small"
                ?loading=${this.confirmingPrivate}
                ?disabled=${this.confirmingPrivate}
                @click=${() => void this.confirmPrivateServers()}
                >Only I use this agent</sl-button
              >`
            : nothing
        }
        ${this.privateServersError ? html`<span role="alert">${this.privateServersError}</span>` : nothing}
      </div>
    </div>`;
  }

  private renderSessionConsent(): TemplateResult | typeof nothing {
    const agent = this.agent;
    if (!agent || agent.is_shared) return nothing;
    const owner =
      this.currentUserId != null && agent.owner_user_id === this.currentUserId;
    const review = this.consentReview;
    return html`<div class="consent-row" data-testid="session-consent">
      <span class="consent-label">${SESSION_CONSENT_LABEL}</span>
      ${keyed(
        this.consentResets,
        html`<owner-consent-control
          label=${SESSION_CONSENT_LABEL}
          value=${review?.value ?? agent.others_may_start_sessions ?? 'ask_me'}
          .options=${SESSION_CONSENT_OPTIONS}
          ?editable=${owner && !agent.read_only}
          ?saving=${this.savingSessionConsent}
          ownerOnly=${owner ? '' : SESSION_CONSENT_OWNER_ONLY}
          error=${this.sessionConsentError}
          @consent-change=${(
            event: CustomEvent<{ value: SessionStartConsent }>
          ) => void this.saveSessionConsent(event.detail.value)}
        ></owner-consent-control>`
      )}
      ${owner && review ? this.renderConsentReview(review) : nothing}
    </div>`;
  }

  private renderConsentReview(
    review: NonNullable<typeof this.consentReview>
  ): TemplateResult {
    const saved = this.agent?.others_may_start_sessions ?? 'ask_me';
    const label = (value: string): string =>
      SESSION_CONSENT_OPTIONS.find((option) => option.value === value)?.label ??
      value;
    return html`<div class="consent-review" data-consent-review>
      <p>
        Saved ${label(saved)} · Proposed ${label(review.value)}. Nothing changes
        until you save.
      </p>
      ${
        review.loading
          ? html`<sl-skeleton effect="none" aria-busy="true"></sl-skeleton>`
          : review.unavailable
            ? html`<p class="ap-meta">
                Cannot tell yet how access changes. The saved setting is checked
                again when you save.
              </p>`
            : nothing
      }
      ${
        review.error
          ? html`<p role="alert">
              ${review.error}
              ${
                !review.loading && !review.revision && !review.unavailable
                  ? html`<sl-button
                      size="small"
                      @click=${() => this.reviewSessionConsent(review.value)}
                      >Check again</sl-button
                    >`
                  : nothing
              }
            </p>`
          : nothing
      }
      <div class="consent-review-actions">
        <sl-button
          size="small"
          variant="primary"
          data-consent-save
          ?disabled=${
            review.loading ||
            this.savingSessionConsent ||
            (!review.revision && !review.unavailable)
          }
          ?loading=${this.savingSessionConsent}
          @click=${() => void this.saveReviewedConsent()}
          >Save</sl-button
        >
        <sl-button
          size="small"
          data-consent-cancel
          ?disabled=${this.savingSessionConsent}
          @click=${() => this.discardConsentReview()}
          >Cancel</sl-button
        >
      </div>
    </div>`;
  }

  private async saveOwnerAssignment(): Promise<void> {
    if (!this.agentId) return;
    this.actionLoading = true;
    const review = this.ownerReview;
    const reviewed =
      this.comparesOwner &&
      !!review &&
      review.owner === this.selectedOwnerUserId;
    try {
      await this.updateAgent({
        owner_user_id: this.selectedOwnerUserId || null,
        ...(review?.revision && review.owner === this.selectedOwnerUserId
          ? { access_revision: review.revision }
          : {}),
      });
      this.changeOwnerDialogOpen = false;
      this.discardOwnerReview();
      await this.loadData();
    } catch (error) {
      if (reviewed) {
        // Keep the dialog and the choice; a stale review is read again.
        const conflict = error instanceof ApiError && error.status === 409;
        if (conflict) await this.reviewOwner();
        if (this.ownerReview)
          this.ownerReview = {
            ...this.ownerReview,
            saveError: conflict
              ? 'Access changed since you reviewed it. Check the comparison again.'
              : error instanceof Error
                ? error.message
                : 'Failed to update owner',
          };
        return;
      }
      console.error('Failed to update owner:', error);
      this.error =
        error instanceof Error ? error.message : 'Failed to update owner';
    } finally {
      this.actionLoading = false;
    }
  }

  /** The people to choose from: not read yet, read, or not available. */
  @state() private ownerChoices: 'loading' | 'ready' | 'failed' = 'ready';

  private async promptChangeOwner(): Promise<void> {
    if (isNewConsole() && !this.availableUsers.length) {
      const agentId = this.agentId;
      this.ownerChoices = 'loading';
      this.selectedOwnerUserId = '';
      this.changeOwnerDialogOpen = true;
      const users = await this.fetchUsers().catch(() => []);
      if (agentId !== this.agentId || !this.isConnected) return;
      this.availableUsers = users;
      this.ownerChoices = users.length ? 'ready' : 'failed';
      if (!users.length || !this.changeOwnerDialogOpen) return;
    }
    const ownerId = this.agent?.owner_user_id;
    this.selectedOwnerUserId =
      this.availableUsers.find((user) => user.id === ownerId)?.id ??
      this.availableUsers[0]?.id ??
      '';
    this.changeOwnerDialogOpen = true;
    void this.reviewOwner();
  }

  private get comparesOwner(): boolean {
    return isNewConsole() && !!currentConsoleSession()?.enabled;
  }

  private discardOwnerReview(): void {
    this.ownerReviewRead?.abort();
    this.ownerReviewRead = undefined;
    this.ownerReview = null;
  }

  /**
   * Compare the agent's saved access with the chosen owner. Stale replies
   * are dropped; the reviewed revision goes with the save.
   */
  private async reviewOwner(): Promise<void> {
    if (!this.comparesOwner || !this.agentId) return;
    this.ownerReviewRead?.abort();
    const read = new AbortController();
    this.ownerReviewRead = read;
    const owner = this.selectedOwnerUserId;
    const agentId = this.agentId;
    this.ownerReview = {
      owner,
      loading: true,
      revision: '',
      rows: [],
      error: '',
      unavailable: false,
    };
    if (!owner) {
      this.ownerReview = { ...this.ownerReview, loading: false };
      return;
    }
    try {
      const saved = await readSavedAgentAccess(agentId, read.signal);
      const projected = await previewAgentOwner(
        agentId,
        saved.revision,
        owner,
        read.signal
      );
      if (read.signal.aborted || agentId !== this.agentId) return;
      this.ownerReview = {
        owner,
        loading: false,
        revision: projected.revision,
        rows: projected.samples,
        error: '',
        unavailable: false,
      };
    } catch (error) {
      if (read.signal.aborted || agentId !== this.agentId) return;
      const status = error instanceof AgentAccessError ? error.status : 0;
      this.ownerReview = {
        owner,
        loading: false,
        revision: '',
        rows: [],
        error:
          status === 403 || status === 404
            ? ''
            : error instanceof Error
              ? error.message
              : 'Could not load a reliable preview.',
        unavailable: status === 403 || status === 404,
      };
    }
  }

  private renderOwnerReview(): TemplateResult | typeof nothing {
    const review = this.ownerReview;
    if (!this.comparesOwner || !review) return nothing;
    return html`${
      review.saveError && !review.loading
        ? html`<p role="alert" data-owner-save-error>${review.saveError}</p>`
        : nothing
    }${this.renderOwnerComparison(review)}`;
  }

  private renderOwnerComparison(
    review: NonNullable<typeof this.ownerReview>
  ): TemplateResult {
    if (review.loading)
      return html`<div aria-busy="true" data-owner-review>
        <sl-skeleton effect="none"></sl-skeleton>
      </div>`;
    if (review.unavailable)
      return html`<p class="ap-meta" data-owner-review>
        Cannot tell yet how access changes. This agent will use the new owner’s
        limits and must obtain any missing consent.
      </p>`;
    if (review.error)
      return html`<p role="alert" data-owner-review>
        ${review.error}
        <sl-button size="small" @click=${() => this.reviewOwner()}
          >Check again</sl-button
        >
      </p>`;
    return html`<div data-owner-review>
      <p>
        This agent will use the new owner’s limits and must obtain any missing
        consent.
      </p>
      ${
        review.rows.length
          ? html`<ul class="ap-owner-compare">
              ${review.rows.map(
                (row) =>
                  html`<li>
                    <span>${row.tool_id.split('/').slice(1).join('/')}</span>
                    <span class="ap-meta"
                      >Saved ${outcomeLabel(row.before.outcome)} · Proposed
                      ${outcomeLabel(row.preview.outcome)}</span
                    >
                  </li>`
              )}
            </ul>`
          : html`<p class="ap-meta">No tool calls to compare yet.</p>`
      }
    </div>`;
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

  /** Notes are read and sent by people who may control the agent. */
  private get mayUseNotes(): boolean {
    const session = currentConsoleSession();
    return (
      !session?.enabled ||
      hasPermission(session.permissions, 'control_managed_agent')
    );
  }

  /** Whether this person may note this agent, and a note can reach it. */
  private get canSendNotes(): boolean {
    return this.mayUseNotes && this.agent?.supports_operator_notes !== false;
  }

  /** Read the first notes page for the tab count; never blocks the page. */
  private async loadNotesPage(): Promise<void> {
    const agentId = this.agentId;
    if (!agentId || !this.mayUseNotes) return;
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
    const agentId = this.agentId;
    await this.updateComplete;
    // The person may have left Notes or opened another agent meanwhile.
    const current = () =>
      this.isConnected &&
      this.agentId === agentId &&
      this.activeTab === 'notes';
    if (!current()) return;
    const tab = this.renderRoot.querySelector<AgentNotesTab>('agent-notes-tab');
    if (!tab) return;
    await tab.updateComplete;
    if (!current()) return;
    await tab.focusComposer();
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
        claude_code_prompts: this.governance.claude_code_prompts ?? null,
      };
      await this.storeGovernance(config);
    } catch (error) {
      if (!(error instanceof GovernanceConflictError)) {
        console.error('Failed to update agent governance:', error);
        this.error =
          error instanceof Error
            ? error.message
            : 'Failed to update governance';
      } else if (!propagateError) this.reportGovernanceConflict(error);
      if (propagateError) throw error;
    } finally {
      this.actionLoading = false;
    }
  }

  /**
   * Save one change to the stored settings, after any save still running.
   *
   * Only what this person changed is applied. When somebody else saved in
   * between, their change stays: both are combined, or the person is told
   * when both changed the same part.
   */
  private storeGovernance(mine: SubjectGovernanceConfig): Promise<void> {
    const generation = this.editorContextGeneration;
    const agentId = this.agentId;
    const before = this.submittedGovernance ?? mine;
    this.submittedGovernance = mine;
    const current = () =>
      generation === this.editorContextGeneration &&
      agentId === this.agentId &&
      this.canSaveEditorContext();
    const task = this.governanceSaveChain.then(async () => {
      if (!current()) return;
      const stored = this.confirmedGovernance ?? { config: before };
      try {
        const own = mergeGovernance(before, mine, stored.config);
        if (own.conflicts.length)
          throw new GovernanceConflictError(own.conflicts, stored);
        const { saved, combined } = await saveGovernanceChange({
          base: stored,
          mine: own.config,
          read: () => getAgentGovernance(agentId),
          write: (config, revision) =>
            updateAgentGovernance(agentId, config, revision),
        });
        if (!current()) return;
        this.confirmedGovernance = saved;
        // A later change waits in line and already shows on the page.
        if (this.submittedGovernance === mine)
          this.showGovernance(saved.config);
        if (combined) this.toast(COMBINED_NOTICE, 'success');
      } catch (error) {
        if (current()) {
          if (error instanceof GovernanceConflictError) {
            this.confirmedGovernance = error.current;
            this.showGovernance(error.current.config);
          } else if (this.submittedGovernance === mine)
            this.submittedGovernance = this.confirmedGovernance?.config ?? null;
        }
        throw error;
      }
    });
    this.governanceSaveChain = task.catch(() => undefined);
    return task;
  }

  /** Put the stored settings into every editor of this page. */
  private showGovernance(config: SubjectGovernanceConfig): void {
    this.submittedGovernance = config;
    this.governance = config;
    this.scopedToolRules = normalizeScopedToolRules(config.tool_rules);
    this.toolEnabledOverrides = config.tool_enabled_overrides || {};
    this.allowedModelsText = this.formatAllowedModelsText(
      config.allowed_models
    );
    this.modelBudgetsText = JSON.stringify(config.model_budgets || {}, null, 2);
  }

  private reportGovernanceConflict(error: GovernanceConflictError): void {
    this.toast(error.message, 'warning');
  }

  private toast(message: string, variant?: string): void {
    this.dispatchEvent(
      new CustomEvent('show-toast', {
        detail: { message, variant },
        bubbles: true,
        composed: true,
      })
    );
  }

  /**
   * Persist an explicit available-model list for this agent through the
   * governance endpoint, preserving every other governance field.
   *
   * The change shows at once. A failed save rolls the editor back to the last
   * settings the server confirmed instead of leaving an unsaved selection on
   * screen.
   */
  private async saveAllowedModels(models: string[]): Promise<void> {
    if (!this.canSaveEditorContext()) {
      return;
    }
    this.governance = { ...this.governance, allowed_models: [...models] };
    this.allowedModelsText = this.formatAllowedModelsText(models);
    this.actionLoading = true;
    try {
      await this.storeGovernance({
        ...(this.submittedGovernance ?? this.governance),
        allowed_models: [...models],
      });
      this.error = null;
    } catch (error) {
      if (error instanceof GovernanceConflictError) {
        this.reportGovernanceConflict(error);
        return;
      }
      console.error('Failed to update agent models:', error);
      this.error =
        error instanceof Error ? error.message : 'Failed to update models';
      if (this.confirmedGovernance) {
        const { config } = this.confirmedGovernance;
        this.governance = { ...config };
        this.allowedModelsText = this.formatAllowedModelsText(
          config.allowed_models
        );
      }
    } finally {
      this.actionLoading = false;
    }
  }

  private handleAllowedModelToggle(modelAlias: string, checked: boolean): void {
    // While unrestricted (empty allowlist) every checkbox renders unchecked,
    // so checking a model switches the agent into restricted mode with just
    // that model. Unchecking simply removes it from the restriction. The
    // list retains exact Claude pins and inherited releases stay implicit.
    const current = this.getAllowedModelAliases();
    let next: string[];
    if (checked) {
      if (current.includes(modelAlias)) {
        return;
      }
      next = [...current, modelAlias].sort();
    } else {
      if (
        !current.some((entry) => this.explicitModelAlias(entry) === modelAlias)
      ) {
        return;
      }
      next = current.filter((m) => this.explicitModelAlias(m) !== modelAlias);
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

  private explicitModelAlias(entry: string): string {
    const model = this.findModelForAllowedEntry(entry);
    return model ? this.gatewayAliasForModel(model) : entry;
  }

  private resolveAllowedModelEntry(entry: string): string {
    const model = this.findModelForAllowedEntry(entry);
    if (!model) return entry.trim();
    const alias = this.gatewayAliasForModel(model);
    // Keep an exact ID/name exact, and never replace a release floor with
    // a configured alias that loses its family semantics.
    if (isClaudeRelease(entry) || isClaudeRelease(alias)) return entry.trim();
    return alias;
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

  private saveClaudeCodePrompts(value: string): void {
    const next =
      CLAUDE_PROMPT_CHOICES.find((choice) => choice.value === value)?.value ??
      null;
    if ((this.governance.claude_code_prompts ?? null) === next) return;
    this.governance = { ...this.governance, claude_code_prompts: next };
    void this.saveGovernance();
  }

  /** Only Claude Code has a hook for the prompts it raises itself. */
  private isClaudeCode(): boolean {
    return (
      (this.agent?.agent_kind || this.agent?.session_source_type) ===
      'claude_code'
    );
  }

  /** How this agent's own prompts are answered, after inheritance. */
  private effectiveClaudeCodePrompts() {
    return claudePromptChoice(
      this.governance.claude_code_prompts ?? this.accountClaudeCodePrompts
    );
  }

  /** The route also decides Claude Code's own prompts, whatever the mode. */
  private approvalRouteApplies(): boolean {
    return (
      this.effectiveNativeToolApprovals() !== 'off' ||
      (this.isClaudeCode() &&
        this.effectiveClaudeCodePrompts().value !== 'terminal')
    );
  }

  private renderClaudeCodePrompts() {
    if (!this.isClaudeCode()) return nothing;
    const current = this.effectiveClaudeCodePrompts();
    return html`
      <div
        class="claude-prompts"
        style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: var(--sl-spacing-small) var(--sl-spacing-medium);"
      >
        <div style="flex: 1 1 260px; min-width: 0;">
          <div class="stat-label">Claude Code's own prompts</div>
          <div class="meta-line">
            Questions Claude Code still asks itself, for example before it
            removes files with a wildcard. The setting above does not affect
            them. They reach Preloop once the hook is installed on the machine.
            Whatever you choose, a deny rule refuses, and a rule that requires
            approval asks a person.
          </div>
          <div class="meta-line" data-prompts-now>
            <strong>Now: ${current.label}.</strong> ${current.says}
          </div>
        </div>
        <sl-select
          aria-label="Claude Code's own prompts"
          id="agent-claude-code-prompts"
          size="small"
          hoist
          style="width: 320px; max-width: 100%;"
          .value=${this.governance.claude_code_prompts ?? ''}
          @sl-change=${(e: Event) =>
            this.saveClaudeCodePrompts((e.target as HTMLSelectElement).value)}
        >
          <sl-option value=""
            >Account default:
            ${claudePromptChoice(this.accountClaudeCodePrompts).label}</sl-option
          >
          ${CLAUDE_PROMPT_CHOICES.map(
            (choice) => html`
              <sl-option value=${choice.value}
                >${choice.label}
                <span slot="suffix">${choice.says}</span></sl-option
              >
            `
          )}
        </sl-select>
      </div>
    `;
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
      // After a conflict the page already shows the other person's rules.
      if (!(err instanceof GovernanceConflictError))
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

  /** Tell routes with one name apart. Without the read the label says less. */
  private async loadRouteFacts(): Promise<void> {
    if (!routesCollide(this.approvalWorkflows)) return;
    const routes = this.approvalWorkflows;
    const facts = await readRouteFacts();
    if (this.isConnected && routes === this.approvalWorkflows)
      this.routeFacts = facts;
  }

  private async refreshGovernanceWorkflows(): Promise<void> {
    try {
      this.approvalWorkflows = await getApprovalWorkflows();
      void this.loadRouteFacts();
    } catch (error) {
      console.error('Failed to refresh approval routes:', error);
      this.error =
        error instanceof Error
          ? error.message
          : 'Failed to refresh approval routes';
    }
  }

  private async removeAgent(): Promise<void> {
    if (!this.agentId || !this.agent) {
      return;
    }
    const confirmed = await confirmAgentRemoval(
      this.agent.display_name,
      this.agent.agent_kind || this.agent.session_source_type
    );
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
      onChangeOwner: () => void this.promptChangeOwner(),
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
  private tabHref(tab: string): string {
    const url = new URL(location.href);
    url.searchParams.set('tab', tab);
    url.searchParams.delete('session');
    return url.search + url.hash;
  }

  private rememberTab(tab: string): void {
    // The new page writes its own tab names; old names are read, not written.
    if (isNewConsole()) tab = agentPagePlace(tab).value;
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

  // ---------------------------------------------------------------------
  // New console agent page
  // ---------------------------------------------------------------------

  /** The marked tab, or null while a More panel or the identity is open. */
  private get pageTab(): AgentPageTab | null {
    if (this.pageIdentity) return null;
    const place = agentPagePlace(this.activeTab);
    // An unavailable panel shows Activity, and Activity is marked.
    if (place.panel && !this.pagePanel) return 'activity';
    return place.tab;
  }

  private get pagePanel(): AgentPagePanel | null {
    if (this.pageIdentity) return null;
    const panel = agentPagePlace(this.activeTab).panel;
    return panel && this.availablePanels().includes(panel) ? panel : null;
  }

  /**
   * The More panels this agent supports, with the same checks the classic
   * tabs use. A link to a panel the agent lacks opens Activity instead.
   */
  private availablePanels(): AgentPagePanel[] {
    const agent = this.agent;
    if (!agent) return [];
    const tags = agent.tags || {};
    const supportsSSH =
      agent.enrolled_via === 'kube_virt' ||
      agent.enrolled_via === 'ssh' ||
      agent.session_source_type === 'kube_virt' ||
      agent.session_source_type === 'ssh' ||
      tags.compute === 'kube_virt' ||
      tags.compute === 'ssh';
    const panels: AgentPagePanel[] = [];
    if (this.canSendNotes || (this.notesTotal ?? 0) > 0) panels.push('notes');
    if (this.desktopEndpoints.length > 0) panels.push('desktop');
    if (supportsSSH) {
      panels.push('ssh');
      if (tags.vnc === 'true') panels.push('vnc');
      panels.push('dashboard');
    }
    if (getAgentControlState(agent).enabled) panels.push('associated-flows');
    return panels;
  }

  /**
   * The first load of the page. Its own parts are read side by side. The
   * counts in the header follow, so they do not hold back the page.
   */
  private async openPage(
    identity: Promise<unknown>,
    generation: number
  ): Promise<void> {
    const parts: Promise<unknown>[] = [identity, this.loadPageActivity()];
    const range = agentRangeWindow(this.pageRange);
    const rows =
      !this.pageIdentity &&
      this.pageTab === 'activity' &&
      !this.sessionsWithheld &&
      this.pagePermission('view_runtime_sessions')
        ? beginAgentSessions(this.agentId, range, this.pageStatus || null)
        : {};
    if (rows.answer) parts.push(rows.answer);
    // The first row of an open range without a filter is the newest session.
    void this.loadNewestSession(
      false,
      this.pageStatus || range.end ? undefined : rows
    );
    await Promise.allSettled(parts);
    if (generation === this.detailLoadGeneration && this.isConnected)
      void this.loadHeaderFacts();
  }

  private async refreshPageSessions(): Promise<void> {
    await Promise.all([
      this.loadPageActivity(),
      this.loadNewestSession(),
      this.renderRoot.querySelector('agent-page-activity')?.loadSessions(),
    ]);
  }

  /**
   * The counts and the first five cases; a saved answer paints at once. They
   * are two reads, so that a long count does not keep the cases away.
   */
  private async loadPageActivity(): Promise<void> {
    const agentId = this.agentId;
    if (!agentId) return;
    const generation = ++this.pageGeneration;
    this.pageActivityController?.abort();
    const controller = new AbortController();
    this.pageActivityController = controller;
    const current = () =>
      generation === this.pageGeneration && agentId === this.agentId;
    const range = agentRangeWindow(this.pageRange);
    const follow = async (
      start: typeof readAgentCases,
      show: (value: AgentActivity) => void,
      fail: (message: string) => void
    ): Promise<void> => {
      fail('');
      let read: ReturnType<typeof readAgentCases>;
      try {
        read = start(agentId, range, controller.signal);
      } catch {
        return;
      }
      if (read.hit) show(read.hit.value);
      try {
        const value = await read.refresh;
        if (current()) show(value);
      } catch (error) {
        if (!current() || controller.signal.aborted) return;
        if (
          error instanceof AgentPageReadError &&
          [401, 403, 404].includes(error.status)
        ) {
          this.pageActivity = this.pageFacts = null;
          this.newestSession = null;
          this.newestLoaded = false;
          this.aggregate = null;
          forgetAgentCopies('agent-identity', 'agent-totals');
          invalidateAgentPage();
        }
        fail('Could not load this agent’s activity.');
      }
    };
    const cases = follow(
      readAgentCases,
      (value) => (this.pageActivity = value),
      (message) => (this.pageActivityError = message)
    );
    this.pageActivityLoading = true;
    void cases.then(() => {
      if (current()) this.pageActivityLoading = false;
    });
    await Promise.all([
      cases,
      follow(
        readAgentFacts,
        (value) => (this.pageFacts = value),
        (message) => (this.pageFactsError = message)
      ),
    ]);
  }

  /** The newest visible session, whatever the Activity filter: Talk's target. */
  private async loadNewestSession(
    refresh = false,
    rows: ReturnType<typeof beginAgentSessions> = {}
  ): Promise<SessionRow | null> {
    const agentId = this.agentId;
    const generation = ++this.newestGeneration;
    if (
      !agentId ||
      this.sessionsWithheld ||
      !this.pagePermission('view_runtime_sessions')
    )
      return null;
    if (refresh) invalidateAgentPage();
    try {
      const kept = rows.hit?.value.items[0];
      if (kept) {
        this.newestSession = kept;
        this.newestLoaded = true;
      }
      const first = (await rows.answer)?.items[0];
      if (agentId !== this.agentId || generation !== this.newestGeneration)
        return null;
      if (first) {
        this.newestSession = first;
        this.newestLoaded = true;
        return first;
      }
      const read = readNewestSession(agentId);
      if (read.hit && !refresh) {
        this.newestSession = read.hit.value.items[0] ?? null;
        this.newestLoaded = true;
      }
      const page = await read.refresh;
      if (agentId !== this.agentId || generation !== this.newestGeneration)
        return null;
      this.newestSession = page.items[0] ?? null;
      this.newestLoaded = true;
      return this.newestSession;
    } catch {
      if (agentId === this.agentId && generation === this.newestGeneration) {
        this.newestLoaded = false;
        this.newestSession = null;
      }
      return null;
    }
  }

  /** What the header read, for the first tab that edits governance. */
  private keptGovernance?: {
    agentId: string;
    read: ReturnType<typeof getAgentGovernance>;
    at: number;
  };

  /**
   * The governance the header just read, once. Older than a minute, failed or
   * of another agent, it is read again. A save still checks the revision.
   */
  private takeGovernance(
    agentId: string
  ): ReturnType<typeof getAgentGovernance> {
    const kept = this.keptGovernance;
    this.keptGovernance = undefined;
    return kept?.agentId === agentId && Date.now() - kept.at < 60_000
      ? kept.read.catch(() => getAgentGovernance(agentId))
      : getAgentGovernance(agentId);
  }

  /** Header links: rules scoped to this agent and its active connections. */
  private async loadHeaderFacts(): Promise<void> {
    const agentId = this.agentId;
    const read = getAgentGovernance(agentId);
    this.keptGovernance = { agentId, read, at: Date.now() };
    const [governance, keys] = await Promise.allSettled([
      read,
      listManagedAgentCredentials(agentId),
    ]);
    if (
      agentId !== this.agentId ||
      !this.isConnected ||
      currentConsoleSession()?.cache.disposed
    )
      return;
    this.headerPending = false;
    if (governance.status === 'fulfilled') {
      const rules = normalizeScopedToolRules(
        governance.value.config.tool_rules
      );
      this.headerRules = Object.values(rules).reduce(
        (sum, list) => sum + (Array.isArray(list) ? list.length : 0),
        0
      );
    }
    if (keys.status === 'fulfilled')
      this.headerConnections = keys.value.filter(
        (key) => credentialStatus(key) === 'Active'
      ).length;
  }

  /**
   * After Back from a case or session, put focus on the link the person
   * followed. The rows load on their own, so look for it a few times.
   */
  private restoreReturnFocus(): void {
    const key = takeAgentPageReturn(this.agentId);
    if (!key) return;
    this.pendingReturnFocus = key;
    const agentId = this.agentId;
    let attempts = 0;
    const tryFocus = (): void => {
      if (this.pendingReturnFocus !== key || agentId !== this.agentId) return;
      const target = this.renderRoot.querySelector<HTMLElement>(
        `[data-return-key="${CSS.escape(key)}"]`
      );
      if (target) {
        this.pendingReturnFocus = null;
        target.focus();
        return;
      }
      if (++attempts < 40) window.setTimeout(tryFocus, 100);
      else this.pendingReturnFocus = null;
    };
    void this.updateComplete.then(tryFocus);
  }

  /** Open a tab or a More panel and keep it in the address. */
  private goToPlace(value: string): void {
    const place = agentPagePlace(value);
    this.pageIdentity = false;
    this.activeTab = place.classic;
    this.rememberTab(place.value);
    if (this.activeTab === 'tools' || this.activeTab === 'models')
      void this.ensureEditorContext();
    if (this.activeTab === 'associated-flows') void this.loadAssociatedFlows();
    void this.loadActiveTabData();
  }

  /** Write the page's range and session filter to the address. */
  private rememberPageQuery(): void {
    const url = new URL(window.location.href);
    url.searchParams.delete('range');
    url.searchParams.delete('from');
    url.searchParams.delete('to');
    if (this.pageRange.key !== 'last-30')
      url.searchParams.set('range', this.pageRange.key);
    if (this.pageRange.key === 'custom') {
      url.searchParams.set('from', this.pageRange.from ?? '');
      url.searchParams.set('to', this.pageRange.to ?? '');
    }
    if (this.pageStatus) url.searchParams.set('status', this.pageStatus);
    else url.searchParams.delete('status');
    window.history.replaceState(
      window.history.state,
      '',
      `${url.pathname}${url.search}${url.hash}`
    );
  }

  private setPageRange(choice: AgentRangeChoice): void {
    this.pageRange = choice;
    this.pageActivity = this.pageFacts = null;
    this.aggregate = null;
    this.pageCustomDraft = null;
    this.rememberPageQuery();
    void this.loadPageActivity();
    this.refreshSpendRange();
  }

  /** Talk is offered only to a viewer who can control the agent. */
  private get canTalk(): boolean {
    const agent = this.agent;
    if (
      !agent ||
      agent.is_shared ||
      agent.read_only ||
      this.sessionsWithheld ||
      !this.newestLoaded ||
      !this.pagePermission('view_runtime_sessions') ||
      !this.pagePermission('control_managed_agent')
    )
      return false;
    if (!getAgentControlState(agent).enabled) return false;
    // An offline or not yet installed agent is still the viewer's to talk
    // to: Live explains the state. Only a block with no offline reason (the
    // viewer may not control this session) removes Talk.
    const control = this.newestSession?.control;
    return (
      !control || control.delivery !== 'blocked' || !!control.offline_reason
    );
  }

  private talkHref(): string {
    const session = this.newestSession;
    return session
      ? sessionCaseHref(session.id, { mode: 'live', compose: true })
      : talkRoutePath(this.agentId);
  }

  /**
   * Talk: recheck the newest session and permission, then open it in Live
   * with the composer focused. Opening never sends or takes control.
   */
  private async onTalk(event: MouseEvent): Promise<void> {
    if (
      event.button ||
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey
    )
      return;
    event.preventDefault();
    const agent = this.agentId;
    await this.loadNewestSession(true);
    if (!this.isConnected || this.agentId !== agent) return;
    if (!this.canTalk) {
      this.pageNotice =
        'You can no longer talk to this agent. An account admin can review your access.';
      await this.updateComplete;
      this.renderRoot.querySelector<HTMLElement>('[data-page-notice]')?.focus();
      return;
    }
    Router.go(this.talkHref());
  }

  private onTalkWindow(event: MouseEvent): void {
    const session = this.newestSession;
    const account = currentConsoleSession()?.cache.scope.account ?? '';
    if (!session) return;
    const outcome = openSessionWindow(event, account, session.id, {
      mode: 'live',
      compose: this.canTalk,
    });
    this.pageNotice =
      outcome === 'tab'
        ? 'Pop-ups are blocked, so the session opened in a new tab.'
        : outcome === 'link'
          ? 'Pop-ups and new tabs are blocked. The session opens here instead.'
          : '';
  }

  /** "Active", or a setup or validation problem before liveness. */
  private pageStateLabel(): { label: string; problem: boolean } {
    const agent = this.agent!;
    const setup = this.setupSummary(agent);
    if (canResumeSetup(setup))
      return { label: 'Setup not finished', problem: true };
    const chip = getAgentStatusChip(setup);
    return {
      label: chip.label,
      problem: chip.variant === 'danger' || chip.variant === 'warning',
    };
  }

  private renderPageHeader(): TemplateResult {
    const agent = this.agent!;
    const state = this.pageStateLabel();
    const owner = agent.owner_user_id
      ? ownerName(agent) || 'Unknown person'
      : null;
    /** A text holds the place of a fact that is not read yet. */
    const links: (TemplateResult | string)[] = [];
    if (owner && agent.owner_user_id)
      links.push(
        html`<a data-testid="agent-owner" href=${userHref(agent.owner_user_id)}
          >${owner}</a
        >`
      );
    for (const device of this.devices.slice(0, 2))
      links.push(
        html`<a href=${fleetHref(device.device_key)}>${deviceLabel(device)}</a>`
      );
    if (this.devices.length > 2)
      links.push(html`<span>+${this.devices.length - 2} devices</span>`);
    if (this.headerPending) links.push('– connections', '– rules');
    if (this.headerConnections !== null)
      links.push(
        html`<a
          href=${this.tabHref('access')}
          data-testid="agent-connections-link"
          @click=${(event: MouseEvent) => this.followTab(event, 'access')}
          >${this.headerConnections}
          ${this.headerConnections === 1 ? 'connection' : 'connections'}</a
        >`
      );
    if (this.headerRules !== null)
      links.push(
        html`<a
          href=${this.tabHref('rules')}
          data-testid="agent-rules-link"
          @click=${(event: MouseEvent) => this.followTab(event, 'rules')}
          >${this.headerRules}
          ${agent.tool_set_name ? 'own ' : ''}${this.headerRules === 1 ? 'rule' : 'rules'}</a
        >`
      );
    if (agent.tool_set_name)
      links.push(
        html`<a
          href=${this.tabHref('access')}
          @click=${(event: MouseEvent) => this.followTab(event, 'access')}
          >${agent.tool_set_name}</a
        >`
      );
    const canTalk = this.canTalk;
    const session = this.newestSession;
    return html`<div class="page-top">
        ${pageCrumb([{ label: 'Agents', href: consoleHref('/console/agents') }], agent.display_name)}
        <header class="ap-head page-head">
          <div class="ap-head-text">
            <h1 tabindex="-1" data-agent-heading>${agent.display_name}</h1>
            <p
              class="ap-head-facts page-state"
              data-testid="agent-header-facts"
            >
              <span class=${state.problem ? 'ap-problem' : ''}
                >${state.label}</span
              >${links.map((link) =>
                typeof link === 'string'
                  ? html`<span class="ap-hold" aria-hidden="true">
                      · ${link}</span
                    >`
                  : html`<span class="ap-dot" aria-hidden="true"> · </span
                      >${link}`
              )}
              ${
                state.problem && canResumeSetup(this.setupSummary(agent))
                  ? html`<span class="ap-dot" aria-hidden="true"> · </span
                      ><a
                        data-manual-setup-link
                        href=${setupUrl(agent.id)}
                        @click=${(event: MouseEvent) =>
                          this.followTab(event, 'access')}
                        >Finish setup</a
                      >`
                  : nothing
              }
              ${
                agent.is_shared
                  ? html`<span class="ap-dot" aria-hidden="true"> · </span
                      ><span
                        >Shared by ${agent.owner_name || 'another account'},
                        read only</span
                      >`
                  : nothing
              }
            </p>
          </div>
          <div
            class="ap-head-actions page-actions ${this.accessControls ? 'with-access' : ''}"
          >
            ${this.renderRangeSelect()}
            <capability-extension
              name="resource-access"
              style="display: contents;"
              .context=${{
                kind: 'managed_agent',
                resourceId: agent.id,
                sharedFrom: agent.is_shared ? agent.owner_name : undefined,
                readOnly: agent.read_only || agent.is_shared,
              }}
            ></capability-extension>
            ${this.renderMoreMenu()}
            ${
              session
                ? html`<a
                    class="ap-button"
                    data-testid="agent-talk-window"
                    href=${sessionCaseHref(session.id, {
                      mode: 'live',
                      popup: true,
                      compose: canTalk,
                    })}
                    @click=${(event: MouseEvent) => this.onTalkWindow(event)}
                    >Open in window</a
                  >`
                : nothing
            }
            ${
              canTalk
                ? html`<a
                    class="ap-button ap-primary"
                    data-testid="agent-talk"
                    href=${this.talkHref()}
                    @click=${(event: MouseEvent) => void this.onTalk(event)}
                    >Talk</a
                  >`
                : nothing
            }
          </div>
        </header>
        ${this.renderPageTabs()}
      </div>
      ${
        this.pageNotice
          ? html`<p
              class="ap-notice"
              role="status"
              tabindex="-1"
              data-page-notice
            >
              ${this.pageNotice}
            </p>`
          : nothing
      }`;
  }

  private followTab(event: MouseEvent, value: string): void {
    if (
      event.button ||
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey
    )
      return;
    event.preventDefault();
    this.goToPlace(value);
  }

  private renderRangeSelect(): TemplateResult {
    const draft = this.pageCustomDraft;
    return html`<span class="ap-range">
      <select
        class="ap-select page-select"
        aria-label="Range"
        data-testid="agent-range"
        @change=${(event: Event) => {
          const key = (event.target as HTMLSelectElement)
            .value as AgentRangeKey;
          if (key === 'custom') {
            const today = new Date().toISOString().slice(0, 10);
            this.pageCustomDraft = {
              from: this.pageRange.from ?? today,
              to: this.pageRange.to ?? today,
            };
            return;
          }
          this.setPageRange({ key });
        }}
      >
        ${AGENT_RANGES.map(
          (range) =>
            html`<option
              value=${range.value}
              ?selected=${(draft ? 'custom' : this.pageRange.key) === range.value}
            >
              ${
                range.value === 'custom' && this.pageRange.key === 'custom'
                  ? agentRangeLabel(this.pageRange)
                  : range.label
              }
            </option>`
        )}
      </select>
      ${
        draft
          ? html`<span class="ap-custom" role="group" aria-label="Custom range">
              <input
                type="date"
                aria-label="From"
                .value=${draft.from}
                @change=${(event: Event) =>
                  (this.pageCustomDraft = {
                    ...draft,
                    from: (event.target as HTMLInputElement).value,
                  })}
              />
              <input
                type="date"
                aria-label="To"
                .value=${draft.to}
                @change=${(event: Event) =>
                  (this.pageCustomDraft = {
                    ...draft,
                    to: (event.target as HTMLInputElement).value,
                  })}
              />
              <button
                class="ap-button"
                ?disabled=${!draft.from || !draft.to || draft.from > draft.to}
                @click=${() =>
                  this.setPageRange({
                    key: 'custom',
                    from: draft.from,
                    to: draft.to,
                  })}
              >
                Apply
              </button>
            </span>`
          : nothing
      }
    </span>`;
  }

  /** The title last reported to the frame. */
  private announcedHeading: Element | null = null;

  /**
   * Put focus back on More after a menu choice or a dialog it opened
   * closes, unless the person has already moved focus elsewhere.
   */
  private returnFocusToMore(force = false): void {
    void this.updateComplete.then(() => {
      let active = document.activeElement;
      while (active?.shadowRoot?.activeElement)
        active = active.shadowRoot.activeElement;
      if (!force && active && active !== document.body && active.isConnected)
        return;
      this.renderRoot
        .querySelector<HTMLElement>('[data-testid="agent-more"]')
        ?.focus();
    });
  }

  /** Land on the title of a panel opened from More. */
  private focusPanelHeading(): void {
    void this.updateComplete.then(() =>
      this.renderRoot
        .querySelector<HTMLElement>('[data-panel-heading]')
        ?.focus()
    );
  }

  /** Page actions: panels first, then edits, destructive ones last. */
  private renderMoreMenu(): TemplateResult {
    const agent = this.agent!;
    const panels = this.availablePanels().map((value) => ({
      value,
      label:
        value === 'notes'
          ? 'Notes' + (this.notesTotal !== null ? ` (${this.notesTotal})` : '')
          : value === 'associated-flows'
            ? 'Associated flows' +
              (this.associatedFlowsLoaded
                ? ` (${this.associatedFlows.length})`
                : '')
            : PANEL_TITLES[value],
    }));
    const actions = this.agentActions.filter(
      (action) => action.id !== 'talk' && action.id !== 'note' && !action.render
    );
    const everyday = actions.filter((action) => !action.separated);
    const destructive = actions.filter((action) => action.separated);
    return html`<sl-dropdown
      class="ap-more"
      placement="bottom-end"
      hoist
      @sl-select=${(event: CustomEvent<{ item: { value: string } }>) =>
        this.onMoreSelect(event.detail.item.value)}
    >
      <button slot="trigger" class="ap-button" data-testid="agent-more">
        More <sl-icon name="chevron-down" aria-hidden="true"></sl-icon>
      </button>
      <sl-menu>
        ${panels.map(
          (panel) =>
            html`<sl-menu-item value=${'panel:' + panel.value}
              >${panel.label}</sl-menu-item
            >`
        )}
        <sl-menu-item value="identity">Identity and tags</sl-menu-item>
        ${
          agent.agent_kind === 'cursor'
            ? html`<sl-menu-item value="cursor-flow"
                >Create flow with Cursor on my runner</sl-menu-item
              >`
            : nothing
        }
        <sl-menu-item value="copy-id">Copy agent id</sl-menu-item>
        ${everyday.length ? html`<sl-divider></sl-divider>` : nothing}
        ${everyday.map(
          (action) =>
            html`<sl-menu-item
              value=${'action:' + action.id}
              ?disabled=${action.disabled || action.loading}
              >${action.label}</sl-menu-item
            >`
        )}
        ${destructive.length ? html`<sl-divider></sl-divider>` : nothing}
        ${destructive.map(
          (action) =>
            html`<sl-menu-item
              class="ap-danger"
              value=${'action:' + action.id}
              ?disabled=${action.disabled || action.loading}
              >${action.label}</sl-menu-item
            >`
        )}
      </sl-menu>
    </sl-dropdown>`;
  }

  private onMoreSelect(value: string): void {
    if (value.startsWith('panel:')) {
      this.goToPlace(value.slice(6));
      if (value === 'panel:notes') void this.openNoteComposer();
      else this.focusPanelHeading();
      return;
    }
    if (value === 'identity') {
      this.pageIdentity = true;
      this.focusPanelHeading();
      return;
    }
    if (value === 'cursor-flow') {
      Router.go('/console/flows/new?agent_type=cursor');
      return;
    }
    if (value === 'copy-id') {
      void navigator.clipboard?.writeText(this.agentId).then(
        () => this.accessibilityStatus.announce('Agent id copied'),
        () => undefined
      );
      return;
    }
    const action = this.agentActions.find(
      (item) => 'action:' + item.id === value
    );
    action?.onClick?.();
  }

  /**
   * Six facts for the range. The counts and the cost are two reads, and each
   * shows when it is known. A new range drops both, so ranges never mix.
   */
  private renderPageFacts(): TemplateResult {
    const canSpend = !this.hideCost && this.pagePermission('view_cost');
    const canSeeSessions =
      !this.sessionsWithheld && this.pagePermission('view_runtime_sessions');
    const canSeeCases =
      this.pagePermission('view_approvals') && !!this.pageFacts?.cases_visible;
    const aggregate = canSpend ? this.aggregate : null;
    const activity = this.pageFacts;
    const spent = !canSpend || !!aggregate || !this.spendLoading;
    const ready = !!activity && spent;
    const count = (
      value: number | null | undefined,
      permitted: boolean
    ): string => (permitted && value != null ? formatCount(value) : '—');
    // Kept facts are readable while the live ones load behind them.
    const failed = !!this.pageFactsError;
    const unknown = !!this.spendError || failed;
    const busy = !ready && !((failed || !!activity) && spent);
    const seen = [
      canSeeSessions || (canSeeCases && activity?.totals.sessions == null)
        ? activity?.totals.last_seen
        : null,
      aggregate?.last_request_at,
    ]
      .filter((value): value is string => !!value)
      .sort()
      .pop();
    const notMetered =
      !!aggregate &&
      aggregate.total_requests === 0 &&
      aggregate.session_count > 0;
    const factSpend = aggregate ? this.spendLabel(aggregate) : null;
    const fact = (label: string, known: boolean, value: unknown, title = '') =>
      html`<div class="ap-fact ${label === 'Cost' && canSpend ? 'cost' : ''}">
        <dt>${label}</dt>
        <dd title=${title}>
          ${
            known
              ? value
              : unknown
                ? html`<span title="Could not load">—</span>`
                : html`<sl-skeleton effect="pulse"></sl-skeleton>`
          }
        </dd>
      </div>`;
    return html`<section
      class="ap-facts"
      aria-label=${'Facts for ' + agentRangeLabel(this.pageRange)}
      aria-busy=${busy ? 'true' : 'false'}
      data-testid="agent-facts"
    >
      <dl>
        ${fact('Sessions', !!activity, count(activity?.totals.sessions, canSeeSessions))}
        ${fact('Tool calls', !!activity, count(activity?.totals.tool_calls, canSeeSessions))}
        ${fact('Held', !!activity, count(activity?.totals.held, canSeeCases))}
        ${fact('Denied', !!activity, count(activity?.totals.denied, canSeeSessions && canSeeCases))}
        ${fact(
          'Cost',
          spent,
          !aggregate
            ? '—'
            : notMetered
              ? 'Cost not metered'
              : html`${factSpend!.text}${factSpend!.note ? html`<small>${factSpend!.note}</small>` : nothing}`,
          factSpend ? factSpend.title : ''
        )}
        ${fact(
          'Last seen',
          ready,
          seen
            ? formatRelativeTime(seen)
            : activity?.totals.sessions == null && !canSeeCases
              ? '—'
              : 'Not in this range',
          seen ? this.formatDateTime(seen) : ''
        )}
      </dl>
      ${
        unknown
          ? html`<p class="ap-stale" role="status">
              Could not load the facts for this range.
              <button
                class="ap-link-button"
                @click=${() => {
                  void this.loadPageActivity();
                  void this.loadSpend();
                }}
              >
                Try again
              </button>
            </p>`
          : nothing
      }
    </section>`;
  }

  private onTabKey(event: KeyboardEvent): void {
    const keys = ['ArrowLeft', 'ArrowRight', 'Home', 'End'];
    if (!keys.includes(event.key)) return;
    const tabs = this.pageTabs.map((tab) => tab.id);
    const current = Math.max(0, tabs.indexOf(this.pageTab ?? 'activity'));
    const next =
      event.key === 'Home'
        ? 0
        : event.key === 'End'
          ? tabs.length - 1
          : (current + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) %
            tabs.length;
    event.preventDefault();
    this.goToPlace(tabs[next]!);
    void this.updateComplete.then(() =>
      this.renderRoot
        .querySelector<HTMLElement>(`[role="tab"][data-tab="${tabs[next]}"]`)
        ?.focus()
    );
  }

  private renderPageTabs(): TemplateResult {
    const active = this.pageTab;
    return html`<div
      class="ap-tabs page-tabs"
      role="tablist"
      aria-label="Agent"
      @keydown=${(event: KeyboardEvent) => this.onTabKey(event)}
    >
      ${this.pageTabs.map(
        (tab) =>
          html`<a
            role="tab"
            data-tab=${tab.id}
            id=${'ap-tab-' + tab.id}
            href=${this.tabHref(tab.id)}
            aria-selected=${active === tab.id ? 'true' : 'false'}
            aria-controls="ap-panel"
            tabindex=${active === tab.id || (!active && tab.id === 'activity') ? '0' : '-1'}
            @click=${(event: MouseEvent) => this.followTab(event, tab.id)}
            >${tab.label}${
              tab.id === 'extensions' && this.extensionCount
                ? html` <span class="ap-count"
                    >${this.extensionCount.count}${this.extensionCount.more ? '+' : ''}</span
                  >`
                : nothing
            }</a
          >`
      )}
    </div>`;
  }

  private renderPagePanelHead(title: string): TemplateResult {
    return html`<div class="ap-panel-head">
      <h2 tabindex="-1" data-panel-heading>${title}</h2>
      <button
        class="ap-link-button"
        data-panel-back
        @click=${() => {
          this.goToPlace('activity');
          // Panels open from More, so Back returns there.
          this.returnFocusToMore(true);
        }}
      >
        Back to Activity
      </button>
    </div>`;
  }

  private renderIdentityPanel(): TemplateResult {
    const agent = this.agent!;
    return html`${this.renderPagePanelHead('Identity and tags')}
      <section class="ap-card ap-pad" data-testid="agent-identity">
        <p>
          ${this.getSourceLabel(agent.agent_kind || agent.session_source_type)}
          · ${this.renderStripId(agent.session_source_id, 'Copy source id')}
          ${
            agent.session_reference
              ? html` ·
                ${this.renderStripId(agent.session_reference, 'Copy session reference')}`
              : nothing
          }
        </p>
        <p>
          ${this.getLiveValidationLabel()}${
            agent.last_validated_at
              ? ` · ${formatRelativeTime(agent.last_validated_at)}`
              : ''
          }
        </p>
        <p class="badge-row">${this.renderHeaderChips()}</p>
        ${this.renderIdentityHistory()}
      </section>`;
  }

  private renderPageBody(): TemplateResult {
    const agent = this.agent!;
    if (this.pageIdentity) return this.renderIdentityPanel();
    const panel = this.pagePanel;
    if (panel)
      return html`${this.renderPagePanelHead(PANEL_TITLES[panel])}
      ${this.renderTabBodies()}`;
    switch (this.pageTab ?? 'activity') {
      case 'access':
        return html`${
          !agent.is_shared &&
          currentConsoleSession()?.enabled &&
          (this.primaryAdmin ||
            currentConsoleSession()?.permissions?.includes('manage_account'))
            ? html`<effective-access-preview
                  collapsed
                  .subject=${{ kind: 'agent', id: agent.id }}
                  .subjectName=${agent.display_name}
                ></effective-access-preview>
                <section class="ap-card ap-pad" data-agent-keys>
                  <h2>Keys</h2>
                  <agent-key-compare .agentId=${agent.id}></agent-key-compare>
                </section>`
            : nothing
        }
        ${this.renderTabBodies()}`;
      case 'rules':
        return html`<section class="ap-card ap-pad">
            <h2>Session permissions</h2>
            ${this.renderSessionConsent()} ${this.renderPrivateServers()}
            ${
              this.canViewApprovalReadiness &&
              agent.lifecycle_state === 'active'
                ? html`<approval-readiness
                    compact
                    .agentId=${this.agentId}
                    .claudePrompts=${this.isClaudeCode()}
                  ></approval-readiness>`
                : nothing
            }
            ${
              agent.agent_kind === 'cursor'
                ? html`<p data-cursor-runner-route>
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
                  </p>`
                : nothing
            }
          </section>
          ${this.editorContextReady ? nothing : this.renderEditorWait()}
          ${this.renderTabBodies()}`;
      case 'cost':
        return html`<section class="ap-card ap-pad" data-testid="agent-cost">
            <p>
              ${agentRangeLabel(this.pageRange)} ·
              ${
                this.aggregate
                  ? html`<token-figures
                      expanded
                      .usage=${this.aggregate.token_usage ?? null}
                    ></token-figures>`
                  : 'Tokens not loaded yet'
              }
              ${this.renderWithoutSubscriptions(this.aggregate)} ·
              <a href=${this.spendHref()}>Open Spend</a>
            </p>
          </section>
          ${this.editorContextReady ? nothing : this.renderEditorWait()}
          ${this.renderTabBodies()}`;
      case 'extensions':
        return this.renderTabBodies();
      default:
        return html`<agent-page-activity
          .agentId=${this.agentId}
          .agentName=${agent.display_name}
          .account=${currentConsoleSession()?.cache.scope.account ?? ''}
          .range=${this.pageRange}
          .canSeeSessions=${!this.sessionsWithheld && this.pagePermission('view_runtime_sessions')}
          .canSeeCost=${!this.hideCost && this.pagePermission('view_cost')}
          .canSeeCases=${this.pagePermission('view_approvals')}
          .activity=${this.pageActivity}
          ?activityLoading=${this.pageActivityLoading}
          .activityError=${this.pageActivityError}
          .retryActivity=${() => void this.loadPageActivity()}
          .status=${this.pageStatus}
          @status-change=${(
            event: CustomEvent<{ value: AgentSessionFilter }>
          ) => {
            this.pageStatus = event.detail.value;
            this.rememberPageQuery();
          }}
        ></agent-page-activity>`;
    }
  }

  private renderEditorWait(): TemplateResult {
    return html`<p role="status" class="ap-stale">
      ${
        this.editorContextError
          ? html`${this.editorContextError}
              <button
                class="ap-link-button"
                @click=${() => void this.ensureEditorContext(true)}
              >
                Try again
              </button>`
          : 'Loading rules and model settings…'
      }
    </p>`;
  }

  /** Static placeholders for the header, facts and the first rows. */
  private renderPageSkeleton(): TemplateResult {
    return html`<div
      class="ap-page"
      aria-busy="true"
      data-testid="agent-skeleton"
    >
      <div class="page-top">
        ${pageCrumb([{ label: 'Agents', href: consoleHref('/console/agents') }], 'Agent')}
        <header class="ap-head page-head">
          <div>
            <h1 aria-label="Agent">
              <sl-skeleton
                effect="pulse"
                style="display: inline-block; width: 14rem; height: 1.6rem; max-width: 100%"
              ></sl-skeleton>
            </h1>
            <div class="page-state">
              <sl-skeleton effect="pulse" style="width: 20rem"></sl-skeleton>
            </div>
          </div>
          <div
            class="page-actions ${this.accessControls ? 'with-access' : ''}"
            aria-hidden="true"
          >
            <span class="ap-wait"></span>
          </div>
        </header>
        <div class="page-tabs" role="presentation">
          ${this.pageTabs.map((tab) => html`<a>${tab.label}</a>`)}
        </div>
      </div>
      <section class="ap-facts">
        <dl>
          ${[
            'Sessions',
            'Tool calls',
            'Held',
            'Denied',
            'Cost',
            'Last seen',
          ].map(
            (label) =>
              html`<div class="ap-fact ${label === 'Cost' ? 'cost' : ''}">
                <dt>${label}</dt>
                <dd><sl-skeleton effect="pulse"></sl-skeleton></dd>
              </div>`
          )}
        </dl>
      </section>
      <section class="ap-card">
        <header class="ap-card-head"><h2>Recent cases</h2></header>
        ${[0, 1].map(() => html`<div class="ap-row"><sl-skeleton effect="pulse" style="width: 60%"></sl-skeleton></div>`)}
      </section>
    </div>`;
  }

  /** A stopped agent makes no calls, so only this says whether it tries. */
  private renderRefusedAttempts(): TemplateResult | typeof nothing {
    const agent = this.agent;
    return agent && isAgentStopped(agent)
      ? html`<stopped-agent-attempts
          .agentId=${agent.id}
          .lifecycle=${agent.lifecycle_state}
        ></stopped-agent-attempts>`
      : nothing;
  }

  private renderConsolePage(): TemplateResult {
    if (this.loading && !this.agent) return this.renderPageSkeleton();
    if (this.error || !this.agent)
      return html`<div class="ap-page">
        <div class="page-top">
          ${pageCrumb([{ label: 'Agents', href: consoleHref('/console/agents') }], 'Agent')}
          <header class="page-head"><h1 tabindex="-1">Agent</h1></header>
        </div>
        ${
          this.error
            ? html`<p class="ap-notice" role="alert" data-agent-error>
                Could not load this agent. ${this.error}
                <button
                  class="ap-link-button"
                  @click=${() => void this.loadData()}
                >
                  Try again
                </button>
              </p>`
            : html`<p class="ap-notice" data-agent-not-found>
                Agent not found. It may have been removed, or you may not have
                access to it.
              </p>`
        }
      </div>`;
    return html`<div class="ap-page">
        ${this.renderPageHeader()} ${this.renderRefusedAttempts()}
        ${this.renderPageFacts()} ${this.renderDesktopEnable()}
        <div
          id="ap-panel"
          role="tabpanel"
          aria-labelledby=${this.pageTab ? 'ap-tab-' + this.pageTab : nothing}
          aria-label=${this.pageTab ? nothing : 'Agent details'}
        >
          ${this.renderPageBody()} ${this.renderCredentialPanel()}
        </div>
      </div>
      ${this.renderDialogs()}`;
  }

  render() {
    if (this.agentId === 'preloop_agent')
      return !isNewConsole()
        ? html`<a href="/console/agents">Agents</a>`
        : html`<builtin-agent-settings
            .tab=${this.builtinTab}
          ></builtin-agent-settings>`;
    if (isNewConsole()) return this.renderConsolePage();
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

    const aggregate =
      this.spendWithheld || !this.classicPermission('view_cost')
        ? null
        : this.aggregate;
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
        ${this.renderRefusedAttempts()} ${this.renderSummaryStrip(aggregate)}
        ${this.renderDesktopEnable()}
        ${
          this.canViewApprovalReadiness &&
          this.activeTab !== 'tools' &&
          this.agent.lifecycle_state === 'active'
            ? html`
                <approval-readiness
                  compact
                  .agentId=${this.agentId}
                  .claudePrompts=${this.isClaudeCode()}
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
        ${this.renderPrivateServers()}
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

            ${this.renderTabBodies()}
          `;
        })()}
      </div>

      ${this.renderDialogs()}
    `;
  }

  private providerAssignments(): TemplateResult | typeof nothing {
    const agent = this.agent;
    if (
      !agent ||
      agent.id !== this.agentId ||
      agent.is_shared ||
      agent.lifecycle_state !== 'active' ||
      (isNewConsole() && this.pageIdentity)
    )
      return nothing;
    if (this.assignmentStatus !== 'ready')
      return this.assignmentStatus === 'checking'
        ? html`<sl-skeleton></sl-skeleton>`
        : html`<p role="status">
            Provider assignments unavailable.
            <sl-button size="small" @click=${() => this.loadData(true)}
              >Check again</sl-button
            >
          </p>`;
    return html`<upstream-connections
      .principalId=${agent.id}
      .focusServer=${this.assignmentTarget}
      .ownerId=${agent.owner_user_id ?? null}
    ></upstream-connections>`;
  }

  /** Both console frames render the open tab here. */
  private renderTabBodies(): TemplateResult {
    if (!this.agent) return html``;
    const allowedModelAliases = this.getAllowedModelAliases();
    const explicitAliases = new Set(
      allowedModelAliases.map((entry) => this.explicitModelAlias(entry))
    );
    return html`
      ${this.activeTab === 'sessions' ? this.renderSessionsTab() : nothing}
      ${
        (this.activeTab === 'tools' || this.activeTab === 'models') &&
        !this.editorContextReady
          ? html`<p role="status">
                ${this.editorContextError || 'Loading governance and model settings…'}
              </p>
              ${this.activeTab === 'tools' && this.editorContextError ? this.providerAssignments() : nothing}`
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
                          What you set here applies to this agent only and
                          replaces the account's defaults.
                        </div>
                      </div>
                    </div>
                  </div>

                  <div
                    class="stat-card"
                    style="display: flex; flex-direction: column; gap: var(--sl-spacing-small); flex-shrink: 0; margin-bottom: var(--sl-spacing-medium);"
                  >
                    <div
                      style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: var(--sl-spacing-medium);"
                    >
                      <div style="flex: 1 1 260px; min-width: 0;">
                        <div
                          class="stat-label"
                          style="display: flex; align-items: center; gap: 6px;"
                        >
                          <sl-icon name="shield-lock"></sl-icon>
                          Native tool approvals
                        </div>
                        <div class="meta-line">
                          Whether this agent's native tool calls (e.g. shell
                          commands, file edits) require human approval, and
                          which route decides. The account default is configured
                          in
                          ${
                            isNewConsole()
                              ? html`<a href="/console/tools/native"
                                    >Native tools</a
                                  >.
                                  ${this.agentId && this.pagePermission('manage_own_agents') && canReviewToolRule(currentConsoleSession()?.permissions) ? html`<a href=${'/console/rules/edit?agent_id=' + encodeURIComponent(this.agentId) + '&back=' + encodeURIComponent(location.pathname + location.search)}>Write a rule for this agent</a>` : nothing}`
                              : html`<a href="/console/tools">Tools</a>.`
                          }
                        </div>
                      </div>
                      <div
                        style="display: flex; align-items: center; flex-wrap: wrap; gap: var(--sl-spacing-small) var(--sl-spacing-medium); max-width: 100%;"
                      >
                        <sl-select
                          aria-label="Native tool approval mode"
                          id="agent-native-tool-approvals-mode"
                          size="small"
                          hoist
                          style="width: 250px; max-width: 100%;"
                          .value=${this.governance.native_tool_approvals ?? ''}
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
                          aria-label="Approval route"
                          id="agent-approval-workflow-select"
                          size="small"
                          hoist
                          style=${
                            this.approvalRouteApplies()
                              ? 'width: 280px; max-width: 100%;'
                              : 'width: 280px; max-width: 100%; opacity: 0.5;'
                          }
                          ?disabled=${!this.approvalRouteApplies()}
                          .value=${this.governance.approval_workflow_id ?? ''}
                          @sl-change=${(e: Event) => {
                            const value = (e.target as HTMLSelectElement).value;
                            this.saveApprovalWorkflowSelection(value || null);
                          }}
                        >
                          <sl-option value="">Account default route</sl-option>
                          ${this.approvalWorkflows.map(
                            (workflow: any) => html`
                              <sl-option value=${workflow.id}>
                                ${routeChoiceLabel(workflow, this.approvalWorkflows, this.routeFacts)}${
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
                    ${this.renderClaudeCodePrompts()}
                    ${
                      this.canViewApprovalReadiness
                        ? html`<approval-readiness
                            .agentId=${this.agentId}
                            .workflowId=${this.governance.approval_workflow_id || ''}
                            .enforced=${this.approvalRouteApplies()}
                            .claudePrompts=${this.isClaudeCode()}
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
                              Approvals are bypassed server-side: Preloop now
                              auto-approves this agent's escalated tool calls
                              without asking anyone. They are still recorded in
                              Approvals, marked auto-approved and excluded from
                              your approval stats, so you keep the audit trail.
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
                                  ? html`The local hook installed at onboarding
                                      still adds a network round-trip to Preloop
                                      on every tool call.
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
                                          <code>--approvals</code>. Or remove
                                          the hook entry by hand: delete the
                                          Preloop PreToolUse entry from
                                          <code>~/.claude/settings.json</code>
                                          (Claude Code), or the Preloop entries
                                          in
                                          <code>~/.cursor/hooks.json</code>
                                          (Cursor) /
                                          <code>~/.codex/hooks.json</code>
                                          (Codex CLI).
                                        </div>
                                      </sl-details>`
                                  : html`This agent is started by you, so there
                                    is no Preloop hook on a machine to remove.`
                              }
                            </sl-alert>
                          `
                        : nothing
                    }
                  </div>

                  ${this.providerAssignments()}
                  ${
                    this.toolLimit
                      ? html`<p class="ap-tool-limit" data-testid="tool-limit">
                          Limited to
                          ${this.toolLimit.sets.join(' and ') || 'its tool set'}.
                          Every call outside it is refused.
                          <a
                            href=${this.tabHref('access')}
                            @click=${(event: MouseEvent) => this.followTab(event, 'access')}
                            >Open access</a
                          >
                        </p>`
                      : this.toolLimitUnknown
                        ? html`<p
                            class="ap-tool-limit"
                            data-testid="tool-limit"
                          >
                            Cannot tell yet which tools this agent may call. Its
                            tool set could not be read, so the counts below are
                            the account's.
                          </p>`
                        : nothing
                  }
                  <tools-editor-component
                    mode="scoped"
                    .toolLimit=${this.toolLimit}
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
              Could not load spend per model (${this.usageError}). The amounts
              below are not current.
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
              <sl-card class="sessions-card" style="width: 100%; --padding: 0;">
                <div class="stack" style="padding: var(--sl-spacing-large);">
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
                          Update the models this agent can use and set monthly
                          spend limits per model.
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
                                this.budgetsDialogJson = this.modelBudgetsText;
                                this.updateBudgetsDialogOpen = true;
                              }}
                            >
                              <sl-icon slot="prefix" name="pencil"></sl-icon>
                              Edit Budgets
                            </sl-button>`
                      }
                    </div>
                  </div>
                  ${
                    this.modelCostVisible() || this.modelCostAccessUnknown()
                      ? nothing
                      : html`<p
                          class="meta-line"
                          data-testid="model-cost-withheld"
                        >
                          Spend per model is not shown to you.
                        </p>`
                  }
                  <div class="stack" style="gap: var(--sl-spacing-medium);">
                    ${this.getDisplayedAgentModels().map((model: string) => {
                      const currentBudgets = this.getParsedModelBudgets();
                      const budget = currentBudgets[model] || {};
                      const isConfiguredModel =
                        model === this.agent?.configured_model_alias;
                      const costVisible = this.modelCostVisible();
                      const usage = costVisible
                        ? this.getUsageForDisplayedModel(model)
                        : null;
                      const modelId = this.getDisplayedModelId(model);
                      const loaded = this.loadedSections.has('usage_by_model');
                      // Spend shows for a model with usage, and as "No use"
                      // for the configured one once the read came back.
                      const spend =
                        costVisible && (usage || (isConfiguredModel && loaded))
                          ? modelSpendOf(usage, true, loaded)
                          : null;
                      const words = spend
                        ? modelSpendWords(spend, formatUsd, formatUsdExact)
                        : null;
                      // A budget is a limit someone set, not usage: shown to
                      // a reader who may see cost or may manage budgets.
                      const budgetLimit =
                        budget.monthly_usd_limit &&
                        (costVisible || this.budgetManager())
                          ? budget.monthly_usd_limit
                          : null;
                      return html`
                        <div
                          class="stat-card"
                          data-model-row=${model}
                          style="display: flex; flex-wrap: wrap; gap: var(--sl-spacing-small) var(--sl-spacing-medium); align-items: center; justify-content: space-between;"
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
                            usage || words || budgetLimit
                              ? html`<div
                                  style="font-size: 0.9em; text-align: right;"
                                  data-model-spend=${spend?.kind ?? 'budget'}
                                >
                                  <!-- Tokens lead the cost here too. -->
                                  ${
                                    usage
                                      ? html`<token-figures
                                            .usage=${usage.token_usage ?? null}
                                          ></token-figures
                                          ><span
                                            style="color: var(--console-meta-color);"
                                          >
                                            ·
                                          </span>`
                                      : ''
                                  }
                                  ${
                                    words
                                      ? html`<span
                                          style="color: var(--sl-color-primary-600); font-weight: 600;"
                                          title=${words.title}
                                          >${words.text}${
                                            spend?.kind === 'amount'
                                              ? ' spent'
                                              : ''
                                          }</span
                                        >`
                                      : ''
                                  }
                                  ${words && budgetLimit ? ' / ' : ''}
                                  ${
                                    budgetLimit
                                      ? html`<span
                                          style="color: var(--sl-color-neutral-600);"
                                          >${html`<span title=${formatUsdExact(budgetLimit)}>${formatUsd(budgetLimit)}</span>`}
                                          budget</span
                                        >`
                                      : ''
                                  }
                                  ${
                                    words?.note
                                      ? html`<span
                                          class="meta-line"
                                          data-model-spend-note
                                          style="display: block;"
                                          >${words.note}</span
                                        >`
                                      : ''
                                  }
                                </div>`
                              : ''
                          }
                        </div>
                      `;
                    })}
                  </div>
                  <div
                    style="margin-top: var(--sl-spacing-large); padding-top: var(--sl-spacing-large); border-top: 1px solid var(--sl-color-neutral-200); display: flex; flex-direction: column; gap: var(--sl-spacing-small);"
                  >
                    <div class="hero-title" id="available-models-title">
                      Available models
                    </div>
                    <div class="meta-line" id="available-models-status">
                      ${
                        (this.governance.allowed_models || []).length === 0
                          ? this.getConfiguredModelBindings().length > 0
                            ? html`No explicit allowlist: this agent uses its
                              configured models (the
                              ${this.getConfiguredModelBindings().length} bound
                              at onboarding or picked in the agent) and nothing
                              else. Check models to replace that default with an
                              explicit list.`
                            : html`Every model is currently allowed: this agent
                              has no configured models yet. Check a model to
                              restrict this agent to selected models only.`
                          : html`This agent may only use the checked models.
                            Claude release aliases include newer versions of the
                            same family. Use a model ID to pin one version.`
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
                        const explicit = explicitAliases.has(alias);
                        const inherited =
                          !explicit &&
                          allowedModelAliases.some((entry) =>
                            newerClaudeRelease(entry, model)
                          );
                        const isChecked = explicit || inherited;
                        return html`
                          <sl-checkbox
                            data-model-allow-toggle=${alias}
                            ?checked=${isChecked}
                            ?disabled=${inherited}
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
                          ? html`<div class="meta-line" style="margin: 0;">
                              No models configured yet. Add one with the model
                              list below.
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
                      Enter comma-separated gateway aliases or model IDs. A
                      Claude model ID keeps the selection exact.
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
              ${
                flagsToolCosts(this.featureFlags)
                  ? html`<div style="margin-top: var(--sl-spacing-large);">
                      <div
                        class="hero-title"
                        style="margin-bottom: var(--sl-spacing-small);"
                      >
                        Expensive tool definitions
                      </div>
                      <tool-cost-flags-panel></tool-cost-flags-panel>
                    </div>`
                  : nothing
              }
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
      ${this.activeTab === 'dashboard' ? this.renderDashboardTab() : nothing}
      ${this.activeTab === 'associated-flows' ? this.renderFlowsTab() : nothing}
      ${this.activeTab === 'notes' ? this.renderNotesTab() : nothing}
      ${this.extensionsOpened ? this.renderExtensions() : nothing}
      ${isNewConsole() ? nothing : this.renderCredentialPanel()}
    `;
  }

  /** Preserve a one-time credential result while switching tabs on this agent. */
  private renderCredentialPanel(): TemplateResult {
    return html`
      ${
        this.credentialsOpened
          ? html`<section
              data-credentials-tab
              ?hidden=${this.activeTab !== 'credentials' || (isNewConsole() && this.pageIdentity)}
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
                          ? this.providerAssignments()
                          : nothing
                      }`
              }
              ${this.renderManualSetup()}
            </section>`
          : nothing
      }
    `;
  }

  /** Owner, budget and tag dialogs, shared by both console frames. */
  private renderDialogs(): TemplateResult {
    return html`
      <!-- Change Owner Dialog -->
      <sl-dialog
        class="owner-dialog"
        label="Change Owner"
        ?open=${this.changeOwnerDialogOpen}
        @sl-after-hide=${(e: Event) => {
          if (e.target === e.currentTarget) {
            this.changeOwnerDialogOpen = false;
            if (!this.actionLoading) this.discardOwnerReview();
            this.returnFocusToMore();
          }
        }}
      >
        <sl-select
          label="Select New Owner"
          value=${this.selectedOwnerUserId || ''}
          ?disabled=${this.ownerChoices !== 'ready'}
          placeholder=${this.ownerChoices === 'loading' ? 'Loading people…' : ''}
          help-text=${this.ownerChoices === 'failed' ? 'Could not load the people. Close this and try again.' : ''}
          @sl-change=${(e: any) => {
            this.selectedOwnerUserId = e.target.value;
            void this.reviewOwner();
          }}
          hoist
        >
          ${this.availableUsers.map(
            (u) => html`
              <sl-option value=${u.id}
                >${memberName(u)}${u.email && !memberName(u).includes(u.email) ? ` (${u.email})` : ''}</sl-option
              >
            `
          )}
        </sl-select>
        ${this.renderOwnerReview()}
        <div slot="footer">
          <sl-button
            variant="primary"
            data-owner-confirm
            ?disabled=${
              this.comparesOwner &&
              (!this.ownerReview ||
                this.ownerReview.loading ||
                this.actionLoading ||
                !!this.ownerReview.error)
            }
            ?loading=${this.comparesOwner && this.actionLoading}
            @click=${() => {
              void this.saveOwnerAssignment();
              // The new console keeps the dialog until the save lands.
              if (!this.comparesOwner) this.changeOwnerDialogOpen = false;
            }}
            >Confirm</sl-button
          >
          <sl-button
            @click=${() => {
              this.changeOwnerDialogOpen = false;
              this.discardOwnerReview();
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
