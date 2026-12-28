import { memberName } from '../../utils/member-name';
import { HomeVisibility } from '../../controllers/home-visibility';
import {
  ClassicPrices,
  priceAdviceStyles,
} from '../../controllers/classic-prices';
import { getNavigation, isNewConsole } from '../../utils/console-preferences';
import '../../components/inbox-needs-you';
import {
  currentConsoleSession,
  matchesConsoleReader,
} from '../../console-session';
import { getConsoleReaderIdentity } from '../../utils/console-auth-identity';
import type { ConsoleReadCache } from '../../console-read-cache';
import { inboxWaiting } from '../../console-inbox-item';
import { isHistoryUnavailable } from '../../utils/history-window';
import {
  canReadModelSpend,
  knownModelSpend,
  modelSpendRefused,
  withoutModelSpend,
} from '../../utils/model-spend';
import { clearOnboardingStep } from '../../utils/cli-install';
import {
  beginOverviewLoad,
  closeOverviewShell,
  type OverviewLoad,
} from '../../utils/overview-bootstrap';
import { REST_API_PREFIX } from '../../api-path';
import { ConsoleStatus } from '../../controllers/console-status';

import { editionOf } from '../../capabilities';
import type { Edition } from '../../api';
import { css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';

import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/progress-bar/progress-bar.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import '../../components/mcp-setup-dialog.ts';
import '../../components/budget-limits-dialog.ts';
import '../../components/activity-feed.ts';
import '../../components/fleet-map-launcher';
import '../../components/inventory-card.ts';
import '../../components/usage-card.ts';
import {
  DEFAULT_USAGE_RANGE,
  USAGE_RANGE_STORAGE_KEY,
  readStoredUsageRange,
} from '../../components/usage-card';
import '../../components/view-header.ts';
import { EXCEPTION_OUTCOMES } from '../../utils/audit-exceptions';
import '../../components/fleet-activity-card.ts';
import '../../components/delivery-card.ts';
import '../../components/compliance-card.ts';
import { getOverviewPulse, type OverviewPulse } from '../../overview-pulse-api';
import {
  getConsoleSnapshotScope,
  readConsoleSnapshot,
  removeConsoleSnapshot,
  writeConsoleSnapshot,
  type ConsoleSnapshotScope,
} from '../../utils/console-snapshot';
import {
  buildComplianceChecks,
  type CheckValue,
} from '../../utils/overview-compliance';
import { isRestrictedTool } from '../../compliance-settings';
import { getExtensionStateCounts } from '../../compliance-api';
import {
  runnerPolicyRequest,
  type RunnerCompliance,
} from '../../api/runner-policy';
import '../../components/relative-time-label.ts';
import {
  ApiError,
  AuthedElement,
  fetchWithAuth,
  onApiCachesInvalidated,
  getAIModels,
  getAIModelsUsageOverview,
  getAccountAgents,
  getAccountGatewayUsageSearch,
  getAccountGatewayUsageSummary,
  getAccountRateLimitReport,
  getAccountRuntimeSessions,
  getApiKeyCount,
  getBudgetPolicies,
  getCostTimeseries,
  BudgetPolicy,
  getFlowExecutions,
  getFlowSummaries,
  getIssueCount,
  getMCPServers,
  getToolsSummary,
  type ToolSummary,
  getTrackers,
  getUsers,
  APPROVAL_DECIDED,
  getDiscoveryCandidates,
  getFeatures,
  getUserProfile,
  hasConsoleIdentity,
  hasPermission,
  onUserProfileRead,
  type UserProfile,
  type UserPermissions,
} from '../../api';
import { holdKillSwitchPoll } from '../../services/kill-switch-store';
import '../../components/preloop-invite-dialog';
import '../../components/preloop-flow-form';
import '../../components/add-ai-model-modal';
import '../../components/preloop-deploy-wizard';
import '../../components/allowance-notice';
import '../../components/next-steps-card';
import { confirmDialog } from '../../components/confirm-dialog';
import {
  getGuidePreference,
  updateGuidePreference,
  type GuidePreference,
  type GuidePreferenceUpdate,
} from '../../guide-api';
import {
  GUIDE_STEPS,
  collapsedGuideSteps,
  retainPinnedSteps,
  guideInputsResolved,
  isOpenStep,
  resolveGuideSteps,
  type GuideInputs,
  type GuideIntent,
  type GuideTarget,
  type ResolvedStep,
} from '../../utils/guide-steps';
import { isSaaS } from '../../brand-config';
import { normalizeObservedSession } from '../../utils/session-observer';
import { getAgentStatusChip } from '../../utils/agent-display';
import {
  attentionItemAnchor,
  deriveAttentionItems,
  type AttentionApproval,
  type AttentionInputs,
  type AttentionItem,
} from '../../utils/attention';
import { loadAttentionInputs } from '../../utils/attention-data';
import { consoleRouteLoaders } from '../../components/console-route-loaders';
import { publishAttentionSummary } from '../../utils/attention-summary';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import type {
  AccountGatewayUsageSummaryResponse,
  AccountRateLimitReportResponse,
  AIModelUsageOverviewItem,
  GatewayTokenUsage,
  GatewayUsageByDay,
  GatewayUsageBySession,
  GatewayUsageByTool,
  GatewayUsageSearchResultItem,
  ManagedAgentSummary,
  RuntimeSessionSummary,
  AIModel,
} from '../../types';
import { parseUTCDate } from '../../utils/date';
import { formatRelativeTime } from '../../components/relative-time-label';
import { sumTokenUsage } from '../../components/token-figures';
import { executionSubjectCss } from '../../utils/execution-subject';
import { usageForOwner } from '../../utils/user-usage';
import {
  agentUsageById,
  mergeGatewaySummaryPreservingBreakdown,
} from '../../utils/gateway-summary';
import {
  pickDefaultModel,
  selectableModels,
} from '../../utils/ai-model-selection';
import type {
  InventoryAgentRow,
  InventoryFlowRow,
  InventoryModelRow,
  InventoryToolRow,
  InventoryUserRow,
  InventoryDeviceRow,
  InventoryTab,
} from '../../components/inventory-card';
import {
  deviceLabel,
  fleetAccess,
  fleetHref,
  getDeviceFleet,
  osLabel,
  runnerStateChip,
  type DeviceFleetDevice,
} from '../../device-fleet-api';
import { userHref } from '../../utils/user-href';
import consoleStyles from '../../styles/console-styles.css?inline';
import {
  normalizeTimeRangeKey,
  resolvePreviousTimeRange,
  resolveTimeRange,
  timeRangePhrase,
  timeRangeShortLabel,
  type TimeRangeKey,
} from '../../utils/time-range';
import {
  usagePeriodBounds,
  usageSeriesGranularity,
  usageSeriesRequest,
  type UsageSeriesGranularity,
} from '../../utils/usage-projection';
import { reducedMotionStyles } from '../../styles/reduced-motion';

/**
 * A user as the admin list returns them: the shared `User` type predates
 * roles being carried on the list, and the Inventory only reads four fields.
 */
interface AccountUser {
  id: string;
  username?: string | null;
  email?: string | null;
  full_name?: string | null;
  is_active?: boolean;
  last_login?: string | null;
  roles?: Array<{ name?: string | null }> | null;
  inherited_roles?: Array<{ name?: string | null }> | null;
}

interface AuditEvent {
  id: string;
  action: string;
  status: string;
  timestamp: string;
  details: Record<string, unknown> | null;
}

interface AuditGroup {
  correlation_id: string | null;
  primary_event: AuditEvent;
  sub_events: AuditEvent[];
  outcome: string;
}

interface GroupedAuditResponse {
  groups: AuditGroup[];
  total: number;
}

/** `GET /audit-logs/overview`: the four audit reads of this page in one. */
interface AuditOverviewResponse {
  events_total: number | null;
  /** True when the server stopped counting at its cap and more match. */
  events_total_capped?: boolean;
  tool_calls_total: number;
  tool_calls_failed: number;
  exceptions: GroupedAuditResponse;
}

interface Tracker {
  id: string;
  name: string;
  type: string;
}

interface MCPServer {
  id: string;
  name: string;
  url: string;
  status: string;
}

/**
 * The server's maximum page for `/flows/executions` (the endpoint clamps
 * `limit` to 100 and takes no start date). The Inventory Flows tab derives its
 * run and failure counts from this one page, so when the page comes back full
 * and its oldest row is still inside the range there may be in-range runs the
 * page never saw — which the card says in the cell title rather than printing
 * a capped number as if it were the range.
 */
const FLOW_EXECUTIONS_PAGE_SIZE = 100;

/**
 * The welcome card needs one row and Audit trail uses the filtered total.
 * Ordering by start skips ranking every session by its most recent usage.
 * Keep the bootstrap manifest in sync. Attention reads its own activity page.
 */
const FOLD_SESSIONS = {
  status: 'all',
  sort: 'started',
  limit: 1,
  includePromptPreviews: false,
} as const;
/**
 * A full reload within this long of the last pulse read keeps its figures:
 * the pulse is a window's counts, not a live feed, and the cards' rows have
 * their own live socket.
 */
const PULSE_REUSE_MS = 60_000;

/** The page of gateway calls the failures card reads on a live refresh. */
const GATEWAY_FAILURES_REFRESH_LIMIT = 25;

/**
 * The page of approval requests the Audit trail line counts decisions from.
 * The endpoint takes no date filter, so a full page means the count is a
 * sample of the range and the line says so in its title.
 */
const APPROVALS_PAGE_SIZE = 100;

/** How long a burst of events on one topic is collected before it is served. */
const REALTIME_DEBOUNCE_MS = 250;

/**
 * The floor between two refreshes of the same topic. `gateway_activity` is
 * published once per model call, so without a floor a single busy agent is a
 * refresh loop.
 */
export const REALTIME_TOPIC_INTERVAL_MS = 10000;

/**
 * Topics a full Overview load already answered. A websocket refresh of one
 * of these, queued while that load was in flight, is the same GET again.
 */
const LOAD_COVERED_TOPIC_KEYS = [
  'gateway',
  'fleet',
  'budget',
  'approvals',
  'flows',
] as const;

/** How often the expensive background reads run while the tab is visible. */
const BACKGROUND_REFRESH_MS = 60000;

type OverviewAgentIdentity = Pick<
  InventoryAgentRow,
  'id' | 'name' | 'kind' | 'status' | 'modelAlias' | 'lastSeenAt'
> &
  Pick<ManagedAgentSummary, 'owner_user_id'>;

type OverviewFlowRun = Pick<
  FlowExecution,
  | 'id'
  | 'flow_id'
  | 'flow_name'
  | 'status'
  | 'start_time'
  | 'end_time'
  | 'failure_category'
  | 'failure_cause'
>;

type OverviewToolUsage = Pick<
  GatewayUsageByTool,
  'tool_name' | 'invocation_count' | 'failed_invocations'
>;

type OverviewInventoryUsage = Pick<
  AccountGatewayUsageSummaryResponse,
  'tool_invocations_truncated'
> & {
  usage_by_model?: Array<
    Omit<
      AccountGatewayUsageSummaryResponse['usage_by_model'][number],
      'estimated_cost'
    > & {
      estimated_cost: number | null;
    }
  >;
  usage_by_tool?: OverviewToolUsage[];
};

type OverviewAgentUsage = Pick<
  AccountGatewayUsageSummaryResponse,
  'usage_by_agent' | 'period_start' | 'period_end'
>;

interface OverviewSnapshots {
  agents: { rows: OverviewAgentIdentity[]; total: number };
  flows: Array<{ id: string; name: string }>;
  models: Array<Pick<AIModel, 'id' | 'name' | 'provider_name'>>;
  tools: Array<Pick<ToolSummary, 'name' | 'source_name' | 'is_enabled'>>;
  runs: OverviewFlowRun[];
  users: {
    rows: Array<Pick<InventoryUserRow, 'id' | 'name' | 'role' | 'lastLoginAt'>>;
    total: number;
  };
  devices: { rows: InventoryDeviceRow[]; total: number };
  usage: OverviewInventoryUsage;
  flowUsage: AccountGatewayUsageSummaryResponse['usage_by_flow'];
  agentUsage: OverviewAgentUsage;
  modelUsage: AIModelUsageOverviewItem[];
  pulse: OverviewPulse;
}

const INVENTORY_IDENTITY_SECTIONS = new Set<keyof OverviewSnapshots>([
  'agents',
  'devices',
  'flows',
  'models',
  'tools',
  'users',
]);

const OVERVIEW_SNAPSHOT_PERMISSIONS: Record<keyof OverviewSnapshots, string> = {
  agents: 'view_agents',
  flows: 'view_flows',
  models: 'view_ai_models',
  tools: 'view_tools',
  runs: 'view_flows',
  users: 'view_users',
  devices: 'view_device_fleet',
  usage: 'view_cost',
  flowUsage: 'view_cost',
  agentUsage: 'view_cost',
  modelUsage: 'view_ai_models',
  pulse: 'view_audit_logs',
};

function overviewSnapshotKey(
  section: keyof OverviewSnapshots,
  range?: string,
  requestStart?: string
): string {
  // Rolling periods intentionally reuse the last measurement. A calendar
  // period must use its start boundary so Monday never paints last week.
  const day =
    range &&
    (range === 'today' || range.startsWith('this-') || range === 'last-month')
      ? (requestStart ?? resolveTimeRange(range).startDate)
      : null;
  return `overview.v1:${section}:${range ?? ''}:${day ?? ''}`;
}

function overviewSnapshotDenied(error: unknown): boolean {
  return (
    isHistoryUnavailable(error) ||
    (error instanceof ApiError && [401, 402, 403].includes(error.status)) ||
    /\b(?:401|402|403)\b|permission/i.test(String(error))
  );
}

function overviewAgentIdentity(
  agent: ManagedAgentSummary
): OverviewAgentIdentity {
  return {
    id: agent.id,
    name: agent.display_name,
    kind: agent.agent_kind || agent.session_source_type || null,
    status: getAgentStatusChip(agent),
    modelAlias: agent.latest_model_alias || agent.configured_model_alias,
    lastSeenAt: agent.last_seen_at || agent.last_activity_at || null,
    owner_user_id: agent.owner_user_id,
  };
}

/**
 * Timestamps for the Overview load, read by the performance spec. Free when
 * nothing is measuring, and never a reason for a failure here.
 */
export function markOverviewTiming(name: string): void {
  try {
    performance.mark(name);
  } catch {
    // performance.mark is unavailable or the buffer is full; timings are
    // diagnostics only.
  }
}

interface FlowExecution {
  id: string;
  flow_id: string;
  flow_name?: string;
  status: string;
  start_time: string;
  end_time: string | null;
  error_message: string | null;
  /** What the run was about, derived from the trigger when it was created.
      Five runs of one flow are otherwise indistinguishable on this card. */
  trigger_subject?: string | null;
  trigger_subject_url?: string | null;
  trigger_event_details?: Record<string, unknown> | null;
  /** Which layer broke a failed run (#361); absent on older servers. */
  failure_category?: string | null;
  failure_cause?: string | null;
}

interface ApprovalRequest {
  id: string;
  tool_name: string;
  status: string;
  requested_at: string;
  resolved_at?: string | null;
  expires_at?: string | null;
  summary?: string | null;
  managed_agent_name?: string | null;
  flow_name?: string | null;
  is_question?: boolean;
}

interface UsageSessionSubject {
  kind: 'agent' | 'flow' | 'session';
  name: string;
  href: string;
}

interface TopModelSubjectGroup {
  groupId: string;
  kind: 'agent' | 'flow' | 'other';
  subject: UsageSessionSubject;
  sessions: GatewayUsageBySession[];
  totalCost: number;
  totalRequests: number;
}

export const NEXT_STEPS_DISMISSED_KEY = 'dashboard_next_steps_dismissed';
export const WELCOME_DISMISSED_KEY = 'dashboard_welcome_dismissed';

/** What the hide confirmation says; it names the switch that undoes it. */
export const HIDE_NEXT_STEPS_DIALOG = {
  title: 'Hide Next steps?',
  message:
    'You can turn them back on in Settings > Appearance > Show Next steps on the Overview.',
  confirmLabel: 'Hide Next steps',
  variant: 'primary',
} as const;

/**
 * The account's seeded operator-note lineage policy: a disabled,
 * rule-carrying builtin `send_note`. Preloop's default, not something
 * anybody configured, so it ticks neither tool step.
 */
function isSeededSendNote(tool: ToolSummary): boolean {
  return (
    tool.name === 'send_note' &&
    tool.source === 'builtin' &&
    !tool.is_enabled &&
    !tool.approval_workflow_id
  );
}

/**
 * The wire formats the model gateway speaks, as URL prefixes.
 */
type GatewayFormat = '/openai/v1' | '/anthropic/v1' | '/google/v1';

/**
 * A read the onboarding prompts are decided on. Until each has answered at
 * least once, nothing on the page asks the reader to set the account up.
 */
type OnboardingInput =
  'agents' | 'sessions' | 'flows' | 'executions' | 'budget' | 'tools';

/**
 * Every read whose failure is tracked: the onboarding inputs, plus the
 * Inventory lists that would otherwise claim "0" after a failed read.
 */
type TrackedRead = OnboardingInput | 'models' | 'users';

/** Budget limits require a policy read. Delivery reports have a separate input. */
const BUDGET_GUIDE_STEPS = new Set(['setup-budget', 'fix-budget']);

/** The permission each tracked read's endpoint requires. */
const TRACKED_READ_PERMISSION: Record<TrackedRead, string> = {
  agents: 'view_agents',
  sessions: 'view_runtime_sessions',
  flows: 'view_flows',
  executions: 'view_flows',
  budget: 'view_cost',
  tools: 'view_tools',
  models: 'view_ai_models',
  users: 'view_users',
};

interface DashboardMetric {
  label: string;
  value: string | number;
  icon: string;
  href?: string;
  tone?: 'primary' | 'neutral' | 'success' | 'warning' | 'danger';
}

/** Permissions that each let the fleet map draw one of its sources. */
const FLEET_MAP_SOURCE_PERMISSIONS = [
  'view_agents',
  'view_ai_models',
  'view_flows',
  'view_users',
  'view_device_fleet',
];

/**
 * What Home shows in its own header for the sections it hosts: the live
 * "Updated" stamp and, when the person may open it, the Fleet map launcher.
 */
export interface BriefingHeaderDetail {
  updatedAt: string | null;
  fleetMap: {
    timeRange: string;
    userId: string;
    instanceAdmin: boolean;
  } | null;
}

/**
 * Whether Delivery has been read and holds nothing for the period. Not
 * loaded, failed and partial reads are never empty.
 */
export function isConfirmedEmptyDelivery(
  pulse: OverviewPulse | null | undefined,
  failed: boolean
): boolean {
  const delivery = pulse?.delivery;
  return !failed && !!delivery && delivery.total === 0 && !delivery.truncated;
}

/** Only an account manager may change the shared definition. */
export function canManageDelivery(
  permissions: UserPermissions,
  destinations: readonly string[] | undefined
): boolean {
  return (
    permissions !== undefined &&
    !!destinations?.includes('delivery') &&
    hasPermission(permissions, 'manage_account')
  );
}

@customElement('dashboard-view')
export class DashboardView extends AuthedElement {
  /**
   * Mounted inside the new Home: the host owns the heading, Needs you and
   * Your plan, so this view renders only the operator sections. The old
   * frame never sets it and keeps today's page, wizard included.
   */
  @property({ type: Boolean }) briefing = false;
  /**
   * Home shows a plan step above the sections. Without one, Home keeps the
   * Next steps checklist so nothing to do goes missing.
   */
  @property({ type: Boolean, attribute: 'plan-shown' }) planShown = false;
  /**
   * Home's six sections replace the operator cards. In this mode the view
   * keeps only what Home has no other home for: Next steps (when no plan
   * step shows), its dialogs, and the header facts (Fleet map, freshness).
   */
  @property({ type: Boolean, attribute: 'steps-only' }) stepsOnly = false;
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state() private loading = true;
  @state() private inboxReady = false;
  @state() private fetchingGatewaySummary = true;
  /**
   * A range change refetches the summary with the old one still on screen.
   * The card dims what it has rather than blanking while the new range
   * arrives, so this is deliberately not `fetchingGatewaySummary`.
   */
  @state() private updatingUsage = false;
  /**
   * The Usage card's chart, from the bounded `/cost/timeseries` rather than
   * the heavy breakdown summary, so it paints with the headline (#1610).
   * `usageSeriesRange` says which range it belongs to.
   */
  @state() private usageSeries: GatewayUsageByDay[] | null = null;
  @state() private usageSeriesGranularity: UsageSeriesGranularity = 'day';
  @state() private usageSeriesRange: TimeRangeKey | null = null;
  /** The range the headline summary on screen was fetched for. */
  private usageSummaryRange: TimeRangeKey | null = null;
  private rangeRevision = 0;
  private usageHeadlineTicket = 0;
  private rangeHeadline: Promise<void> | null = null;
  private usageSeriesInFlight: {
    range: TimeRangeKey;
    revision: number;
  } | null = null;
  @state() private fetchingRecentExecutions = true;
  @state() private fetchingApprovals = true;
  @state() private fetchingAudit = true;
  @state() private fetchingMCPAndTools = true;
  /**
   * Cheap identity lists for the Inventory tabs. Each one is its own
   * request and paints the moment it lands (D32), so a slow models call
   * cannot hide a flows list the page already has. Usage columns have
   * their own flags below.
   */
  @state() private fetchingFlows = true;
  @state() private fetchingModels = true;
  @state() private fetchingTools = true;
  /** Flow executions that fill last-run / runs / failed. */
  @state() private fetchingFlowUsage = true;
  /** `GET /ai-models/overview/usage`, the Models tab's usage. */
  @state() private fetchingModelUsage = true;
  /**
   * The users list is its own request now: it used to wait behind MCP
   * servers, tools, models and API keys in one `Promise.all`, so the Users
   * tab stayed a skeleton until the slowest of the five answered even though
   * the names and roles had arrived first.
   */
  @state() private fetchingUsers = true;
  /**
   * The second, expensive gateway summary (`include_breakdown=true`) that
   * fills the usage columns of the Agents and Users tabs. Separate from
   * `fetchingGatewaySummary`, which is the cheap totals call.
   */
  @state() private fetchingUsageBreakdown = true;
  @state() private error: string | null = null;
  @state() private gatewaySummary: AccountGatewayUsageSummaryResponse | null =
    null;
  // Provenance belongs to the detailed reads, not the lightweight summary
  // whose period metadata advances independently on realtime refreshes.
  @state() private estimateRequest?: OverviewAgentUsage;
  @state() private estimateFailed?: OverviewAgentUsage;
  @state() private gatewayAgentUsage: {
    range: string;
    data: OverviewAgentUsage;
  } | null = null;
  @state() private fetchingAgentUsage = false;
  private flowTabActive = false;
  private flowWindow?: { start: string; range: string; requested: boolean };
  @state() private flowCosts?: OverviewSnapshots['flowUsage'];
  @state() private fetchingFlowCosts = false;
  @state() private gatewayUsageRange: string | null = null;
  @state() private modelUsageRange: string | null = null;
  @state() private modelSpendWithheld = true;
  @state() private modelBreakdown: 'pending' | 'allowed' | 'denied' = 'pending';
  private modelUsageRequest = 0;
  private modelBreakdownRequest = 0;
  /** The window before `gatewayTimeRange`, for the Usage card's delta. */
  @state()
  private priorGatewaySummary: AccountGatewayUsageSummaryResponse | null = null;
  @state() private runtimeSessions: RuntimeSessionSummary[] = [];
  @state() private managedAgents: ManagedAgentSummary[] = [];
  @state() private budgetAgents: ManagedAgentSummary[] = [];
  @state() private gatewayInteractions: GatewayUsageSearchResultItem[] = [];
  @state() private auditGroups: AuditGroup[] = [];
  /** Failures and denials in the range, as the server counts them. */
  @state() private auditExceptionsTotal = 0;
  @state() private trackers: Tracker[] = [];
  @state() private totalIssues = 0;
  @state() private mcpServers: MCPServer[] = [];
  /** The last server-list read failed; the list above is not a fact. */
  @state() private mcpServersUnknown = false;
  @state() private tools: ToolSummary[] = [];
  @state() private flowExecutions: FlowExecution[] = [];
  /** Flow ids and names, so the Inventory lists flows that never ran. */
  @state() private flows: Array<{ id: string; name: string }> = [];
  @state() private flowExecutionsCount = 0;
  @state() private failedExecutionsCount = 0;
  @state() private succeededFlowExecutionsCount = 0;
  @state() private pendingApprovals: ApprovalRequest[] = [];
  @state() private lastUpdatedAt: string | null = null;
  @state() private hasFlows = false;
  @state() private hasAIModels = false;
  @state() private deployModel = '';
  @state() private aiModelsCount = 0;
  @state() private enabledUsersCount = 0;
  /** Active users, kept for the Inventory's Users tab (Cloud/Enterprise). */
  @state() private accountUsers: AccountUser[] = [];
  /**
   * This account's permissions, or null when RBAC is off (OSS, DISABLE_RBAC).
   *
   * `undefined` means the profile has not answered yet; both that and null
   * read as unrestricted, the same way the shell treats them, so a slow or
   * failed profile call never hides something the operator can use.
   */
  @state() private permissions: UserPermissions = undefined;
  @state() private toolCallsCount = 0;
  @state() private failedToolCallsCount = 0;
  @state() private totalFlowsCount = 0;
  @state() private totalAgentsCount = 0;
  @state() private totalRuntimeSessionsCount = 0;
  @state() private gatewayTimeRange: TimeRangeKey = readStoredUsageRange();
  @state() private fetchingBudget = false;
  /**
   * Starts true so Next steps and the welcome wizard stay hidden before the
   * first fold. `!this.loading` used to be the checklist gate; the lists
   * now run next to wave 1, so this flag is what keeps an empty agents
   * array from reading as "the account has nothing".
   */
  @state() private fetchingAgents = true;
  @state() private showSetupDialog = false;
  @state() private showBudgetDialog = false;
  /**
   * Dismissed on this visit, or remembered in `localStorage` (the store
   * before the guide endpoint; see {@link guidePreference}).
   */
  @state() private welcomeCardDismissed = false;
  @state() private nextStepsDismissed = false;
  /**
   * The user's guide state from `GET /guide/me`. `null` when this server
   * has no guide endpoint (404) or the read failed; the page then behaves
   * as before the endpoint existed, from `localStorage`, and writes nothing
   * to the server.
   */
  @state() private guidePreference: GuidePreference | null = null;
  /** True once the guide read has answered, either way. */
  @state() private guideResolved = false;
  /** Next steps is on screen this load; it stays until the next full load. */
  @state() private nextStepsPainted = false;
  /** Hidden or dismissed on this visit, whatever was stored. */
  @state() private nextStepsHiddenNow = false;
  @state() private welcomeDismissedNow = false;
  /**
   * Steps drawn in the collapsed card this load. They keep their row when a
   * later response ticks them done instead of being swapped for another.
   */
  private pinnedSteps = new Map<string, ResolvedStep>();
  /** Guide writes, one after another; see {@link patchGuide}. */
  private guideWrites: Promise<void> = Promise.resolve();
  private guideWritesPending = 0;
  /** A frame is booked to record what Next steps painted. */
  private nextStepsPaintFrame: number | null = null;
  /** The `localStorage` keys are being moved to the server. */
  private legacyMigrationStarted = false;
  /** The automatic close happened before the guide read answered. */
  private legacyWelcomeWritePending = false;
  /** What the get-started wizard deployed, for the hand-over toast. */
  private wizardDeployed: 'agent' | 'flow' | null = null;
  @state() private userManagementEnabled = false;
  /** True once the feature flags have answered, either way. */
  @state() private featuresResolved = false;
  /**
   * Onboarding inputs whose last read failed. A failed read is an unknown,
   * not an empty account: settling it to `[]` drew "Connect your first
   * agent" and Next steps on a populated account until the next refresh
   * took them back.
   */
  @state() private unansweredInputs: ReadonlySet<TrackedRead> = new Set();
  /** Device fleet rows for the Inventory, when this reader may see them. */
  @state() private fleetDevices: DeviceFleetDevice[] = [];
  @state() private fleetDevicesTotal = 0;
  @state() private fetchingDevices = true;
  @state() private canViewFleet = false;
  /** The last fleet read failed; the tab says so instead of "0". */
  @state() private devicesUnavailable = false;
  /** Whether the profile, and with it the permissions, has answered. */
  @state() private profileResolved = false;
  /** The people list started with the fold, for the deferred pass to join. */
  private usersPromise: Promise<void> | null = null;
  /** The audit overview started with the fold, for the deferred pass. */
  private auditOverviewPromise: Promise<AuditOverviewResponse> | null = null;
  /** Rate-limited requests for the gateway row; null when the call failed. */
  @state() private rateLimitReport: AccountRateLimitReportResponse | null =
    null;
  /** Active API keys for the card header; null when we could not count them. */
  @state() private apiKeysCount: number | null = null;
  /** Which wire format the model gateway row is showing a URL for. */
  @state() private gatewayFormat: GatewayFormat = '/openai/v1';

  @state() private aiModels: AIModel[] = [];
  /**
   * Per-model usage for the Inventory Models tab, from the batch overview.
   *
   * One request for every model on the tab. Joining on the model id also
   * removes the alias guessing the tab used to do against the account usage
   * breakdown, which mislabelled any model renamed at the gateway.
   */
  @state() private aiModelOverview: AIModelUsageOverviewItem[] = [];
  @state() private isInviteDialogOpen = false;
  @state() private computeFeatureEnabled = false;
  @state() private edition: Edition = 'oss';
  @state() private isAdmin = false;
  @state() private profileUserId = '';
  private profileAccountId = '';
  private guideLogin: string | null = null;
  private stopGuideProfile?: () => void;
  @state() private guidePermissions: UserPermissions = undefined;
  @state() private ownerEmail = '';

  @state() private budgetPolicies: BudgetPolicy[] = [];
  /** Only a successful read can establish that no limits are configured. */
  @state() private budgetPoliciesReadable = false;
  /**
   * Fleet activity, Delivery and the period half of Compliance, for
   * `pulseRange`. Null while the range on screen has not answered.
   */
  @state() private pulse: OverviewPulse | null = null;
  @state() private pulseRange: TimeRangeKey | null = null;
  @state() private pulseFailed = false;
  /** The pulse request in flight, so a second ask for its range joins it. */
  @state() private pulseInFlight: {
    range: TimeRangeKey;
    promise: Promise<void>;
    ticket: number;
    controller: AbortController;
  } | null = null;
  private pulseTicket = 0;
  /** When the pulse on screen was read (ms since epoch). */
  private pulseReadAt = 0;
  /** The Compliance reads of this load, started with the fold. */
  private compliancePromise: Promise<void> | null = null;
  /** Compliance "now" counts; see `buildComplianceChecks`. */
  @state() private unapprovedExtensions: CheckValue | undefined = null;
  @state() private discoveredNotOnboarded: CheckValue | undefined = null;
  @state() private outsideRequiredRunner: CheckValue | undefined = undefined;
  @state() private runnerPolicyEnabled = false;
  private featuresReady: Promise<unknown> = Promise.resolve();
  /**
   * Inputs for the hero "need attention" count and the side card, fetched
   * through the shared loader rather than reusing the cards' own data: the
   * cards are scoped to what they display (five recent executions, approvals
   * minus the expired ones), and reusing them made the Overview disagree with
   * /console/attention.
   */
  @state() private attentionInputs: AttentionInputs | null = null;
  private attentionSource?: ConsoleReadCache;
  private unsubscribeAttentionReset?: () => void;
  @state()
  private approvalStats = {
    total: 0,
    approved: 0,
    declined: 0,
    expired: 0,
    avgApprovalTime: 0,
  };
  /**
   * When each approval on the last page was decided. The Audit trail line
   * counts the ones inside the page range, so a range change is a filter
   * over what the page already fetched rather than another request.
   */
  @state() private decidedApprovalTimes: string[] = [];
  /** True when that page came back full, so the count is a sample. */
  @state() private approvalsSampled = false;
  /**
   * Audit events recorded in the page range, or null when we have not asked
   * or the ask failed. Never rendered as a zero when it is unknown.
   */
  @state() private auditEventCount: number | null = null;
  @state() private auditEventCountCapped = false;
  /**
   * True while the figures on the Audit trail line are being measured for
   * the range on screen. It covers a range change too, which keeps the
   * other `fetching*` flags false on purpose (the numbers already up stay
   * up while they are replaced), and would otherwise leave last window's
   * sessions and audit events sitting under the new range's label.
   */
  @state() private fetchingAuditTrail = false;

  private unsubscribeRealtime?: () => void;
  private refreshInFlight = false;
  private dashboardLoadGeneration = 0;
  private queuedDashboardRefresh: { preserveLoadingState?: boolean } | null =
    null;
  private topicRefreshesInFlight = new Set<string>();
  private pendingTopicRefreshes = new Map<string, () => Promise<void>>();
  private backgroundRefreshInFlight = false;
  /** When the last full load started, which is what the event gate reads. */
  private lastFetchStartedAt = 0;
  /** One pending timer per topic key, so topics never queue behind each other. */
  private refreshTimers: Record<string, number> = {};
  /** When each topic key last ran, for its 10s floor. */
  private lastTopicRefresh: Record<string, number> = {};
  private backgroundTimer: number | null = null;
  /** The budget fetch, for the parts of the page that do need to wait on it. */
  private budgetReady: Promise<void> = Promise.resolve();
  /** The profile read of the current load; permissions are known after it. */
  private profileReady: Promise<void> = Promise.resolve();
  @state() private snapshots: Partial<OverviewSnapshots> = {};
  private snapshotScope: Promise<ConsoleSnapshotScope | null> =
    Promise.resolve(null);
  private unsubscribeSnapshotReset: (() => void) | null = null;
  private readonly answeredSnapshots = new Map<string, number>();
  /** Memoised attention derivation; see `attentionItems`. */
  private attentionMemo: {
    inputs: AttentionInputs | null;
    items: AttentionItem[];
  } | null = null;

  private formatDate(dateStr: string | null | undefined): string {
    if (!dateStr) return '';
    try {
      const date = parseUTCDate(dateStr);
      return new Intl.DateTimeFormat(undefined, {
        month: 'short',
        day: 'numeric',
        hour: 'numeric',
        minute: '2-digit',
      }).format(date);
    } catch {
      return dateStr;
    }
  }

  private readonly prices = new ClassicPrices(
    () => {
      this.attentionMemo = null;
      this.requestUpdate();
      this.publishAttentionCounts();
    },
    () => this.resetAttention()
  );

  static styles = [
    priceAdviceStyles,
    css`
      .welcome-badge {
        display: block;
        width: 56px;
        height: 56px;
        margin: var(--sl-spacing-small) 0;
        background-color: var(--console-body-color);
        mask: url('/assets/preloop-badge.svg') center / contain no-repeat;
      }
    `,
    reducedMotionStyles,
    css`
      /* One row per plane: name, endpoint, what it did. */
      .plane-row {
        align-items: center;
        column-gap: var(--sl-spacing-small);
        display: grid;
        grid-template-columns: minmax(120px, auto) minmax(0, 1fr) auto;
        padding: var(--sl-spacing-x-small) 0;
      }
      .plane-row + .plane-row {
        border-top: 1px solid var(--console-hairline);
      }
      .plane-name-cell {
        align-items: center;
        display: flex;
        gap: var(--sl-spacing-x-small);
      }
      .plane-name {
        color: var(--sl-color-neutral-900);
        font-size: var(--console-text-body);
      }
      /* Neutral until the plane has served something. Never red: a failure is
         a number on this row, not a broken gateway. */
      .plane-dot {
        background: var(--sl-color-neutral-300);
        border-radius: 50%;
        flex-shrink: 0;
        height: 8px;
        width: 8px;
      }
      .plane-dot.served {
        background: var(--sl-color-success-600);
      }
      /* Status not in yet. A hollow ring says "no answer": a filled neutral
         dot next to "No traffic yet" is a claim, and this row is not making
         one until the summary lands. */
      .plane-dot.pending {
        background: transparent;
        border: 1px solid var(--sl-color-neutral-300);
        box-sizing: border-box;
      }
      /* The metrics cell, the width of the numbers it is waiting for, so the
         row does not resize when they arrive. */
      .plane-stats sl-skeleton {
        --border-radius: var(--sl-border-radius-small);
        display: inline-block;
        height: 0.75rem;
        width: 9ch;
      }
      .plane-endpoint {
        align-items: center;
        display: flex;
        gap: var(--sl-spacing-2x-small);
        min-width: 0;
      }
      .plane-endpoint .server-endpoint {
        display: flex;
        font-family: var(--sl-font-mono);
        font-size: var(--console-text-meta);
        min-width: 0;
        color: var(--sl-color-neutral-700);
      }
      /* The host gives way, the path stays: a middle ellipsis in two spans. */
      .endpoint-head {
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      .endpoint-tail {
        flex-shrink: 0;
        white-space: nowrap;
      }
      /* Every pixel the chrome gives back is a pixel of hostname. */
      .plane-endpoint sl-icon-button::part(base) {
        padding: 2px;
      }
      .plane-endpoint .format-select {
        background: transparent;
        border: 1px solid var(--sl-color-neutral-300);
        border-radius: var(--sl-border-radius-small);
        color: var(--sl-color-primary-600);
        cursor: pointer;
        font-family: inherit;
        font-size: var(--console-text-meta);
        outline: none;
        padding: 1px 4px;
      }
      .plane-docs {
        color: var(--console-meta-color);
        display: flex;
      }
      .plane-stats {
        color: var(--sl-color-neutral-600);
        font-size: var(--console-text-meta);
        font-variant-numeric: tabular-nums;
        text-align: right;
        white-space: nowrap;
      }
      .plane-quiet {
        color: var(--console-meta-color);
      }
      .gateway-header-meta {
        align-items: center;
        color: var(--console-meta-color);
        display: flex;
        font-size: var(--console-text-meta);
        gap: var(--sl-spacing-x-small);
      }
      .gateway-header-meta .key-count {
        min-inline-size: 16ch;
        text-align: end;
      }
      .overview-grid .preparing {
        display: grid;
        gap: var(--sl-spacing-medium);
        padding: var(--sl-spacing-large);
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
      }
      .with-inbox .gateway-card::part(body) {
        min-block-size: 7rem;
        box-sizing: border-box;
      }
      .with-inbox .side-stack > .preparing {
        min-block-size: 14rem;
        box-sizing: border-box;
      }
      .gateway-header-meta > span + span::before {
        content: '· ';
      }
      .connect-first {
        align-items: center;
        display: flex;
        flex-wrap: wrap;
        font-size: var(--console-text-body);
        gap: var(--sl-spacing-small);
        padding: var(--sl-spacing-x-small) 0;
      }
      /* The one exception to "no filled box inside a card": a command you
         are meant to select and copy is a block of input, and it takes the
         page colour so it reads as recessed rather than raised. */
      .connect-command {
        align-items: center;
        background: var(--console-page);
        border: none;
        border-radius: var(--sl-border-radius-medium);
        display: flex;
        gap: var(--sl-spacing-2x-small);
        padding: 0 var(--sl-spacing-2x-small) 0 var(--sl-spacing-x-small);
      }
      .connect-command code {
        font-family: var(--sl-font-mono);
        font-size: 12px;
      }
      /* What the account did, one line under the Inventory box. A hairline
         above it, no fill and no border box: it is a footnote to the box it
         follows, not a fourth card competing with it. */
      .audit-trail {
        align-items: baseline;
        border-top: 1px solid var(--console-hairline);
        color: var(--console-meta-color);
        display: flex;
        flex-wrap: wrap;
        font-size: var(--console-text-meta);
        gap: var(--sl-spacing-x-small);
        padding-top: var(--sl-spacing-small);
      }
      .audit-trail-label {
        color: var(--sl-color-neutral-900);
        font-weight: 600;
      }
      .audit-trail-items {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
        font-variant-numeric: tabular-nums;
      }
      .audit-trail-items a {
        color: var(--console-link-color);
        text-decoration: none;
      }
      .audit-trail-items a:hover {
        text-decoration: underline;
      }
      .audit-trail-items a + a::before {
        color: var(--console-meta-color);
        content: '· ';
      }

      .attention-strip {
        align-items: center;
        /* A translucent mix of one warning token over the card surface reads
           as a tinted band in both themes, instead of an orange block. */
        background: color-mix(
          in srgb,
          var(--sl-color-warning-500) 10%,
          var(--console-surface)
        );
        border: 1px solid
          color-mix(in srgb, var(--sl-color-warning-500) 35%, transparent);
        border-radius: var(--sl-border-radius-medium);
        display: flex;
        flex-wrap: nowrap;
        gap: var(--sl-spacing-small);
        padding: var(--sl-spacing-x-small) var(--sl-spacing-medium);
      }
      .attention-strip-icon {
        color: var(--sl-color-warning-600);
        flex-shrink: 0;
        font-size: 18px;
      }
      .attention-strip-count {
        color: var(--sl-color-warning-800);
        font-weight: 600;
        font-variant-numeric: tabular-nums;
        white-space: nowrap;
      }
      .attention-strip-items {
        flex: 1 1 auto;
        min-width: 0;
        overflow-wrap: anywhere;
        font-size: var(--console-text-body);
        line-height: 1.25rem;
      }
      .attention-chip-link {
        font-weight: 600;
      }
      .attention-action {
        display: inline-block;
        margin-inline-start: 0.5rem;
        font-weight: 500;
      }
      button.attention-action {
        background: none;
        border: 0;
        padding: 0;
        color: var(--console-link-color);
        cursor: pointer;
        font: inherit;
        font-weight: 500;
      }
      button.attention-action:hover {
        text-decoration: underline;
      }
      .attention-strip.critical {
        background: color-mix(
          in srgb,
          var(--sl-color-danger-500) 8%,
          var(--console-surface)
        );
        border-color: color-mix(
          in srgb,
          var(--sl-color-danger-500) 35%,
          transparent
        );
      }
      .attention-strip.critical
        :is(.attention-strip-icon, .attention-strip-count) {
        color: var(--sl-color-danger-700);
      }
      .attention-strip-all {
        color: var(--sl-color-primary-700);
        font-size: var(--console-text-meta);
        margin-left: auto;
        text-decoration: none;
        white-space: nowrap;
      }
      .attention-strip-all:hover {
        text-decoration: underline;
      }
      /* Nothing is wrong, one thing is worth a look: same line, no amber. */
      .attention-strip.low-only {
        background: var(--console-surface);
        border-color: var(--sl-color-neutral-200);
      }
      .attention-strip.low-only .attention-strip-icon {
        color: var(--console-meta-color);
      }
      .attention-strip.low-only .attention-strip-count {
        color: var(--sl-color-neutral-700);
      }
      .header-meta {
        display: inline-flex;
        align-items: center;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
      }
      .updated-at {
        min-inline-size: 15ch;
        color: var(--console-meta-color);
        font-size: var(--sl-font-size-small);
        font-weight: var(--sl-font-weight-normal);
      }
      .capsule-eyebrow {
        color: var(--console-meta-color);
        font-size: var(--sl-font-size-x-small);
        font-weight: 600;
        letter-spacing: 0.04em;
        text-transform: uppercase;
      }
      .budget-track {
        position: relative;
        height: 6px;
        border-radius: 999px;
        background: var(--sl-color-neutral-200);
        overflow: hidden;
      }
      .budget-track-fill {
        position: absolute;
        top: 0;
        bottom: 0;
        left: var(--budget-fill-left, 0%);
        width: var(--budget-fill-width, 0%);
        background: var(--sl-color-success-600);
      }
      .budget-track-fill.success {
        background: var(--sl-color-success-600);
      }
      .budget-track-fill.warning {
        background: var(--sl-color-warning-600);
      }
      .budget-track-fill.danger {
        background: var(--sl-color-danger-600);
      }
      .budget-soft-marker {
        position: absolute;
        top: 0;
        bottom: 0;
        left: var(--budget-soft-position, 0%);
        width: 2px;
        background: var(--sl-color-warning-600);
        box-shadow: 0 0 0 1px var(--console-surface);
      }
      .budget-hard-marker {
        position: absolute;
        top: 0;
        right: 0;
        bottom: 0;
        width: 2px;
        background: var(--sl-color-danger-600);
      }
      /* Compliance-specific styles */
      .compliance-progress {
        margin-top: var(--sl-spacing-medium);
      }
      .compliance-stats {
        display: flex;
        justify-content: space-between;
        margin-bottom: var(--sl-spacing-small);
        font-size: var(--sl-font-size-small);
      }
      /* MCP Server Capsule */
      .mcp-server-capsule {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-medium);
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        background: var(--sl-color-neutral-50);
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: 100px;
        margin-top: var(--sl-spacing-2x-large);
        margin-bottom: var(--sl-spacing-large);
        margin-left: auto;
        margin-right: auto;
        max-width: 600px;
        transition: all 0.2s ease;
      }
      .mcp-server-capsule:hover {
        background: var(--sl-color-neutral-100);
        border-color: var(--sl-color-neutral-300);
      }
      .status-indicator {
        width: 8px;
        height: 8px;
        border-radius: 50%;
        background: var(--sl-color-success-600);
        box-shadow: 0 0 0 2px var(--sl-color-success-100);
        flex-shrink: 0;
      }
      .server-details {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        flex: 1;
        min-width: 0;
      }
      .server-endpoint {
        min-width: 0;
        font-family: monospace;
        font-size: var(--sl-font-size-small);
        color: var(--sl-color-neutral-900);
        font-weight: 500;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
      }
      .server-auth {
        font-size: var(--sl-font-size-x-small);
        color: var(--sl-color-neutral-600);
        padding: 0.125rem 0.5rem;
        background: var(--sl-color-neutral-0);
        border-radius: 12px;
        white-space: nowrap;
        flex-shrink: 0;
      }
      .capsule-link {
        color: var(--sl-color-primary-600);
        text-decoration: none;
        font-size: var(--sl-font-size-small);
        font-weight: 500;
        white-space: nowrap;
        flex-shrink: 0;
        float: right;
      }
      .capsule-link:hover {
        text-decoration: underline;
      }
      /* Phone width: the capsule is a two-row block, not a pill. Row one
         names the endpoint, row two is the thing you came to copy. Without
         this the select and the URL pushed the copy button outside the card. */
      @media (max-width: 640px) {
        .card-header-with-action {
          align-items: flex-start;
          flex-direction: column;
          gap: var(--sl-spacing-2x-small);
        }
        .mcp-server-capsule {
          border-radius: var(--sl-border-radius-medium);
          column-gap: var(--sl-spacing-x-small);
          flex-wrap: wrap;
          row-gap: var(--sl-spacing-x-small);
        }
        .mcp-server-capsule > * {
          min-width: 0;
        }
        /* Leaves room on the same row for the copy button that follows. */
        .server-details {
          flex: 1 1 calc(100% - 3rem);
        }
        .server-details select {
          max-width: 8rem;
        }
      }
      @media (min-width: 1024px) {
        .overview-layout {
          grid-template-columns: 1fr;
        }
      }
      /* Welcome card styles */
      .getting-started-steps {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-medium);
        margin-top: var(--sl-spacing-large);
      }
      .step-item {
        display: flex;
        align-items: flex-start;
        gap: var(--sl-spacing-medium);
        padding: var(--sl-spacing-medium);
        background: var(--sl-color-neutral-0);
        border-radius: var(--sl-border-radius-medium);
      }
      .step-item.completed {
        background: var(--sl-color-success-50);
        border-color: var(--sl-color-success-200);
      }
      .step-icon {
        flex-shrink: 0;
      }
      .step-icon sl-icon {
        font-size: 1.5rem;
      }
      .step-content {
        flex: 1;
      }
      .step-title {
        font-weight: 600;
        margin-bottom: var(--sl-spacing-2x-small);
        color: var(--sl-color-neutral-900);
      }
      .step-description {
        font-size: var(--sl-font-size-small);
        color: var(--sl-color-neutral-600);
        margin-bottom: var(--sl-spacing-small);
      }
      .step-action {
        display: inline-block;
        margin-top: var(--sl-spacing-x-small);
      }
      .progress-overview {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        margin-top: var(--sl-spacing-large);
      }
      .progress-overview sl-progress-bar {
        flex: 1;
      }
      .progress-overview sl-progress-bar::part(base) {
        border: 1px solid rgba(230, 130, 50, 0.35);
      }
      .progress-overview sl-progress-bar::part(indicator) {
        background: var(--gradient-brand);
        position: relative;
        overflow: hidden;
      }
      .progress-overview sl-progress-bar::part(indicator)::after {
        content: '';
        position: absolute;
        top: 0;
        left: -100%;
        width: 100%;
        height: 100%;
        background: linear-gradient(
          90deg,
          transparent,
          rgba(255, 200, 100, 0.15),
          transparent
        );
        animation: shimmer 2.5s infinite;
      }
      @keyframes shimmer {
        0% {
          left: -100%;
        }
        100% {
          left: 100%;
        }
      }
      .progress-text {
        font-size: var(--sl-font-size-small);
        font-weight: 500;
      }
    `,

    unsafeCSS(consoleStyles),
    unsafeCSS(executionSubjectCss),
    css`
      :host {
        display: block;
      }

      .deploy-grid {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: var(--sl-spacing-large);
        margin-bottom: var(--sl-spacing-large);
      }
      .inner-deploy-grid {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: var(--sl-spacing-medium);
        margin-top: var(--sl-spacing-small);
      }
      @media (max-width: 768px) {
        .deploy-grid,
        .inner-deploy-grid {
          grid-template-columns: 1fr;
        }
      }

      /* Overview only: the cards are dense, so a large gap between them read
         as "unrelated sections" and cost a scroll. */
      .dashboard-stack {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-medium);
      }

      /* Two stacks that top-align and never share a row: main (Gateway,
         Inventory, Fleet activity) at 2fr and side (Next steps, Usage,
         Delivery, Compliance) at 1fr, so a tall card on one side never
         opens a gap on the other. The shell's .main-content is the only
         scroller; nothing here scrolls inside itself. */
      .overview-grid {
        align-items: start;
        display: grid;
        gap: var(--sl-spacing-medium);
        grid-template-columns: minmax(0, 2fr) minmax(0, 1fr);
      }
      .main-stack,
      .side-stack {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-medium);
        min-width: 0;
      }
      .slot {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-small);
        min-width: 0;
      }
      /* Only matches a slot written on one line: template whitespace is a
         text node, so a multi-line slot that may be empty is rendered
         conditionally instead (see slot-next). */
      .slot:empty {
        display: none;
      }
      .overview-grid > mcp-setup-dialog,
      .overview-grid > budget-limits-dialog,
      .overview-grid > preloop-invite-dialog {
        position: absolute;
      }
      @media (max-width: 1199px) {
        .overview-grid {
          grid-template-columns: minmax(0, 1fr);
        }
      }
      /* A phone reads the summaries first (Fleet activity, Delivery, Usage,
         Compliance, each opening in place), then Inventory, Gateway and
         Next steps. The stacks dissolve so every card is one flex item; the
         DOM does not move, so Inventory keeps its state across widths, and
         reading-flow makes the keyboard follow the order on screen. */
      @media (max-width: 768px) {
        .overview-grid {
          align-items: stretch;
          display: flex;
          flex-direction: column;
          reading-flow: flex-visual;
        }
        .main-stack,
        .side-stack {
          display: contents;
        }
        .slot-fleet {
          order: 1;
        }
        .slot-delivery {
          order: 2;
        }
        :host([briefing]) .slot-delivery {
          order: 5;
        }
        :host([briefing]) .slot-inventory {
          order: 3;
        }
        :host([briefing]) .slot-usage {
          order: 2;
        }
        .slot-usage {
          order: 3;
        }
        .slot-compliance {
          order: 4;
        }
        .slot-inventory {
          order: 5;
        }
        .slot-gateway {
          order: 6;
        }
        .slot-next {
          order: 7;
        }
        /* Something to fix outranks the summaries. */
        .slot-next.has-fix {
          order: 0;
        }
        /* The dialogs draw nothing in the flow; keep them out of the gaps. */
        .overview-grid > :not(.main-stack):not(.side-stack) {
          order: 8;
        }
      }

      .summary-grid,
      .control-plane-grid,
      .analytics-grid {
        display: grid;
        gap: var(--sl-spacing-medium);
      }

      .summary-grid {
        grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      }

      .control-plane-grid {
        grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
      }

      .analytics-grid {
        grid-template-columns: repeat(2, minmax(0, 1fr));
      }

      .summary-card::part(base),
      .content-card::part(base) {
        height: 100%;
      }

      .welcome-card {
        grid-column: 1 / -1;
        margin-top: var(--sl-spacing-small);
        margin-bottom: var(--sl-spacing-medium);
      }
      .welcome-card::part(base) {
        height: 100%;
        border: none;
        box-shadow: 0 10px 32px rgba(19, 27, 46, 0.04);
      }

      .metric-label,
      .analytics-label,
      .analytics-subtext,
      .step-description,
      .row-meta,
      .summary-item span:last-child,
      .capsule-hint {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
      }

      .metric-value,
      .analytics-value {
        color: var(--sl-color-neutral-900);
        font-weight: 700;
        line-height: 1.1;
      }

      .metric-value {
        font-size: 1.7rem;
        margin-top: var(--sl-spacing-2x-small);
      }

      .metric-subtext {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
        margin-top: var(--sl-spacing-small);
      }

      .analytics-value {
        font-size: 1.35rem;
      }

      .card-header,
      .card-header-with-action,
      .row,
      .row-main,
      .row-meta,
      .welcome-header,
      .step-item,
      .budget-stat,
      .summary-item,
      .mcp-actions {
        display: flex;
      }

      .card-header,
      .card-header-with-action {
        align-items: center;
        justify-content: space-between;
        gap: var(--sl-spacing-small);
      }

      .card-title,
      .welcome-title,
      .step-title,
      .row-primary,
      .capsule-hint strong {
        color: var(--sl-color-neutral-900);
        font-weight: 700;
      }

      .welcome-header {
        justify-content: space-between;
        align-items: center;
        gap: var(--sl-spacing-medium);
      }

      .welcome-title {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        font-size: 1.15rem;
      }

      .welcome-content {
        margin-top: var(--sl-spacing-medium);
        color: var(--sl-color-neutral-700);
      }

      .step-item {
        gap: var(--sl-spacing-medium);
        align-items: flex-start;
      }

      .step-content {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-x-small);
        flex: 1;
      }

      .step-actions {
        display: flex;
        gap: var(--sl-spacing-small);
        flex-wrap: wrap;
        margin-top: var(--sl-spacing-x-small);
      }

      .list,
      .budget-meter,
      .summary-list,
      .mcp-summary {
        display: flex;
        flex-direction: column;
      }

      .list,
      .budget-meter,
      .mcp-summary {
        gap: var(--sl-spacing-small);
      }

      .row {
        flex-direction: column;
        gap: var(--sl-spacing-2x-small);
        padding: var(--sl-spacing-small) 0;
        border-top: 1px solid var(--sl-color-neutral-200);
      }

      .row:first-child {
        border-top: none;
        padding-top: 0;
      }

      .row-main,
      .row-meta,
      .budget-stat,
      .summary-item {
        align-items: center;
        justify-content: space-between;
        gap: var(--sl-spacing-small);
      }

      .row-primary {
        overflow-wrap: anywhere;
      }

      .exceptions-card .card-title {
        display: inline-flex;
        align-items: baseline;
        gap: var(--sl-spacing-x-small);
      }
      .exceptions-count {
        color: var(--sl-color-neutral-600);
        font-weight: 500;
        font-size: var(--sl-font-size-small);
      }
      .exceptions-subtitle {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
        margin: var(--sl-spacing-2x-small) 0 var(--sl-spacing-medium);
      }
      .exception-badges {
        display: inline-flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
        flex-shrink: 0;
      }
      .exception-repeat {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
        font-weight: 600;
      }
      .exception-detail {
        min-width: 0;
        overflow-wrap: anywhere;
      }
      details.exception-detail > summary {
        cursor: pointer;
      }
      .exception-time {
        flex-shrink: 0;
        white-space: nowrap;
      }
      .exceptions-footer {
        margin-top: var(--sl-spacing-small);
        font-size: var(--sl-font-size-small);
      }

      .summary-item strong {
        color: var(--sl-color-neutral-900);
        font-weight: 600;
        text-align: right;
      }

      .row-link,
      .header-link,
      .capsule-link {
        color: var(--sl-color-primary-700);
        text-decoration: none;
      }

      .row-link:hover,
      .header-link:hover,
      .capsule-link:hover {
        text-decoration: underline;
      }

      .summary-list {
        list-style: none;
        padding: 0;
        margin: 0;
        gap: var(--sl-spacing-small);
      }

      .summary-item {
        padding: var(--sl-spacing-2x-small) 0;
        border-top: 1px solid var(--sl-color-neutral-200);
      }

      .summary-item:first-child {
        border-top: none;
        padding-top: 0;
      }

      .server-details {
        min-width: 0;
      }

      .server-endpoint {
        display: block;
        color: var(--sl-color-neutral-900);
        font-family: var(--sl-font-mono);
        font-size: var(--sl-font-size-small);
        overflow-wrap: anywhere;
      }

      .mcp-actions {
        gap: var(--sl-spacing-small);
        align-items: center;
      }

      /* One centered line in a 72px box. An empty card used to take as much
         vertical space as a full one, so a quiet account looked like a broken
         one. */
      @media (max-width: 800px) {
        .card-header,
        .card-header-with-action,
        .row-main,
        .row-meta,
        .summary-item,
        .step-item,
        .welcome-header {
          align-items: flex-start;
          flex-direction: column;
        }

        .summary-item strong {
          text-align: left;
        }

        .analytics-grid {
          grid-template-columns: 1fr;
        }

        .attention-strip {
          flex-wrap: wrap;
        }
        .attention-strip-items {
          flex-basis: 100%;
          order: 1;
        }
        /* Phone: name and numbers on one line, endpoint and copy under it,
           so a 390px row never squeezes the URL into three characters. */
        .plane-row {
          grid-template-columns: auto minmax(0, 1fr);
          row-gap: var(--sl-spacing-2x-small);
        }

        .plane-name-cell {
          grid-column: 1;
          grid-row: 1;
        }

        /* "Model gateway" broken over two lines beside its numbers reads as
           two rows; the numbers wrap instead. */
        .plane-name {
          white-space: nowrap;
        }

        .plane-stats {
          grid-column: 2;
          grid-row: 1;
          white-space: normal;
        }

        .plane-endpoint {
          grid-column: 1 / -1;
          grid-row: 2;
        }
      }
    `,
  ];

  private get guideOnly(): boolean {
    return this.briefing && this.stepsOnly;
  }

  private homeVisibility = new HomeVisibility(this, () => this.startHome());

  protected shouldUpdate(): boolean {
    return !this.homeVisibility.waiting;
  }

  private startHome(): void {
    if (this.briefing && this.stepsOnly && this.planShown) {
      // The launcher needs the profile. A saved plan replaces the checklist
      // and requires no Overview requests or realtime subscription.
      void this.fetchAdminStatus();
      return;
    }
    this.loadDismissedState();
    this.guideLogin = getConsoleReaderIdentity();
    this.stopGuideProfile = onUserProfileRead((user) =>
      this.checkGuideReader(user)
    );
    this.attentionSource = currentConsoleSession()?.cache;
    this.unsubscribeAttentionReset = this.attentionSource?.onDispose(() =>
      this.resetAttention()
    );
    if (!this.guideOnly) this.snapshotScope = getConsoleSnapshotScope();
    this.unsubscribeSnapshotReset = onApiCachesInvalidated(() => {
      this.ownerEmail = '';
      ++this.ownerRequest;
      this.snapshots = {};
      this.resetFlowCosts();
      this.gatewayAgentUsage = null;
      this.estimateFailed = this.estimateRequest = undefined;
      this.fetchingAgentUsage = false;
      this.resetAttention();
      ++this.modelUsageRequest;
      ++this.modelBreakdownRequest;
      this.fetchingModelUsage = false;
      this.modelSpendWithheld = true;
      this.modelBreakdown = 'pending';
      this.aiModelOverview = [];
      this.modelUsageRange = null;
      if (this.guideOnly) return;
      const previous = this.snapshotScope;
      // The API first finishes dropping its coalesced profile. A token refresh
      // can then resume this view's cache if the verified owner still agrees.
      this.snapshotScope = Promise.resolve().then(async () => {
        const [before, after] = await Promise.all([
          previous,
          getConsoleSnapshotScope(),
        ]);
        return before && after?.owner === before.owner ? after : null;
      });
      void this.restoreOverviewSnapshots();
      const scope = this.snapshotScope;
      void scope.then((identity) => {
        if (identity && this.isConnected && this.snapshotScope === scope) {
          this.offerFlowCosts(
            this.getGatewayStartDate(),
            this.gatewayTimeRange
          );
          void this.fetchModelUsage(this.getGatewayStartDate());
          if (!this.briefing || !this.stepsOnly)
            void this.fetchAgentUsage(
              this.getGatewayStartDate(),
              this.gatewayTimeRange
            );
        }
      });
    });
    void this.fetchDashboardData();
    if (!this.guideOnly) {
      void this.restoreOverviewSnapshots();
      this.connectRealtime();
    }
  }

  private ownerRequest = 0;

  /** A profile read elsewhere can narrow the guide before the frame remounts. */
  private checkGuideReader(user: UserProfile): void {
    this.guidePermissions =
      hasConsoleIdentity(user) &&
      matchesConsoleReader(user) &&
      user.id === this.profileUserId &&
      user.account_id === this.profileAccountId &&
      !(Array.isArray(this.permissions) && user.permissions === null)
        ? user.permissions
        : undefined;
  }

  private async fetchAdminStatus() {
    const request = ++this.ownerRequest;
    try {
      const user = await getUserProfile();
      this.isAdmin = user?.is_superuser || false;
      this.profileUserId = String(user?.id ?? '');
      this.profileAccountId = String(user?.account_id ?? '');
      if (request === this.ownerRequest)
        this.ownerEmail = user?.is_account_owner ? user.email || '' : '';
      this.permissions = user?.permissions ?? null;
      this.checkGuideReader(user);
    } catch (error) {
      if (request === this.ownerRequest) this.ownerEmail = '';
      this.profileUserId = this.profileAccountId = '';
      console.error('Failed to fetch user profile:', error);
      this.isAdmin = false;
      this.permissions = null;
    } finally {
      this.profileResolved = true;
    }
  }

  /**
   * Whether this account has teammates to show *and* this operator may see
   * them.
   *
   * `GET /api/v1/users` requires `view_users`, which the system viewer role
   * does not carry. Gating the tab on the licence flag alone put a Users tab
   * in front of a viewer that answered "No teammates yet." after a swallowed
   * 403 - a sentence about the account when the truth was about the reader.
   * Without the permission there is no tab, which is what the sidebar already
   * does with /console/settings/users.
   */
  private get canViewUsers(): boolean {
    return (
      this.userManagementEnabled &&
      hasPermission(this.permissions, 'view_users')
    );
  }

  /**
   * Whether this page will ask for the people list itself. The activity feed
   * asks for the same list to put names on rows, so when the answer is yes it
   * waits for this one instead of making a second identical request.
   */
  private get fetchesUsers(): boolean {
    return (
      hasPermission(this.permissions, 'view_users') &&
      (isSaaS() || this.userManagementEnabled)
    );
  }

  private async fetchFeatures() {
    try {
      const res = await getFeatures();
      this.computeFeatureEnabled = !!res.features?.['compute'];
      this.userManagementEnabled = !!res.features?.['user_management'];
      this.runnerPolicyEnabled = !!res.features?.['runner_requirement_policy'];
      this.edition = editionOf(res);
      return res;
    } catch {
      this.computeFeatureEnabled = false;
      this.edition = 'oss';
      this.userManagementEnabled = false;
      return null;
    } finally {
      this.featuresResolved = true;
    }
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.cancelAttentionPreload();
    this.overviewLoad?.close();
    this.resetFlowCosts();
    ++this.pulseTicket;
    this.pulseInFlight?.controller.abort();
    this.pulseInFlight = null;
    ++this.dashboardLoadGeneration;
    ++this.modelUsageRequest;
    this.modelSpendWithheld = true;
    this.modelBreakdown = 'pending';
    ++this.rangeRevision;
    this.rangeHeadline = null;
    this.snapshots = {};
    this.unsubscribeAttentionReset?.();
    this.unsubscribeAttentionReset = undefined;
    this.stopGuideProfile?.();
    this.stopGuideProfile = undefined;
    this.guideLogin = null;
    this.prices.clear();
    this.attentionSource = undefined;
    this.attentionInputs = null;
    this.attentionMemo = null;
    this.snapshotScope = Promise.resolve(null);
    ++this.ownerRequest;
    this.ownerEmail = '';
    this.unsubscribeSnapshotReset?.();
    this.unsubscribeSnapshotReset = null;
    this.answeredSnapshots.clear();
    this.queuedDashboardRefresh = null;
    this.disconnectRealtime();
    if (this.backgroundTimer !== null) {
      window.clearInterval(this.backgroundTimer);
      this.backgroundTimer = null;
    }
  }

  private async restoreOverviewSnapshots(): Promise<void> {
    // Drop the former whole-dashboard cache, including older unscoped rows.
    try {
      for (let index = sessionStorage.length - 1; index >= 0; index--) {
        const key = sessionStorage.key(index);
        if (key?.startsWith('preloop:dashboard:'))
          sessionStorage.removeItem(key);
      }
    } catch {
      // Storage can be disabled.
    }
    const scope = this.snapshotScope;
    await Promise.all([scope, this.profileReady]);
    if (!this.isConnected || scope !== this.snapshotScope) return;
    await Promise.all([
      this.restoreSnapshot('agents'),
      this.restoreSnapshot('flows'),
      this.restoreSnapshot('models'),
      this.restoreSnapshot('tools'),
      this.restoreSnapshot('runs'),
      this.restoreSnapshot('users'),
      this.restoreRangeSnapshots(),
    ]);
  }

  private async restoreSnapshot<K extends keyof OverviewSnapshots>(
    section: K,
    range?: string
  ): Promise<void> {
    const scopePromise = this.snapshotScope;
    const scope = await scopePromise;
    const key = overviewSnapshotKey(section, range);
    const answered = this.answeredSnapshots.get(key);
    if (
      !this.isConnected ||
      scopePromise !== this.snapshotScope ||
      (range !== undefined && range !== this.gatewayTimeRange) ||
      (answered !== undefined &&
        (range === undefined || answered === this.rangeRevision)) ||
      !hasPermission(this.permissions, OVERVIEW_SNAPSHOT_PERMISSIONS[section])
    )
      return;
    const value = readConsoleSnapshot<OverviewSnapshots[K]>(scope, key);
    if (value === null) return;
    this.snapshots = { ...this.snapshots, [section]: value };
    if (section === 'pulse') markOverviewTiming('overview-pulse-cache-ready');
    if (INVENTORY_IDENTITY_SECTIONS.has(section)) {
      markOverviewTiming(`overview-inventory-${section}-cache-ready`);
    }
  }

  private async restoreRangeSnapshots(): Promise<void> {
    this.snapshots = {
      ...this.snapshots,
      usage: undefined,
      flowUsage: undefined,
      agentUsage: undefined,
      modelUsage: undefined,
      pulse: undefined,
    };
    const range = this.gatewayTimeRange;
    await Promise.all([
      this.restoreSnapshot('usage', range),
      this.restoreSnapshot('flowUsage', range),
      this.restoreSnapshot('agentUsage', range),
      this.restoreSnapshot('modelUsage', range),
      this.restoreSnapshot('pulse', range),
    ]);
  }

  private saveSnapshot<K extends keyof OverviewSnapshots>(
    section: K,
    value: OverviewSnapshots[K] | null,
    range?: string,
    requestStart?: string
  ): void {
    if (!this.isConnected) return;
    const key = overviewSnapshotKey(section, range, requestStart);
    if (
      value !== null &&
      !this.answeredSnapshots.has(key) &&
      INVENTORY_IDENTITY_SECTIONS.has(section)
    ) {
      markOverviewTiming(`overview-inventory-${section}-list-ready`);
    }
    this.answeredSnapshots.set(key, this.rangeRevision);
    if (this.snapshots[section] !== undefined) {
      this.snapshots = { ...this.snapshots, [section]: undefined };
    }
    const scopePromise = this.snapshotScope;
    void scopePromise.then((scope) => {
      if (scopePromise !== this.snapshotScope) return;
      if (value === null) removeConsoleSnapshot(scope, key);
      else writeConsoleSnapshot(scope, key, value);
    });
  }

  private loadDismissedState(): void {
    try {
      this.welcomeCardDismissed =
        localStorage.getItem(WELCOME_DISMISSED_KEY) === 'true';
      this.nextStepsDismissed =
        localStorage.getItem(NEXT_STEPS_DISMISSED_KEY) === 'true';
    } catch {
      // Blocked storage: nothing was remembered, so nothing is dismissed.
    }
  }

  /**
   * The get-started card takes the whole page, so it is the loudest
   * onboarding prompt the console has and the last one allowed to guess.
   * Neither the card nor the wizard inside it paints before
   * {@link onboardingResolved}: empty lists on first paint are not "not
   * onboarded", and the wizard also fires a second `GET /ai-models` next to
   * {@link fetchModelsList} when it mounts.
   */
  private get showWelcomeCard(): boolean {
    return (
      !this.briefing &&
      this.guideResolved &&
      !this.welcomeDismissed &&
      this.onboardingResolved &&
      !this.isOnboarded
    );
  }

  /**
   * The server's guide state is authoritative once its `localStorage` keys
   * have been moved there; until then a key still set counts as well.
   */
  private get legacyKeysCount(): boolean {
    return !this.guidePreference || !this.guidePreference.legacy_migrated;
  }

  private get welcomeDismissed(): boolean {
    return (
      this.welcomeDismissedNow ||
      Boolean(this.guidePreference?.welcome_dismissed) ||
      (this.legacyKeysCount && this.welcomeCardDismissed)
    );
  }

  private get nextStepsHidden(): boolean {
    return (
      this.nextStepsHiddenNow ||
      Boolean(this.guidePreference?.next_steps_hidden) ||
      (this.legacyKeysCount && this.nextStepsDismissed)
    );
  }

  private get mountDeployWizard(): boolean {
    return this.showWelcomeCard;
  }

  /**
   * True once every request {@link isOnboarded} reads has answered.
   *
   * Empty arrays before their lists land are not "the account has nothing":
   * gating on them printed "Connect your first agent" and the get-started
   * wizard on the first frame of an account with fifty agents, then took
   * both back a beat later. Nothing that asks the reader to onboard is drawn
   * until agents, flows and their runs have all resolved, so no prompt on
   * this page is ever retracted by a later response (DESIGN.md, Next steps
   * and the flash it used to cause).
   */
  private get onboardingResolved(): boolean {
    return (
      !this.fetchingAgents &&
      !this.fetchingFlows &&
      !this.fetchingRecentExecutions &&
      !this.unansweredInputs.has('agents') &&
      !this.unansweredInputs.has('sessions') &&
      !this.unansweredInputs.has('flows') &&
      !this.unansweredInputs.has('executions')
    );
  }

  /**
   * True once the lists the checklist reads (agents, flows and their runs,
   * tools, people where user management is on) plus budget policies and the
   * feature flags have all answered. Usage columns are not an input: an
   * account with agents is finished with "Onboard an agent" whether or not
   * this month's spend has arrived yet.
   */
  private get nextStepsInputsResolved(): boolean {
    return (
      this.onboardingResolved &&
      // Live budget events and range changes refresh the policies. A failed
      // refresh keeps the last policies, so the painted checklist can keep
      // using them without unmounting and losing its expanded state.
      (this.nextStepsPainted ||
        (!this.fetchingBudget && !this.unansweredInputs.has('budget'))) &&
      !this.fetchingTools &&
      // "Connect a tool" reads the server list from the slower second pass.
      !this.fetchingMCPAndTools &&
      !this.unansweredInputs.has('tools') &&
      this.featuresResolved &&
      // The invite step reads the people list, so a checklist that offers it
      // waits for that list too rather than ticking the row a beat later.
      (!this.userManagementEnabled ||
        (!this.fetchingUsers && !this.unansweredInputs.has('users')))
    );
  }

  /** The server stores the guide; false on a 404 and after a failed read. */
  private get guideOnServer(): boolean {
    return this.guidePreference !== null;
  }

  private async loadGuidePreference(): Promise<void> {
    try {
      this.guidePreference = await getGuidePreference();
    } catch (error) {
      console.error('Failed to load the guide state:', error);
      this.guidePreference = null;
    } finally {
      this.guideResolved = true;
      if (this.legacyWelcomeWritePending) {
        this.legacyWelcomeWritePending = false;
        if (!this.guideOnServer) this.dismissWelcomeCard();
      }
    }
  }

  /**
   * Send one change and keep the answer. The change is applied locally
   * first, so the page does not wait on the write; a failed write is logged
   * and the next load reads the server's state again.
   */
  private patchGuide(patch: Partial<GuidePreferenceUpdate>): Promise<void> {
    if (this.guidePreference) {
      this.guidePreference = { ...this.guidePreference, ...patch };
    }
    // One write at a time. `skipped_steps` replaces the whole map, so two
    // skips in flight could land in either order and lose one; each write
    // therefore sends the map as it stands when it leaves, not when it was
    // queued, and a response is kept only when no newer write is waiting.
    this.guideWritesPending += 1;
    const send = () => {
      const body =
        'skipped_steps' in patch && this.guidePreference
          ? { ...patch, skipped_steps: this.guidePreference.skipped_steps }
          : patch;
      return updateGuidePreference(body).then(
        (saved) => {
          if (saved && this.isConnected && this.guideWritesPending === 1) {
            this.guidePreference = saved;
          }
        },
        (error) => console.error('Failed to save the guide state:', error)
      );
    };
    this.guideWrites = this.guideWrites
      .then(send)
      .finally(() => (this.guideWritesPending -= 1));
    return this.guideWrites;
  }

  private disconnectRealtime(): void {
    this.unsubscribeRealtime?.();
    this.unsubscribeRealtime = undefined;
    this.pendingTopicRefreshes.clear();
    for (const key of Object.keys(this.refreshTimers)) {
      window.clearTimeout(this.refreshTimers[key]);
      delete this.refreshTimers[key];
    }
  }

  /**
   * The X on the card. With the guide on the server it asks first and names
   * the switch that brings the card back; without it (an older server) the
   * card is hidden in this browser as before, because there is no switch to
   * name.
   */
  private async hideNextSteps(): Promise<void> {
    if (!this.guideOnServer) {
      this.nextStepsDismissed = true;
      if (this.guideOnly) this.disconnectRealtime();
      try {
        localStorage.setItem(NEXT_STEPS_DISMISSED_KEY, 'true');
      } catch {
        // Private mode: the card stays hidden for this session only.
      }
      return;
    }
    if (!(await confirmDialog({ ...HIDE_NEXT_STEPS_DIALOG }))) return;
    this.nextStepsHiddenNow = true;
    if (this.guideOnly) this.disconnectRealtime();
    await this.patchGuide({ next_steps_hidden: true });
  }

  /**
   * Close the get-started takeover. `remember` is false for the automatic
   * close once agents exist: the takeover would not show for them anyway,
   * so writing it down cost a request on every load.
   */
  private dismissWelcomeCard(
    options: { remember?: boolean; intent?: GuideIntent } = {}
  ): void {
    clearOnboardingStep();
    const remember = options.remember ?? true;
    this.welcomeDismissedNow = true;
    if (!remember && !this.guideResolved) {
      // Not known yet whether this server keeps the guide; the key is
      // written once the read says it does not.
      this.legacyWelcomeWritePending = true;
      return;
    }
    if (this.guideOnServer) {
      if (!remember) return;
      const patch: Partial<GuidePreferenceUpdate> = { welcome_dismissed: true };
      if (options.intent && !this.guidePreference?.intent) {
        patch.intent = options.intent;
      }
      void this.patchGuide(patch);
      return;
    }
    this.welcomeCardDismissed = true;
    // Always remembered. The takeover replaces the whole Overview, so a
    // dismissal that only lasted the visit brought it back full-screen on
    // every return for an admin who starts with policies, models or teams
    // and onboards agents later. The Next steps card still tracks progress.
    try {
      localStorage.setItem(WELCOME_DISMISSED_KEY, 'true');
    } catch {
      // Private mode: dismissed for this visit only.
    }
  }

  /**
   * Move the two browser-only dismissals to the server, once.
   *
   * Only when a key is set: an empty browser has nothing to move, and a
   * cold load must not write. It waits for the card's inputs, because a
   * write closes the Overview's bootstrap stream and this one would cancel
   * reads still in flight. The keys already count locally in the meantime.
   */
  private maybeMigrateLegacyDismissals(): void {
    const pref = this.guidePreference;
    if (!pref || pref.legacy_migrated || this.legacyMigrationStarted) return;
    if (!this.nextStepsInputsResolved || !guideInputsResolved(this.guideInputs))
      return;
    const stored = (key: string) => {
      try {
        return localStorage.getItem(key) === 'true';
      } catch {
        return false;
      }
    };
    const nextSteps = stored(NEXT_STEPS_DISMISSED_KEY);
    const welcome = stored(WELCOME_DISMISSED_KEY);
    if (!nextSteps && !welcome) return;
    this.legacyMigrationStarted = true;
    const patch: Partial<GuidePreferenceUpdate> = { legacy_migrated: true };
    if (nextSteps) patch.next_steps_hidden = true;
    if (welcome) patch.welcome_dismissed = true;
    void updateGuidePreference(patch).then(
      (saved) => {
        if (!saved) return;
        try {
          localStorage.removeItem(NEXT_STEPS_DISMISSED_KEY);
          localStorage.removeItem(WELCOME_DISMISSED_KEY);
        } catch {
          // Blocked storage: the server copy wins from now on anyway.
        }
        if (this.isConnected) this.guidePreference = saved;
      },
      (error) => {
        this.legacyMigrationStarted = false;
        console.error('Failed to move the Next steps dismissals:', error);
      }
    );
  }

  /**
   * Record the rows Next steps put on screen, on the next frame.
   *
   * Not during render: an answered flag and the list it answers land a few
   * microtasks apart, so a render in between can see an empty agents list.
   * That render never reaches the screen, but pinning from it would keep
   * "Onboard an agent" on an account that has agents. By the frame, the
   * state is what the reader actually sees.
   */
  private scheduleNextStepsPaint(): void {
    if (this.nextStepsPaintFrame !== null) return;
    this.nextStepsPaintFrame = requestAnimationFrame(() => {
      this.nextStepsPaintFrame = null;
      const view = this.nextStepsView;
      if (!view || !this.isConnected) return;
      for (const step of view.collapsed) this.pinnedSteps.set(step.id, step);
      // From now until the next full load the card stays (nextStepsView).
      this.nextStepsPainted = true;
    });
  }

  protected willUpdate(changed: Map<PropertyKey, unknown>): void {
    super.willUpdate(changed);
    if (!this.canGuideBudgets) {
      for (const id of BUDGET_GUIDE_STEPS) this.pinnedSteps.delete(id);
    }
  }

  protected updated(changed: Map<PropertyKey, unknown>): void {
    super.updated?.(changed);
    if (
      this.briefing &&
      [
        'lastUpdatedAt',
        'profileResolved',
        'permissions',
        'isAdmin',
        'profileUserId',
        'gatewayTimeRange',
      ].some((key) => changed.has(key))
    )
      this.dispatchEvent(
        new CustomEvent<BriefingHeaderDetail>('briefing-header', {
          detail: {
            updatedAt: this.lastUpdatedAt,
            fleetMap: this.canOpenFleetMap
              ? {
                  timeRange: this.gatewayTimeRange,
                  userId: this.profileUserId,
                  instanceAdmin: this.isAdmin,
                }
              : null,
          },
        })
      );
    if (this.stepsOnly && this.briefing) {
      const shown = !!this.shadowRoot?.querySelector('next-steps-card');
      if (shown !== this.stepsShown) {
        this.stepsShown = shown;
        this.dispatchEvent(
          new CustomEvent('briefing-steps', { detail: shown })
        );
      }
    }
    if (this.shadowRoot?.querySelector('next-steps-card')) {
      this.scheduleNextStepsPaint();
    }
    this.maybeMigrateLegacyDismissals();
  }

  /**
   * One subscription per topic, each mapped to the smallest refresh that can
   * answer it.
   *
   * Every topic used to run the whole page again: 24 requests, and
   * `gateway_activity` is published once per model call, so one agent working
   * turned an open Overview into a refresh loop against the API. A topic now
   * costs at most the handful of requests that topic can change, at most once
   * every REALTIME_TOPIC_INTERVAL_MS. The attention inputs and the usage
   * breakdown are not on this path at all; they are on the visible-tab timer
   * below.
   */
  private connectRealtime(): void {
    const routes: Array<{
      topic: string;
      /** Topics that change the same data share a key and a floor. */
      key: string;
      run: () => Promise<void>;
    }> = [
      {
        topic: 'gateway_activity',
        key: 'gateway',
        run: () => this.refreshGatewayFold(),
      },
      {
        topic: 'runtime_sessions',
        key: 'fleet',
        run: () => this.refreshFleet(),
      },
      { topic: 'managed_agents', key: 'fleet', run: () => this.refreshFleet() },
      {
        topic: 'approvals',
        key: 'approvals',
        run: () => this.refreshPendingApprovals(),
      },
      {
        topic: 'flow_executions',
        key: 'flows',
        run: () => this.refreshFlowRuns(),
      },
      {
        topic: 'budget_health',
        key: 'budget',
        run: () => this.fetchBudgetSummary(),
      },
    ];
    // Not subscribed: `audit` (the feed ingests the event itself and the
    // exceptions card is on the background timer) and `system:authenticated`
    // (the initial fetch has already run by the time it arrives).
    const unsubscribers = routes
      .filter(
        ({ key }) =>
          !this.guideOnly || (key !== 'gateway' && key !== 'approvals')
      )
      .map((route) =>
        unifiedWebSocketManager.subscribe(route.topic, () =>
          this.scheduleTopicRefresh(route.key, route.run)
        )
      );
    const onDecision = (): void => {
      if (currentConsoleSession()?.enabled)
        this.scheduleTopicRefresh('approvals', () =>
          this.refreshPendingApprovals()
        );
    };
    const resume = () => {
      if (!document.hidden) this.flushPendingTopicRefreshes();
    };
    document.addEventListener('visibilitychange', resume);
    if (!this.guideOnly) window.addEventListener(APPROVAL_DECIDED, onDecision);
    this.unsubscribeRealtime = () => {
      document.removeEventListener('visibilitychange', resume);
      window.removeEventListener(APPROVAL_DECIDED, onDecision);
      for (const unsubscribe of unsubscribers) {
        unsubscribe();
      }
    };
    void unifiedWebSocketManager.connect();
    if (this.guideOnly) return;

    // The two expensive reads (attention inputs, usage breakdown) are worth
    // a minute of staleness and nothing more; a hidden tab is worth nothing.
    this.backgroundTimer = window.setInterval(() => {
      if (document.visibilityState !== 'visible') return;
      void this.refreshBackgroundInputs();
    }, BACKGROUND_REFRESH_MS);
  }

  /**
   * Run one topic's refresher, coalesced and rate limited.
   *
   * Events arriving while a run is scheduled are the same news, so they are
   * dropped rather than queued; a topic that has just run waits out the rest
   * of its floor instead of running again.
   */
  private scheduleTopicRefresh(key: string, run: () => Promise<void>): void {
    const hidden = () =>
      document.hidden && (key === 'fleet' || key === 'gateway');
    if (
      hidden() ||
      this.refreshInFlight ||
      this.backgroundRefreshInFlight ||
      this.topicRefreshesInFlight.has(key)
    ) {
      // Keep one trailing refresh: an event may describe a change made after
      // the in-flight read started, but never needs another concurrent read.
      this.pendingTopicRefreshes.set(key, run);
      return;
    }
    if (this.refreshTimers[key] !== undefined) {
      return;
    }
    const sinceLast = Date.now() - (this.lastTopicRefresh[key] || 0);
    const delay = Math.max(
      REALTIME_DEBOUNCE_MS,
      5000 - (Date.now() - this.lastFetchStartedAt),
      (key === 'fleet' ? 30_000 : REALTIME_TOPIC_INTERVAL_MS) - sinceLast
    );
    this.refreshTimers[key] = window.setTimeout(() => {
      delete this.refreshTimers[key];
      if (hidden() || this.refreshInFlight || this.backgroundRefreshInFlight) {
        this.pendingTopicRefreshes.set(key, run);
        return;
      }
      this.topicRefreshesInFlight.add(key);
      this.lastTopicRefresh[key] = Date.now();
      void run()
        .then(() => {
          this.lastUpdatedAt = new Date().toISOString();
        })
        .catch((error) => {
          console.error(
            `Failed to refresh ${key} from a realtime event`,
            error
          );
        })
        .finally(() => {
          this.topicRefreshesInFlight.delete(key);
          this.flushPendingTopicRefreshes();
        });
    }, delay);
  }

  /**
   * Start the topic floor when a slow load's data is finally in hand.
   *
   * Measuring the floor from the start of the load does not help. Audit
   * overview holds the load open for longer than {@link
   * REALTIME_TOPIC_INTERVAL_MS}, so the floor has expired by the time the
   * load ends and every queued topic refresh fires at the debounce. Those
   * second GETs start after the first has finished, which in-flight dedupe
   * cannot collapse. A short response memo cannot stand in for that wave
   * either: the refresh belongs a full interval later, and by then a memo
   * would be serving a body from before the events, and `/cost/timeseries`
   * would miss it anyway because its end date is "now". Stamping the floor
   * at the end coalesces the wave into one refresh per topic after the
   * interval, outside the cold load.
   */
  private armTopicFloorAfterLongLoad(): void {
    if (Date.now() - this.lastFetchStartedAt < REALTIME_TOPIC_INTERVAL_MS) {
      return;
    }
    const now = Date.now();
    for (const key of LOAD_COVERED_TOPIC_KEYS) {
      this.lastTopicRefresh[key] = now;
    }
  }

  private flushPendingTopicRefreshes(): void {
    if (!this.isConnected) {
      this.pendingTopicRefreshes.clear();
      this.queuedDashboardRefresh = null;
      return;
    }
    if (
      this.queuedDashboardRefresh &&
      !this.refreshInFlight &&
      !this.backgroundRefreshInFlight &&
      this.topicRefreshesInFlight.size === 0
    ) {
      const options = this.queuedDashboardRefresh;
      this.queuedDashboardRefresh = null;
      void this.fetchDashboardData(options);
    }
    const pending = [...this.pendingTopicRefreshes];
    this.pendingTopicRefreshes.clear();
    for (const [key, run] of pending) this.scheduleTopicRefresh(key, run);
  }

  /** What a gateway call can change: the totals, the deltas, the failures. */
  private async refreshGatewayFold(): Promise<void> {
    const revision = this.rangeRevision;
    const ticket = ++this.usageHeadlineTicket;
    const range = this.gatewayTimeRange;
    const startDateStr = this.getGatewayStartDate();
    const priorWindow = this.getPriorGatewayWindow();

    const load = ['/console', '/console/'].includes(window.location.pathname)
      ? beginOverviewLoad(
          {
            start_date: startDateStr,
            prior_start: priorWindow.startDate,
            prior_end: priorWindow.endDate,
            now: new Date().toISOString(),
          },
          'gateway'
        )
      : null;
    this.overviewLoad = load;
    try {
      const [summary, priorSummary, rateLimitReport, interactions] =
        await Promise.all([
          this.catchWith403Handling(
            getAccountGatewayUsageSummary({
              startDate: startDateStr,
              includeBreakdown: false,
            }),
            null
          ),
          this.catchWith403Handling(
            getAccountGatewayUsageSummary({
              startDate: priorWindow.startDate,
              endDate: priorWindow.endDate,
              includeBreakdown: false,
            }),
            null
          ),
          this.catchWith403Handling(
            getAccountRateLimitReport({
              startDate: startDateStr,
              includeBreakdown: false,
            }),
            null
          ),
          this.catchWith403Handling(
            getAccountGatewayUsageSearch({
              limit: GATEWAY_FAILURES_REFRESH_LIMIT,
              startDate: startDateStr,
            }),
            { items: [] } as unknown as Awaited<
              ReturnType<typeof getAccountGatewayUsageSearch>
            >
          ),
        ]);
      if (
        !this.isConnected ||
        revision !== this.rangeRevision ||
        ticket !== this.usageHeadlineTicket
      )
        return;
      void this.loadUsageSeries(range, { force: true });
      // Merge, never replace: the breakdown on screen came from a heavier
      // request that this one does not make.
      this.gatewaySummary = mergeGatewaySummaryPreservingBreakdown(
        this.gatewayUsageRange === range ? this.gatewaySummary : null,
        summary
      );
      if (this.gatewayUsageRange !== range) this.gatewayUsageRange = null;
      this.priorGatewaySummary = priorSummary;
      this.fetchingGatewaySummary = false;
      this.settleUsageUpdate({ summary: range });
      this.loading = false;
      this.rateLimitReport = rateLimitReport;
      this.gatewayInteractions = interactions.items || [];
    } finally {
      load?.close();
      if (this.overviewLoad === load) this.overviewLoad = null;
    }
  }

  /** What a session or agent event can change. */
  private async refreshFleet(): Promise<void> {
    const [runtimeSessions, managedAgents] = await Promise.all([
      // Only the Classic welcome card needs evidence of a past session.
      this.guideOnly
        ? undefined
        : this.readOnboardingInput(
            'sessions',
            getAccountRuntimeSessions({
              ...FOLD_SESSIONS,
              startDate: this.getGatewayStartDate(),
            }),
            { items: [] } as unknown as Awaited<
              ReturnType<typeof getAccountRuntimeSessions>
            >
          ),
      this.readOnboardingInput(
        'agents',
        getAccountAgents({ status: 'all', limit: 100 }),
        { items: [], total: 0 } as unknown as Awaited<
          ReturnType<typeof getAccountAgents>
        >
      ),
    ]);
    // A failed read keeps the sessions and agents already on screen.
    if (runtimeSessions) {
      this.runtimeSessions = runtimeSessions.items || [];
      this.totalRuntimeSessionsCount =
        runtimeSessions.total ?? this.runtimeSessions.length;
    }
    if (managedAgents) this.applyAgentsList(managedAgents);
  }

  /** What an approval event can change. */
  private async refreshPendingApprovals(): Promise<void> {
    const pending = await this.catchWith403Handling(
      this.fetchApprovalRequests('pending', 100),
      [] as ApprovalRequest[]
    );
    this.pendingApprovals = pending.filter((approval) =>
      this.isUnexpiredPendingApproval(approval)
    );
  }

  /** What a flow execution event can change. */
  private async refreshFlowRuns(): Promise<void> {
    const [flows, flowExecutions] = await Promise.all([
      this.readOnboardingInput('flows', getFlowSummaries(), [] as any[]),
      this.readOnboardingInput(
        'executions',
        getFlowExecutions({
          part: this.guideOnly ? 'page' : undefined,
          limit: FLOW_EXECUTIONS_PAGE_SIZE,
        }),
        [] as FlowExecution[]
      ),
    ]);
    if (flows) this.applyFlows(flows);
    if (flowExecutions) this.applyFlowExecutions(flowExecutions);
  }

  /**
   * The reads that are too expensive for an event: the 30-day attention
   * breakdown and the selected range's breakdown. Once a minute, and only
   * while somebody is looking.
   */
  private async refreshBackgroundInputs(): Promise<void> {
    if (
      this.refreshInFlight ||
      this.backgroundRefreshInFlight ||
      this.topicRefreshesInFlight.size > 0
    )
      return;
    this.backgroundRefreshInFlight = true;
    try {
      const startDateStr = this.getGatewayStartDate();
      await this.refreshUsageBreakdown(startDateStr);
      await this.refreshAttentionInputs();
      await this.refreshAuditExceptions();
      this.lastUpdatedAt = new Date().toISOString();
    } finally {
      this.backgroundRefreshInFlight = false;
      this.flushPendingTopicRefreshes();
    }
  }

  /**
   * The lower bound of the window the Usage card is showing. The math is
   * shared with Cost, API usage and the model detail page (`utils/time-range`)
   * so the same nominal "30d" is the same 30 days everywhere: this page used
   * to step back one calendar month, which is 28 to 31 days depending on the
   * date, and its totals disagreed with its siblings.
   */
  private getGatewayStartDate(): string {
    return (
      resolveTimeRange(this.gatewayTimeRange).startDate ??
      new Date().toISOString()
    );
  }

  /** The same boundary as `getGatewayStartDate()`, as epoch milliseconds. */
  private getGatewayStartMs(): number {
    return parseUTCDate(this.getGatewayStartDate()).getTime();
  }

  /**
   * The window immediately before the one on screen, from the shared range
   * math: a calendar key ("This month") compares against the whole previous
   * period, a rolling key ("30d") and Today against the same duration.
   */
  private getPriorGatewayWindow(): {
    startDate: string;
    endDate: string;
  } {
    const prior = resolvePreviousTimeRange(this.gatewayTimeRange);
    const now = new Date().toISOString();
    return {
      startDate: prior.startDate ?? now,
      endDate: prior.endDate ?? now,
    };
  }

  private applyAgentsList(
    managedAgents: Awaited<ReturnType<typeof getAccountAgents>>
  ): void {
    this.managedAgents = managedAgents.items || [];
    this.budgetAgents = this.managedAgents;
    this.totalAgentsCount = managedAgents.total ?? this.managedAgents.length;
    this.saveSnapshot('agents', {
      rows: this.managedAgents.map(overviewAgentIdentity),
      total: this.totalAgentsCount,
    });
    if (this.managedAgents.length > 0 && !this.welcomeDismissed) {
      this.dismissWelcomeCard({ remember: false });
    }
  }

  private handleBudgetPoliciesChanged(
    event: CustomEvent<{ policies: BudgetPolicy[] }>
  ) {
    this.budgetPolicies = event.detail.policies;
    this.budgetPoliciesReadable = true;
  }

  /**
   * Budget policies and the agents that name their subjects. The spend the
   * Usage card shows comes from the one gateway summary the page already
   * fetches for `gatewayTimeRange`, plus each policy's period-aligned
   * `current_spend_usd`, so there is no second summary request.
   */
  private async fetchBudgetSummary(
    options: {
      sharedAgents?: Awaited<ReturnType<typeof getAccountAgents>> | null;
      features?: Awaited<ReturnType<typeof getFeatures>> | null;
    } = {}
  ) {
    this.fetchingBudget = true;
    try {
      const [budgetAgents] = await Promise.all([
        options.sharedAgents
          ? Promise.resolve(options.sharedAgents)
          : this.guideOnly || this.managedAgents.length > 0
            ? Promise.resolve({
                items: this.managedAgents,
                total: this.totalAgentsCount,
              } as Awaited<ReturnType<typeof getAccountAgents>>)
            : getAccountAgents({ status: 'all', limit: 100 }).catch(() => ({
                items: [] as ManagedAgentSummary[],
                total: 0,
              })),
        this.guideOnly || options.features !== undefined
          ? Promise.resolve(options.features)
          : getFeatures().catch(() => null),
      ]);

      const policies = await this.readOnboardingInput<BudgetPolicy[] | null>(
        'budget',
        getBudgetPolicies(),
        null
      );

      // Keep the last answer on a transient refresh failure. A refusal
      // invalidates it even if the profile still grants cost access.
      if (policies !== undefined) {
        if (Array.isArray(policies)) {
          this.budgetPolicies = policies;
          this.budgetPoliciesReadable = true;
        } else {
          this.budgetPolicies = [];
          this.budgetPoliciesReadable = false;
          // With a grant but no answer, still hold the first checklist.
          if (hasPermission(this.permissions, 'view_cost')) {
            this.setInputAnswered('budget', false);
          }
        }
      }
      this.budgetAgents = budgetAgents.items || [];
    } finally {
      this.fetchingBudget = false;
    }
  }

  private async catchWith403Handling<T>(
    promise: Promise<T>,
    defaultValue: T
  ): Promise<T> {
    try {
      return await promise;
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      if (message.includes('403')) {
        return defaultValue;
      }
      console.error('Dashboard data fetch error:', error);
      return defaultValue;
    }
  }

  /**
   * Read one onboarding input. A refusal for a reader without the
   * permission answers "nothing this reader can see" with `forbidden`; any
   * other failure answers nothing at all: the input is marked unanswered and
   * `undefined` tells the caller to keep what it has. For helpers that omit
   * the status code, use the permissions once the profile has answered.
   */
  private async readOnboardingInput<T>(
    input: TrackedRead,
    promise: Promise<T>,
    forbidden: T
  ): Promise<T | undefined> {
    let value: T | undefined;
    try {
      value = await promise;
    } catch (error) {
      await this.profileReady.catch(() => undefined);
      const refused =
        overviewSnapshotDenied(error) ||
        !hasPermission(this.permissions, TRACKED_READ_PERMISSION[input]);
      if (!refused) {
        console.error(`Overview ${input} read failed:`, error);
        this.setInputAnswered(input, false);
        return undefined;
      }
      value = forbidden;
    }
    this.setInputAnswered(input, true);
    return value;
  }

  private setInputAnswered(input: TrackedRead, answered: boolean): void {
    if (answered !== this.unansweredInputs.has(input)) return;
    const next = new Set(this.unansweredInputs);
    if (answered) next.delete(input);
    else next.add(input);
    this.unansweredInputs = next;
  }

  private queueDashboardRefresh(options: {
    preserveLoadingState?: boolean;
  }): void {
    const queuedFull =
      this.queuedDashboardRefresh != null &&
      this.queuedDashboardRefresh.preserveLoadingState !== true;
    const incomingFull = options.preserveLoadingState !== true;
    this.queuedDashboardRefresh =
      queuedFull || incomingFull ? {} : { preserveLoadingState: true };
  }

  private changeUsageRange(): void {
    const range = this.gatewayTimeRange;
    markOverviewTiming('overview-usage-range-change');
    ++this.rangeRevision;
    this.resetFlowCosts();
    void this.restoreRangeSnapshots();
    this.usageSummaryRange = null;
    this.priorGatewaySummary = null;
    this.updatingUsage = true;
    this.fetchingAuditTrail = true;
    // The fold refresh may be queued behind the previous range's audit reads.
    // Start the Usage card now and let that refresh join these requests.
    this.rangeHeadline = this.loadUsageHeadline(
      range,
      this.getGatewayStartDate(),
      this.getPriorGatewayWindow()
    );
    void this.loadUsageSeries(range);
    void this.loadPulse(range);
    void this.fetchDashboardData({ preserveLoadingState: true });
  }

  /**
   * Record which range just landed and drop the indicator once the headline
   * and the chart both belong to the range on screen.
   */
  private settleUsageUpdate(landed: {
    summary?: TimeRangeKey;
    series?: TimeRangeKey;
  }): void {
    if (landed.summary) this.usageSummaryRange = landed.summary;
    if (landed.series) this.usageSeriesRange = landed.series;
    const range = this.gatewayTimeRange;
    if (this.usageSummaryRange === range && this.usageSeriesRange === range) {
      this.updatingUsage = false;
    }
  }

  private loadUsageHeadline(
    range: TimeRangeKey,
    startDate: string,
    prior: { startDate: string; endDate: string }
  ): Promise<void> {
    const revision = this.rangeRevision;
    const ticket = ++this.usageHeadlineTicket;
    const isCurrent = () =>
      this.isConnected &&
      revision === this.rangeRevision &&
      ticket === this.usageHeadlineTicket;
    const current = this.catchWith403Handling(
      getAccountGatewayUsageSummary({ startDate, includeBreakdown: false }),
      null
    );
    // The comparison can arrive after the current totals and chart.
    void this.catchWith403Handling(
      getAccountGatewayUsageSummary({
        startDate: prior.startDate,
        endDate: prior.endDate,
        includeBreakdown: false,
      }),
      null
    ).then((priorSummary) => {
      if (isCurrent()) this.priorGatewaySummary = priorSummary;
    });
    return current.then((summary) => {
      if (!isCurrent()) return;
      this.gatewaySummary = mergeGatewaySummaryPreservingBreakdown(
        this.gatewayUsageRange === range ? this.gatewaySummary : null,
        summary
      );
      if (this.gatewayUsageRange !== range) this.gatewayUsageRange = null;
      this.fetchingGatewaySummary = false;
      this.settleUsageUpdate({ summary: range });
      this.loading = false;
    });
  }

  /**
   * The card's chart for `range` from `/cost/timeseries`: one bounded,
   * indexed request with the bucket size the range needs (hours for today,
   * days for a week or a month, months for a year). A failed read leaves
   * the card on the summary's own `requests_by_day`, if it has one.
   */
  private async loadUsageSeries(
    range: TimeRangeKey,
    options: { force?: boolean } = {}
  ): Promise<void> {
    const revision = this.rangeRevision;
    if (
      this.usageSeriesInFlight?.range === range &&
      this.usageSeriesInFlight.revision === revision
    )
      return;
    if (!options.force && this.usageSeriesRange === range && this.usageSeries) {
      this.settleUsageUpdate({ series: range });
      return;
    }
    const request = usageSeriesRequest(range);
    if (!request) {
      this.settleUsageUpdate({ series: range });
      return;
    }
    const requestOwner = { range, revision };
    this.usageSeriesInFlight = requestOwner;
    let rows: GatewayUsageByDay[] | null = null;
    try {
      rows = (await getCostTimeseries(request)).buckets;
    } catch (error) {
      console.warn('Usage chart series unavailable', error);
    } finally {
      if (this.usageSeriesInFlight === requestOwner)
        this.usageSeriesInFlight = null;
    }
    if (!this.isConnected || revision !== this.rangeRevision) return;
    this.usageSeries = rows;
    this.usageSeriesGranularity = request.granularity;
    markOverviewTiming('overview-usage-series-ready');
    this.settleUsageUpdate({ series: range });
  }

  /**
   * The first wave: what the top of the page needs and nothing else.
   *
   * Eight small requests in parallel, then `loading` is off. Everything
   * heavier - the flows and their runs, the gateway call log, the tools, the
   * usage breakdown, the attention inputs - runs after the first paint in
   * {@link fetchDeferredData}. Nothing here is awaited twice: budget policies
   * used to sit between the wave and `loading = false`, so the whole page
   * waited on a request only the Usage card and the checklist read.
   */
  private overviewLoad: OverviewLoad | null = null;
  private overviewLoadTime: Date | undefined;

  private async fetchDashboardData(
    options: { preserveLoadingState?: boolean } = {}
  ) {
    if (
      this.refreshInFlight ||
      this.backgroundRefreshInFlight ||
      this.topicRefreshesInFlight.size > 0
    ) {
      this.queueDashboardRefresh(options);
      return;
    }
    this.refreshInFlight = true;
    // The banner poll is 15s. Held for this load so it does not issue a
    // second kill-switch read while the cold Overview is still in flight.
    const releaseKillSwitchPoll = holdKillSwitchPoll();
    const generation = ++this.dashboardLoadGeneration;
    const attentionCurrent = this.captureAttentionScope();
    const revision = this.rangeRevision;
    this.lastFetchStartedAt = Date.now();
    let loadCoveredTopics = false;
    markOverviewTiming('overview-fetch-start');

    // Both the sessions figure (this wave) and the audit figure (the
    // deferred wave) are about to be re-measured for `startDateStr`, so the
    // line steps aside until both are in rather than restating the last
    // window's numbers under the new label.
    this.fetchingAuditTrail = true;

    if (!options.preserveLoadingState) {
      this.fetchingGatewaySummary = true;
      this.fetchingRecentExecutions = true;
      this.fetchingApprovals = true;
      this.fetchingAgents = true;
      this.fetchingBudget = true;
      this.fetchingAudit = true;
      this.fetchingMCPAndTools = true;
      this.fetchingFlows = true;
      this.fetchingModels = true;
      this.fetchingTools = true;
      this.fetchingFlowUsage = true;
      this.fetchingModelUsage = true;
      this.loading = true;
    }
    this.error = null;

    const range = this.gatewayTimeRange;
    const startDateStr = this.getGatewayStartDate();
    const priorWindow = this.getPriorGatewayWindow();
    if (
      !this.guideOnly &&
      !options.preserveLoadingState &&
      ['/console', '/console/'].includes(window.location.pathname)
    ) {
      this.overviewLoadTime = new Date();
      this.overviewLoad = beginOverviewLoad({
        start_date: startDateStr,
        prior_start: priorWindow.startDate,
        prior_end: priorWindow.endDate,
        now: this.overviewLoadTime.toISOString(),
      });
    }

    // The chart's own small request, alongside the headline rather than
    // behind the breakdown wave (#1610). Not awaited: nothing else reads it.
    if (!this.guideOnly) void this.loadUsageSeries(range);

    // Identity lists start with the fold, not after it. They do not block
    // `loading = false`, and each tab paints the moment its list lands.
    if (!this.guideOnly && !options.preserveLoadingState) {
      this.startInventoryListFetches();
    }

    try {
      const adminPromise = this.fetchAdminStatus();
      this.profileReady = adminPromise;
      if (!options.preserveLoadingState) {
        // One small read for the guide, beside the profile: the takeover
        // and Next steps wait on it, and nothing waits on them.
        const guide = this.loadGuidePreference();
        // Home already has its own live sections. A dismissed checklist
        // needs only the profile for the Fleet map launcher.
        if (this.guideOnly) {
          await guide;
          if (!this.isConnected || generation !== this.dashboardLoadGeneration)
            return;
        }
        // A full load decides Next steps afresh.
        this.pinnedSteps = new Map();
        this.nextStepsPainted = false;
      }
      if (this.guideOnly) {
        if (this.nextStepsHidden || this.planShown) {
          this.disconnectRealtime();
          await adminPromise;
          if (this.isConnected && generation === this.dashboardLoadGeneration)
            this.loading = false;
          return;
        }
        if (!this.unsubscribeRealtime) this.connectRealtime();
      }
      const featuresPromise = this.fetchFeatures();
      this.featuresReady = featuresPromise;
      if (this.guideOnly) {
        // Home owns its sections and Inbox. Start just the guide inputs
        // together, without the server's full Overview bootstrap manifest.
        await Promise.all([
          this.refreshFleet().finally(() => {
            this.fetchingAgents = false;
          }),
          this.refreshFlowRuns().finally(() => {
            this.fetchingFlows = false;
            this.fetchingRecentExecutions = false;
          }),
          this.fetchToolsList(),
          this.fetchGuideServers(),
          this.fetchBudgetSummary(),
          this.loadCompliance(),
          Promise.all([adminPromise, featuresPromise]).then(() =>
            this.fetchUsersList()
          ),
        ]);
        if (!this.isConnected || generation !== this.dashboardLoadGeneration)
          return;
        this.loading = false;
        this.lastUpdatedAt = new Date().toISOString();
        loadCoveredTopics = true;
        return;
      }
      // Fleet activity, Delivery and Compliance read nothing the fold
      // reads, so they start with it rather than after it: each card
      // paints the moment its own response lands. The pulse is one request
      // per window (a second call for the same window joins the first).
      void this.loadPulse(range);
      if (!options.preserveLoadingState) {
        this.compliancePromise = this.loadCompliance();
      }
      if (!options.preserveLoadingState) {
        // Start the shared list as soon as permissions and licensing are
        // known so the feed can show names on its first paint.
        this.usersPromise = Promise.all([adminPromise, featuresPromise]).then(
          () => this.fetchUsersList()
        );
        // The audit figures are the slowest read on the page. Asked with
        // the fold, they are not a whole fold's wait behind it.
        this.auditOverviewPromise = this.fetchAuditOverview(startDateStr);
        this.auditOverviewPromise.catch(() => undefined);
      }
      const headline =
        this.rangeHeadline ??
        this.loadUsageHeadline(range, startDateStr, priorWindow);
      this.rangeHeadline = null;
      const [
        rateLimitReport,
        pendingApprovals,
        runtimeSessions,
        managedAgents,
        featuresRes,
      ] = await Promise.all([
        // One call, same window as the summary: without it the model row
        // cannot say how many requests a provider throttled.
        this.catchWith403Handling(
          getAccountRateLimitReport({
            startDate: startDateStr,
            includeBreakdown: false,
          }),
          null
        ),
        this.catchWith403Handling(
          this.fetchApprovalRequests('pending', 100),
          [] as ApprovalRequest[]
        ).then((approvals) => {
          if (
            !this.isConnected ||
            generation !== this.dashboardLoadGeneration ||
            revision !== this.rangeRevision
          )
            return approvals;
          this.pendingApprovals = approvals.filter((approval) =>
            this.isUnexpiredPendingApproval(approval)
          );
          this.fetchingApprovals = false;
          return approvals;
        }),
        // Above the fold a session answers one question - has anything ever
        // run on this account - so a short page is enough. The attention
        // loader asks for the window and the depth its rules need.
        this.readOnboardingInput(
          'sessions',
          getAccountRuntimeSessions({
            ...FOLD_SESSIONS,
            startDate: startDateStr,
          }),
          {
            items: [],
          } as unknown as Awaited<ReturnType<typeof getAccountRuntimeSessions>>
        ).then((sessions) => {
          if (
            !this.isConnected ||
            generation !== this.dashboardLoadGeneration ||
            revision !== this.rangeRevision
          )
            return sessions;
          if (sessions) {
            this.runtimeSessions = sessions.items || [];
            this.totalRuntimeSessionsCount =
              sessions.total ?? this.runtimeSessions.length;
          }
          return sessions;
        }),
        this.readOnboardingInput(
          'agents',
          getAccountAgents({ status: 'all', limit: 100 }),
          {
            items: [],
            total: 0,
          } as unknown as Awaited<ReturnType<typeof getAccountAgents>>
        ).then((agents) => {
          if (
            !this.isConnected ||
            generation !== this.dashboardLoadGeneration ||
            revision !== this.rangeRevision
          )
            return agents;
          if (agents) this.applyAgentsList(agents);
          this.fetchingAgents = false;
          return agents;
        }),
        featuresPromise,
        headline,
      ]);
      await adminPromise;
      if (
        !this.isConnected ||
        generation !== this.dashboardLoadGeneration ||
        revision !== this.rangeRevision
      )
        return;

      // The sections above hydrate independently; keep one final snapshot
      // for the shared cache and deferred inputs.
      this.rateLimitReport = rateLimitReport;
      this.pendingApprovals = pendingApprovals.filter((approval) =>
        this.isUnexpiredPendingApproval(approval)
      );
      this.fetchingApprovals = false;

      if (runtimeSessions) {
        this.runtimeSessions = runtimeSessions.items || [];
        this.totalRuntimeSessionsCount =
          runtimeSessions.total ?? this.runtimeSessions.length;
      }
      this.fetchingAgents = false;

      this.lastUpdatedAt = new Date().toISOString();
      this.loading = false;
      markOverviewTiming('overview-fold-ready');

      // Not awaited: the Usage card and the checklist wait on
      // `fetchingBudget` themselves, and nothing above the fold does.
      this.budgetReady = this.fetchBudgetSummary({
        sharedAgents: managedAgents ?? null,
        features: featuresRes,
      });
      // The fold has the gateway, fleet and budget reads. Deferred work
      // (audit overview) is what holds a cold load open past the topic
      // floor; the floor is armed from here even if that read fails.
      loadCoveredTopics = true;

      await this.fetchDeferredData(startDateStr, {
        attentionCurrent,
        // A range change reloads what the range changes; the flows, the
        // people and the tool catalogue are the same at any range.
        rangeChangeOnly: options.preserveLoadingState === true,
        range,
      });
    } catch (error) {
      if (
        !this.isConnected ||
        generation !== this.dashboardLoadGeneration ||
        revision !== this.rangeRevision
      )
        return;
      console.error(
        'Failed to complete background loading of overview dashboard',
        error
      );
      this.error = 'Failed to load some overview dashboard data.';
      this.fetchingGatewaySummary = false;
      this.settleUsageUpdate({ summary: range });
      this.fetchingRecentExecutions = false;
      this.fetchingApprovals = false;
      this.fetchingAgents = false;
      this.fetchingBudget = false;
      this.fetchingAudit = false;
      this.fetchingMCPAndTools = false;
      // The deferred wave never ran, so nothing else will clear this.
      this.fetchingAuditTrail = false;
      this.loading = false;
    } finally {
      if (loadCoveredTopics) this.armTopicFloorAfterLongLoad();
      closeOverviewShell();
      this.overviewLoad?.close();
      this.overviewLoad = null;
      this.overviewLoadTime = undefined;
      releaseKillSwitchPoll();
      this.refreshInFlight = false;
      this.flushPendingTopicRefreshes();
    }
  }

  /**
   * Everything below the fold, after the first paint.
   *
   * Attention reuses the fold's pending approvals and agents. Only budgets
   * are still outstanding. Inventory reads all statuses and the selected
   * range, while Attention asks for failures and its own rolling windows.
   */
  private async fetchDeferredData(
    startDateStr: string,
    options: {
      rangeChangeOnly: boolean;
      range: string;
      attentionCurrent: () => boolean;
    }
  ): Promise<void> {
    if (options.rangeChangeOnly) {
      await Promise.all([
        // Started with the range change itself; this joins that request.
        this.loadPulse(),
        this.refreshGatewayInteractions(startDateStr),
        this.refreshUsageBreakdown(startDateStr, options.range),
        // The Audit trail line is per range, and the approvals it counts are
        // filtered from the page already in hand.
        this.refreshAuditEventCount(startDateStr),
      ]);
      markOverviewTiming('overview-deferred-ready');
      return;
    }
    const inventoryPromise = this.fetchInventoryData(startDateStr);
    const breakdownPromise = this.refreshUsageBreakdown(
      startDateStr,
      options.range
    );
    const secondaryPromise = this.fetchSecondaryDashboardData(startDateStr);
    // Started with the fold (see fetchDashboardData); these join them.
    const pulsePromise = this.loadPulse();
    const compliancePromise = this.compliancePromise ?? Promise.resolve();

    const budget = this.budgetReady.catch(() => undefined);
    const attentionPromise = budget.then(() =>
      this.refreshAttentionInputs(options.attentionCurrent)
    );
    // Observe failures immediately, but keep the shared stream open until
    // every reader has settled, even if a sibling fails late.
    const remaining = Promise.allSettled([
      attentionPromise,
      secondaryPromise,
      pulsePromise,
      compliancePromise,
    ]);
    const inventory = await Promise.allSettled([
      inventoryPromise,
      breakdownPromise,
      budget,
    ]);
    if (
      this.isConnected &&
      inventory.every((result) => result.status === 'fulfilled')
    )
      markOverviewTiming('overview-inventory-ready');
    const results = [...inventory, ...(await remaining)];
    const failure = results.find((result) => result.status === 'rejected');
    if (failure) throw failure.reason;
    if (!this.isConnected) return;
    markOverviewTiming('overview-deferred-ready');
  }

  /**
   * Fleet activity, Delivery and the period checks of Compliance for the
   * page range, bucketed like the Usage chart: the same period bounds (a
   * calendar range runs to the end of its period) and the same granularity.
   * A range change clears the figures first, so a number from the last
   * window never sits under the new label.
   */
  private loadPulse(
    range: TimeRangeKey = this.gatewayTimeRange
  ): Promise<void> {
    const now = new Date();
    const bounds = usagePeriodBounds(range, now) ?? {
      // "All time" has no period: the last year, by month.
      start: new Date(now.getTime() - 365 * 24 * 3_600_000),
      end: now,
    };
    const granularity =
      normalizeTimeRangeKey(range) === 'all'
        ? 'month'
        : usageSeriesGranularity(range);
    // One request per window: the same range asked again while its request
    // is in flight (the fold, the range change and the deferred wave all
    // ask) joins it. A range answered within the minute, figures or
    // failure, is not read again.
    if (this.pulseInFlight?.range === range) return this.pulseInFlight.promise;
    if (
      this.pulseRange === range &&
      this.pulseReadAt > 0 &&
      now.getTime() - this.pulseReadAt < PULSE_REUSE_MS
    ) {
      return Promise.resolve();
    }
    if (this.pulseRange !== range) {
      // The figures on screen belong to another range: drop them and what
      // said they were fresh, so switching back asks again.
      this.pulse = null;
      this.pulseRange = null;
      this.pulseFailed = false;
      this.pulseReadAt = 0;
    }
    // The Usage card's own previous window, so Delivery's delta compares
    // with exactly what Usage's does.
    const prior = resolvePreviousTimeRange(range);
    const startDate = bounds.start.toISOString();
    const ticket = ++this.pulseTicket;
    this.pulseInFlight?.controller.abort();
    const controller = new AbortController();
    const promise = (async () => {
      try {
        const pulse = await getOverviewPulse(
          {
            startDate,
            endDate: bounds.end.toISOString(),
            granularity,
            priorStartDate: prior.startDate,
            priorEndDate: prior.endDate,
          },
          controller.signal
        );
        if (!this.isConnected || ticket !== this.pulseTicket) return;
        this.pulse = pulse;
        this.pulseRange = range;
        this.pulseFailed = false;
        this.pulseReadAt = Date.now();
        this.saveSnapshot(
          'pulse',
          {
            ...pulse,
            delivery: {
              ...pulse.delivery,
              items: pulse.delivery.items.slice(0, 12),
            },
          },
          range,
          startDate
        );
        markOverviewTiming('overview-pulse-ready');
      } catch (error) {
        if (!this.isConnected || ticket !== this.pulseTicket) return;
        console.warn('Overview pulse unavailable', error);
        if (overviewSnapshotDenied(error)) {
          this.saveSnapshot('pulse', null, range, startDate);
          this.pulse = null;
        }
        this.pulseRange = range;
        this.pulseFailed = !this.pulse && this.snapshots.pulse === undefined;
        this.pulseReadAt = Date.now();
      } finally {
        if (this.pulseInFlight?.ticket === ticket) this.pulseInFlight = null;
      }
    })();
    this.pulseInFlight = { range, promise, ticket, controller };
    return promise;
  }

  /**
   * The Compliance card's "now" counts, from the routes Settings >
   * Compliance and the Agents page already read. A read the viewer is not
   * allowed to make leaves its check out (undefined); any other failure
   * reports the check as unavailable rather than as a zero.
   */
  private async loadCompliance(): Promise<void> {
    await Promise.all([
      this.featuresReady.catch(() => undefined),
      this.profileReady.catch(() => undefined),
    ]);
    const denied = (error: unknown) =>
      error instanceof Error && /permission|403/i.test(error.message);
    const [extensions, discovered, runner] = await Promise.allSettled([
      getExtensionStateCounts(),
      getDiscoveryCandidates(['new']),
      this.runnerPolicyEnabled && this.canViewUsers
        ? runnerPolicyRequest<RunnerCompliance>(
            'runner-compliance?skip=0&limit=100'
          )
        : Promise.resolve(null),
    ]);
    if (!this.isConnected) return;
    this.unapprovedExtensions =
      extensions.status === 'fulfilled'
        ? extensions.value.unapproved
        : denied(extensions.reason)
          ? undefined
          : 'unavailable';
    this.discoveredNotOnboarded =
      discovered.status === 'fulfilled'
        ? discovered.value.total
        : denied(discovered.reason)
          ? undefined
          : 'unavailable';
    this.outsideRequiredRunner =
      runner.status === 'fulfilled'
        ? runner.value
          ? runner.value.members.reduce(
              (sum, member) => sum + member.ungoverned_harnesses.length,
              0
            )
          : undefined
        : 'unavailable';
  }

  /**
   * The page of gateway calls behind the failures card. Its rows are the ones
   * that happened inside the range on screen, so a range change reloads it.
   */
  private async refreshGatewayInteractions(
    startDateStr: string
  ): Promise<void> {
    const revision = this.rangeRevision;
    const interactions = await this.catchWith403Handling(
      getAccountGatewayUsageSearch({ limit: 100, startDate: startDateStr }),
      { items: [] } as unknown as Awaited<
        ReturnType<typeof getAccountGatewayUsageSearch>
      >
    );
    if (this.isConnected && revision === this.rangeRevision) {
      this.gatewayInteractions = interactions.items || [];
    }
  }

  /**
   * How many audit events the range holds, for the Audit trail line.
   *
   * One count request (`limit=1`, the total is the answer), beside the two
   * the page already makes for tool calls. It is scoped to the range, so a
   * range change re-asks it rather than leaving a figure from the last
   * window under a new label. A failure leaves the count null and the line
   * omits it rather than printing a zero the account did not earn.
   */
  private async refreshAuditEventCount(startDateStr: string): Promise<void> {
    const revision = this.rangeRevision;
    const params = new URLSearchParams();
    params.set('limit', '1');
    params.set('start_date', startDateStr);
    try {
      const count = await this.catchWith403Handling(
        fetchWithAuth(`${REST_API_PREFIX}/audit-logs/grouped?${params}`).then(
          (response) => {
            if (!response.ok) {
              throw new Error('Failed to count audit events');
            }
            return response.json() as Promise<{
              total?: number;
              total_capped?: boolean;
            }>;
          }
        ),
        null
      );
      if (!this.isConnected || revision !== this.rangeRevision) return;
      this.auditEventCount =
        count && typeof count.total === 'number' ? count.total : null;
      this.auditEventCountCapped = count?.total_capped === true;
    } finally {
      // This is the last figure the line waits on: the sessions count landed
      // with the fold, above.
      if (revision === this.rangeRevision) this.fetchingAuditTrail = false;
    }
  }

  /**
   * Cheap Inventory identity. Three independent requests, each applied the
   * moment it lands, so the Flows tab does not wait for Models and neither
   * waits for the fold (D32).
   */
  private startInventoryListFetches(): void {
    void this.fetchDevicesList();
    void this.fetchFlowsList();
    void this.fetchModelsList();
    void this.fetchToolsList();
  }

  /**
   * The device fleet, for the Inventory's Devices tab. Nothing is asked of
   * the fleet API until the feature and the reader's permission allow it,
   * the same rule the fleet page follows.
   */
  private async fetchDevicesList(): Promise<void> {
    this.fetchingDevices = true;
    try {
      const access = await fleetAccess().catch(() => ({
        view: false,
        manage: false,
      }));
      this.canViewFleet = access.view;
      if (!access.view) {
        this.saveSnapshot('devices', null);
        return;
      }
      void this.restoreSnapshot('devices');
      const page = await getDeviceFleet();
      this.fleetDevices = page.items || [];
      this.fleetDevicesTotal = page.total ?? this.fleetDevices.length;
      this.devicesUnavailable = false;
      this.saveSnapshot('devices', {
        rows: this.liveInventoryDeviceRows,
        total: this.fleetDevicesTotal,
      });
    } catch (error) {
      console.error('Failed to load the device fleet', error);
      if (overviewSnapshotDenied(error)) this.saveSnapshot('devices', null);
      this.devicesUnavailable = this.snapshots.devices === undefined;
    } finally {
      this.fetchingDevices = false;
    }
  }

  private async fetchFlowsList(): Promise<void> {
    this.fetchingFlows = true;
    try {
      const flows = await this.readOnboardingInput(
        'flows',
        getFlowSummaries(),
        [] as any[]
      );
      if (flows) this.applyFlows(flows);
    } catch (error) {
      console.error('Failed to load the flows list', error);
    } finally {
      this.fetchingFlows = false;
    }
  }

  private async fetchModelsList(): Promise<void> {
    this.fetchingModels = true;
    try {
      const aiModels = await this.readOnboardingInput(
        'models',
        getAIModels(),
        [] as AIModel[]
      );
      if (aiModels) this.applyModelsList(aiModels);
    } catch (error) {
      console.error('Failed to load the models list', error);
    } finally {
      this.fetchingModels = false;
    }
  }

  private async fetchToolsList(): Promise<void> {
    this.fetchingTools = true;
    try {
      const tools = await this.readOnboardingInput(
        'tools',
        getToolsSummary(),
        [] as ToolSummary[]
      );
      if (tools) this.applyToolsList(tools);
    } catch (error) {
      console.error('Failed to load the tools list', error);
    } finally {
      this.fetchingTools = false;
    }
  }

  private applyModelsList(aiModels: AIModel[]): void {
    this.aiModels = aiModels || [];
    // Exclude speech models, then never auto-select a principal-bound
    // OAuth model: it cannot serve server-side generation.
    const filtered = selectableModels(
      this.aiModels.filter(
        (m) => m.model_kind !== 'stt' && m.model_kind !== 'tts'
      )
    );
    if (
      filtered.length > 0 &&
      !filtered.some((m) => m.id === this.deployModel)
    ) {
      this.deployModel = pickDefaultModel(filtered)?.id || '';
    }
    this.hasAIModels = this.aiModels.length > 0;
    this.aiModelsCount = this.aiModels.length;
    this.saveSnapshot(
      'models',
      this.aiModels.map(({ id, name, provider_name }) => ({
        id,
        name,
        provider_name,
      }))
    );
  }

  private applyToolsList(tools: ToolSummary[]): void {
    this.tools = tools || [];
    this.saveSnapshot(
      'tools',
      this.tools.map(({ name, source_name, is_enabled }) => ({
        name,
        source_name,
        is_enabled,
      }))
    );
  }

  /** Flow runs, resolved approvals, the gateway call log and the audit count. */
  private async fetchInventoryData(startDateStr: string): Promise<void> {
    this.fetchingRecentExecutions = true;
    this.fetchingFlowUsage = true;
    try {
      // Executions are the Flows tab's usage. Apply them on arrival so a
      // slow approvals or search call cannot hold the run counts at zero.
      const executionsPromise = (async () => {
        const flowExecutions = await this.readOnboardingInput(
          'executions',
          getFlowExecutions({ part: 'page', limit: FLOW_EXECUTIONS_PAGE_SIZE }),
          [] as FlowExecution[]
        );
        if (flowExecutions) this.applyFlowExecutions(flowExecutions);
        this.fetchingFlowUsage = false;
      })();
      const [allApprovalRequests] = await Promise.all([
        this.catchWith403Handling(
          this.fetchApprovalRequests(undefined, APPROVALS_PAGE_SIZE),
          [] as ApprovalRequest[]
        ),
        // The failures card shows a handful, and it should be the handful
        // that happened in the range the page is showing.
        this.refreshGatewayInteractions(startDateStr),
        // The audit event count arrives with the audit overview, in the
        // secondary pass.
        executionsPromise,
      ]);

      this.calculateApprovalStats(allApprovalRequests);
    } catch (error) {
      console.error('Failed to load the Inventory data', error);
    } finally {
      this.fetchingRecentExecutions = false;
      this.fetchingFlowUsage = false;
    }
  }

  private applyFlows(flows: Array<{ id: string; name?: string }>): void {
    const list = flows || [];
    this.hasFlows = list.length > 0;
    this.totalFlowsCount = list.length;
    this.flows = list.map((flow) => ({
      id: flow.id,
      name: flow.name || 'Untitled flow',
    }));
    this.saveSnapshot('flows', this.flows);
  }

  private applyFlowExecutions(flowExecutions: FlowExecution[]): void {
    const sorted = [...(flowExecutions || [])].sort(
      (left, right) =>
        parseUTCDate(right.start_time).getTime() -
        parseUTCDate(left.start_time).getTime()
    );
    this.flowExecutionsCount = sorted.length;
    this.failedExecutionsCount = sorted.filter(
      (execution) => execution.status === 'FAILED'
    ).length;
    this.succeededFlowExecutionsCount = sorted.filter(
      (execution) =>
        execution.status === 'SUCCEEDED' || execution.status === 'COMPLETED'
    ).length;
    this.flowExecutions = sorted;
    this.saveSnapshot(
      'runs',
      sorted.map(
        ({
          id,
          flow_id,
          flow_name,
          status,
          start_time,
          end_time,
          failure_category,
          failure_cause,
        }) => ({
          id,
          flow_id,
          flow_name,
          status,
          start_time,
          end_time,
          failure_category,
          failure_cause,
        })
      )
    );
  }

  /**
   * The people list, for the Users tab and for the activity feed's names.
   * Its own request, awaited by nothing else: the Users tab can list the
   * people the moment their names arrive, without waiting for the tools.
   */
  private async fetchUsersList(): Promise<void> {
    this.fetchingUsers = true;
    try {
      const users = await this.readOnboardingInput(
        'users',
        // User management is a licensed feature, not a hosting model:
        // a self-hosted Enterprise account has teammates too, and the
        // Inventory's Users tab is gated on the same flag and on
        // view_users. Both the flags and the profile have answered by
        // the time this fetch runs, so a reader without the
        // permission does not spend a request on a certain 403.
        this.fetchesUsers
          ? getUsers()
          : Promise.resolve({
              users: [],
              total: 0,
              skip: 0,
              limit: 0,
            }),
        {
          users: [],
          total: 0,
          skip: 0,
          limit: 0,
        }
      );
      // A failed read keeps the people already listed.
      if (!users) return;
      this.accountUsers = Array.isArray(users.users)
        ? (users.users as AccountUser[]).filter(
            (user) => user.is_active !== false
          )
        : [];
      this.enabledUsersCount = Array.isArray(users.users)
        ? users.users.filter((u: { is_active?: boolean }) => u.is_active).length
        : 0;
      this.saveSnapshot('users', {
        rows: this.liveInventoryUserIdentities,
        total: this.enabledUsersCount,
      });
    } catch (error) {
      console.error('Failed to load users', error);
    } finally {
      this.fetchingUsers = false;
    }
  }

  private async readGuideServers(): Promise<MCPServer[]> {
    try {
      const servers = await getMCPServers();
      this.mcpServersUnknown = false;
      return servers;
    } catch {
      // A failure is not evidence that the account needs to connect a tool.
      this.mcpServersUnknown = true;
      return this.mcpServers;
    }
  }

  private async fetchGuideServers(): Promise<void> {
    this.mcpServers = await this.readGuideServers();
    this.fetchingMCPAndTools = false;
  }

  /**
   * Audit exceptions, teammates, the tool catalogue and the model list. The
   * usage breakdown starts beside this pass.
   */
  private async fetchSecondaryDashboardData(startDateStr: string) {
    const revision = this.rangeRevision;
    this.fetchingAudit = true;
    this.fetchingMCPAndTools = true;

    const pAudit = (async () => {
      try {
        // The audit figures land on their own: the Audit trail line does
        // not wait for the trackers or the issue count.
        const started = this.auditOverviewPromise;
        this.auditOverviewPromise = null;
        const overviewPromise = (
          started ?? this.fetchAuditOverview(startDateStr)
        )
          .then((overview) => {
            if (!this.isConnected || revision !== this.rangeRevision) return;
            this.auditGroups = overview.exceptions.groups || [];
            this.auditExceptionsTotal = overview.exceptions.total || 0;
            this.auditEventCount = overview.events_total;
            this.auditEventCountCapped = overview.events_total_capped === true;
            this.toolCallsCount = overview.tool_calls_total || 0;
            this.failedToolCallsCount = overview.tool_calls_failed || 0;
          })
          .catch((error) => {
            console.error('Failed to load the audit overview', error);
          })
          .finally(() => {
            // The audit event count is the last figure the Audit trail line
            // waits on: the sessions count landed with the fold.
            if (revision === this.rangeRevision)
              this.fetchingAuditTrail = false;
          });
        const [trackers, issueCount] = await Promise.all([
          this.catchWith403Handling(getTrackers(), [] as Tracker[]),
          this.catchWith403Handling(getIssueCount(), { total_issues: 0 }),
          overviewPromise,
        ]);
        this.trackers = trackers;
        this.totalIssues = issueCount.total_issues;
      } catch (error) {
        console.error('Failed to load audit data', error);
      } finally {
        this.fetchingAudit = false;
      }
    })();

    // Started with the fold (see `fetchDashboardData`); a pass that did not
    // start it, or whose list failed, asks here.
    const pUsers = this.usersPromise ?? this.fetchUsersList();
    this.usersPromise = null;

    const pTools = (async () => {
      try {
        // Tools and models are fetched as Inventory identity above. This
        // pass is only the companions the Gateway card reads.
        const [mcpServers, apiKeys] = await Promise.all([
          this.readGuideServers(),
          // Only a count is shown, so ask for one: the key list with its
          // activity stats took about two seconds on a busy account (#1694).
          // "Active" means usable: not revoked, not past its expiry.
          this.catchWith403Handling(getApiKeyCount(), null),
        ]);
        this.apiKeysCount = apiKeys ? apiKeys.active : null;
        this.mcpServers = mcpServers;
      } catch (error) {
        console.error('Failed to load MCP and tools data', error);
      } finally {
        this.fetchingMCPAndTools = false;
      }
    })();

    await Promise.all([pAudit, pTools, pUsers]);
  }

  /**
   * The breakdown behind the top-models card and the usage columns, plus the
   * per-model overview and agent attribution independently.
   */
  private async refreshUsageBreakdown(
    gatewayStartDate: string,
    range: string = this.gatewayTimeRange
  ): Promise<void> {
    // Home embeds only Next steps. None of its guide inputs use the
    // Inventory or top-model breakdowns, including on background refresh.
    if (this.briefing && this.stepsOnly) return;
    this.offerFlowCosts(gatewayStartDate, range);
    await Promise.all([
      this.fetchGatewayBreakdown(gatewayStartDate, range),
      this.fetchModelUsage(gatewayStartDate, range),
      this.fetchAgentUsage(gatewayStartDate, range),
    ]);
  }

  private resetFlowCosts(): void {
    this.flowWindow = undefined;
    this.flowCosts = undefined;
    this.fetchingFlowCosts = false;
  }

  private offerFlowCosts(start: string, range: string): void {
    if (
      range !== this.gatewayTimeRange ||
      this.fetchingFlowCosts ||
      this.guideOnly
    )
      return;
    this.flowWindow = { start, range, requested: false };
    void this.loadFlowCosts();
  }

  private onInventoryTab = (event: CustomEvent<InventoryTab>): void => {
    this.flowTabActive = event.detail === 'flows';
    if (this.flowTabActive) void this.loadFlowCosts();
  };

  private get inventoryFlowCosts(): OverviewSnapshots['flowUsage'] | undefined {
    if (!hasPermission(this.permissions, 'view_cost')) return undefined;
    return this.flowCosts ?? this.snapshots.flowUsage;
  }

  /** Share one read for this refresh, independent of the model and tool columns. */
  private async loadFlowCosts(): Promise<void> {
    const current = this.flowWindow;
    if (
      !this.flowTabActive ||
      !current ||
      current.requested ||
      !this.isConnected ||
      !hasPermission(this.permissions, 'view_cost')
    )
      return;
    current.requested = true;
    const { start, range } = current;
    this.fetchingFlowCosts = true;
    try {
      const result = await getAccountGatewayUsageSummary({
        startDate: start,
        includeBreakdown: true,
        breakdowns: ['flows'],
        attributedFlowsOnly: true,
      });
      if (
        current !== this.flowWindow ||
        !this.isConnected ||
        range !== this.gatewayTimeRange ||
        !hasPermission(this.permissions, 'view_cost')
      )
        return;
      if (!Array.isArray(result.usage_by_flow)) return;
      this.flowCosts = result.usage_by_flow;
      this.saveSnapshot('flowUsage', this.flowCosts, range, start);
    } catch (error) {
      if (current !== this.flowWindow) return;
      if (
        overviewSnapshotDenied(error) ||
        !hasPermission(this.permissions, 'view_cost')
      ) {
        this.flowCosts = undefined;
        this.saveSnapshot('flowUsage', null, range, start);
      }
    } finally {
      if (current === this.flowWindow) this.fetchingFlowCosts = false;
    }
  }

  private async fetchGatewayBreakdown(
    gatewayStartDate: string,
    range: string = this.gatewayTimeRange
  ): Promise<void> {
    const revision = this.rangeRevision;
    const request = ++this.modelBreakdownRequest;
    this.fetchingUsageBreakdown = true;
    try {
      const detailed = await getAccountGatewayUsageSummary({
        startDate: gatewayStartDate,
        includeBreakdown: true,
        // Include only the sections read by the Usage card and Inventory.
        breakdowns: ['models', 'tool_invocations', 'days'],
      });
      if (
        !detailed ||
        request !== this.modelBreakdownRequest ||
        !this.isConnected ||
        revision !== this.rangeRevision ||
        range !== this.gatewayTimeRange
      ) {
        return;
      }
      this.modelBreakdown = 'allowed';
      this.gatewaySummary = detailed;
      this.gatewayUsageRange = range;
      const { usage_by_model, usage_by_tool, tool_invocations_truncated } =
        detailed;
      this.saveSnapshot(
        'usage',
        {
          usage_by_model: usage_by_model?.map(withoutModelSpend),
          usage_by_tool: usage_by_tool?.map(
            ({ tool_name, invocation_count, failed_invocations }) => ({
              tool_name,
              invocation_count,
              failed_invocations,
            })
          ),
          tool_invocations_truncated,
        },
        range,
        gatewayStartDate
      );
    } catch (error) {
      if (
        request === this.modelBreakdownRequest &&
        revision === this.rangeRevision &&
        (overviewSnapshotDenied(error) ||
          !hasPermission(this.permissions, 'view_cost'))
      ) {
        if (error instanceof ApiError && [401, 403].includes(error.status))
          this.modelBreakdown = 'denied';
        this.resetFlowCosts();
        this.saveSnapshot('flowUsage', null, range, gatewayStartDate);
        this.saveSnapshot('usage', null, range, gatewayStartDate);
        if (this.gatewayUsageRange === range) this.gatewayUsageRange = null;
      }
      console.error('Failed to load gateway breakdown for top models', error);
    } finally {
      // Failed reads stop loading; unavailable range data renders as a dash.
      // A same-range refresh failure can keep the previous usable values.
      if (revision === this.rangeRevision) this.fetchingUsageBreakdown = false;
    }
  }

  private async fetchAgentUsage(
    gatewayStartDate: string,
    range: string
  ): Promise<void> {
    const revision = this.rangeRevision;
    const scope = this.snapshotScope;
    const isCurrent = () =>
      this.isConnected &&
      scope === this.snapshotScope &&
      revision === this.rangeRevision &&
      range === this.gatewayTimeRange;
    this.fetchingAgentUsage = true;
    try {
      const detailed = await getAccountGatewayUsageSummary({
        startDate: gatewayStartDate,
        includeBreakdown: true,
        breakdowns: ['agents'],
        deferAgentEstimates: true,
      });
      if (!detailed || !isCurrent()) return;
      const { usage_by_agent, period_start, period_end } = detailed;
      const data = { usage_by_agent, period_start, period_end };
      this.gatewayAgentUsage = { range, data };
      this.saveSnapshot('agentUsage', data, range, gatewayStartDate);
      markOverviewTiming('overview-inventory-agent-usage-ready');
    } catch (error) {
      if (
        isCurrent() &&
        (overviewSnapshotDenied(error) ||
          !hasPermission(this.permissions, 'view_cost'))
      ) {
        this.gatewayAgentUsage = null;
        this.saveSnapshot('agentUsage', null, range, gatewayStartDate);
      }
      console.error('Failed to load agent usage for the Inventory', error);
    } finally {
      if (isCurrent()) this.fetchingAgentUsage = false;
    }
  }

  // One explicit disclosure fills both tabs for this exact server window.
  private async loadAgentEstimates(): Promise<void> {
    const data = this.inventoryAgentUsage;
    if (
      !data ||
      this.fetchingAgentUsage ||
      this.estimateRequest === data ||
      !data.period_start ||
      !data.period_end
    )
      return;
    const range = this.gatewayTimeRange;
    const start = this.getGatewayStartDate();
    const scope = this.snapshotScope;
    const revision = this.rangeRevision;
    const reader = getConsoleReaderIdentity();
    const current = () =>
      this.isConnected &&
      revision === this.rangeRevision &&
      scope === this.snapshotScope &&
      reader === getConsoleReaderIdentity() &&
      data === this.inventoryAgentUsage &&
      this.estimateRequest === data;
    this.estimateFailed = undefined;
    this.estimateRequest = data;
    try {
      const { period_start, period_end, usage_by_agent } =
        await getAccountGatewayUsageSummary({
          startDate: data.period_start,
          endDate: data.period_end,
          includeBreakdown: true,
          breakdowns: ['agents'],
        });
      if (!current()) return;
      // A rolling history limit may have advanced. Use all the new row
      // values together, never a new estimate on a wider cached total.
      if (
        !(Date.parse(period_start) >= Date.parse(data.period_start)) ||
        period_end !== data.period_end
      ) {
        this.gatewayAgentUsage = null;
        this.saveSnapshot('agentUsage', null, range, start);
        return;
      }
      if (period_start !== data.period_start)
        this.saveSnapshot('agentUsage', null, range, start);
      this.gatewayAgentUsage = {
        range,
        data: { period_start, period_end, usage_by_agent },
      };
    } catch (error) {
      if (!current()) return;
      if (
        overviewSnapshotDenied(error) ||
        !hasPermission(this.permissions, 'view_cost')
      ) {
        this.gatewayAgentUsage = null;
        this.saveSnapshot('agentUsage', null, range, start);
      } else this.estimateFailed = data;
    } finally {
      if (this.estimateRequest === data) this.estimateRequest = undefined;
    }
  }

  private async fetchModelUsage(
    gatewayStartDate: string,
    range: string = this.gatewayTimeRange
  ): Promise<void> {
    const revision = this.rangeRevision;
    this.fetchingModelUsage = true;
    const request = ++this.modelUsageRequest;
    const permission = canReadModelSpend().then((allowed) => {
      if (!allowed && request === this.modelUsageRequest)
        this.modelSpendWithheld = true;
      return allowed;
    });
    try {
      const overview = await getAIModelsUsageOverview({
        startDate: gatewayStartDate,
      });
      const refused =
        modelSpendRefused(overview, overview.models) || !(await permission);
      if (
        request === this.modelUsageRequest &&
        this.isConnected &&
        revision === this.rangeRevision &&
        range === this.gatewayTimeRange
      ) {
        this.modelSpendWithheld = refused;
        const counters = overview.models.map(withoutModelSpend);
        this.aiModelOverview = refused ? counters : overview.models;
        this.modelUsageRange = range;
        this.saveSnapshot('modelUsage', counters, range, gatewayStartDate);
      }
    } catch (error) {
      if (
        request === this.modelUsageRequest &&
        revision === this.rangeRevision &&
        (overviewSnapshotDenied(error) ||
          !hasPermission(this.permissions, 'view_ai_models'))
      ) {
        this.modelSpendWithheld = true;
        this.aiModelOverview = [];
        this.saveSnapshot('modelUsage', null, range, gatewayStartDate);
        if (this.modelUsageRange === range) this.modelUsageRange = null;
      }
      console.error('Failed to load model usage for the Inventory', error);
    } finally {
      if (request === this.modelUsageRequest) this.fetchingModelUsage = false;
    }
  }

  /**
   * The audit figures this page shows, in one request: the event count for
   * the range, the tool call totals, and the exceptions card. They used to
   * be four grouped-timeline requests, each as slow as the timeline. A
   * server without the overview endpoint (older or partial deploys) answers
   * 404, and the page asks the four questions the old way.
   */
  private async fetchAuditOverview(
    startDateStr: string
  ): Promise<AuditOverviewResponse> {
    const params = new URLSearchParams();
    params.set('start_date', startDateStr);
    params.set('exceptions_limit', '12');
    const response = await fetchWithAuth(
      `${REST_API_PREFIX}/audit-logs/overview?${params}`
    );
    if (response.ok) return response.json();
    if (response.status !== 404) {
      // No permission or a failing server: the figures stay empty, as the
      // separate reads did.
      return {
        events_total: null,
        tool_calls_total: 0,
        tool_calls_failed: 0,
        exceptions: { groups: [], total: 0 },
      };
    }
    const total = (url: string) =>
      this.catchWith403Handling(
        fetchWithAuth(url).then(async (r) => {
          if (!r.ok) throw new Error(`Audit count failed: ${r.status}`);
          const body = (await r.json()) as { total?: number };
          return typeof body.total === 'number' ? body.total : null;
        }),
        null as number | null
      );
    const countParams = new URLSearchParams();
    countParams.set('limit', '1');
    countParams.set('start_date', startDateStr);
    const [exceptions, eventsTotal, toolCalls, failedToolCalls] =
      await Promise.all([
        this.catchWith403Handling(this.fetchAuditExceptions(startDateStr), {
          groups: [],
          total: 0,
        }),
        total(`${REST_API_PREFIX}/audit-logs/grouped?${countParams}`),
        total(
          REST_API_PREFIX + '/audit-logs/grouped?event_type=tool_call&limit=1'
        ),
        total(
          REST_API_PREFIX +
            '/audit-logs/grouped?event_type=tool_call&outcome=failed&limit=1'
        ),
      ]);
    return {
      events_total: eventsTotal,
      tool_calls_total: toolCalls ?? 0,
      tool_calls_failed: failedToolCalls ?? 0,
      exceptions,
    };
  }

  /**
   * The failures and denials of the range, in one grouped read. The grouped
   * filter matches every outcome it is given unless asked for any of them,
   * so `outcome_match=any` is what makes this "failed or denied".
   */
  private async fetchAuditExceptions(
    startDateStr: string
  ): Promise<GroupedAuditResponse> {
    const params = new URLSearchParams();
    params.set('limit', '12');
    for (const outcome of EXCEPTION_OUTCOMES) params.append('outcome', outcome);
    params.set('outcome_match', 'any');
    params.set('start_date', startDateStr);
    const response = await fetchWithAuth(
      `${REST_API_PREFIX}/audit-logs/grouped?${params}`
    );
    if (!response.ok) {
      throw new Error('Failed to fetch audit exceptions');
    }
    return response.json();
  }

  private async fetchApprovalRequests(
    status?: string,
    limit: number = 100
  ): Promise<ApprovalRequest[]> {
    const params = new URLSearchParams();
    params.set('limit', String(limit));
    params.set('include_total', 'false');
    if (status) {
      params.set('status', status);
    }
    if (status === 'pending' && isNewConsole()) params.set('inbox', 'true');
    const response = await fetchWithAuth(
      `${REST_API_PREFIX}/approval-requests?${params.toString()}`
    );
    if (!response.ok) {
      throw new Error('Failed to fetch approval requests');
    }
    return response.json();
  }

  private isUnexpiredPendingApproval(approval: ApprovalRequest): boolean {
    if (approval.status !== 'pending') {
      return false;
    }
    if (!approval.expires_at) {
      return true;
    }
    return parseUTCDate(approval.expires_at).getTime() > Date.now();
  }

  private calculateApprovalStats(requests: ApprovalRequest[]): void {
    const total = requests.length;
    // When the decisions were taken, so the Audit trail line can count the
    // ones inside the page range without asking for the list again on every
    // range change. Timestamps only: the cache carries this.
    this.decidedApprovalTimes = requests
      .filter(
        (request) =>
          (request.status === 'approved' || request.status === 'declined') &&
          Boolean(request.resolved_at)
      )
      .map((request) => request.resolved_at as string);
    this.approvalsSampled = requests.length >= APPROVALS_PAGE_SIZE;
    const approved = requests.filter(
      (request) => request.status === 'approved'
    ).length;
    const declined = requests.filter(
      (request) => request.status === 'declined'
    ).length;
    const expired = requests.filter(
      (request) => request.status === 'expired'
    ).length;

    let totalTimeMinutes = 0;
    let resolvedCount = 0;
    for (const request of requests) {
      if (
        (request.status === 'approved' || request.status === 'declined') &&
        request.resolved_at
      ) {
        totalTimeMinutes +=
          (parseUTCDate(request.resolved_at).getTime() -
            parseUTCDate(request.requested_at).getTime()) /
          60000;
        resolvedCount += 1;
      }
    }

    this.approvalStats = {
      total,
      approved,
      declined,
      expired,
      avgApprovalTime:
        resolvedCount > 0 ? Math.round(totalTimeMinutes / resolvedCount) : 0,
    };
  }

  private get isOnboarded(): boolean {
    return (
      (this.managedAgents && this.managedAgents.length > 0) ||
      (this.runtimeSessions && this.runtimeSessions.length > 0) ||
      this.totalAgentsCount > 0 ||
      this.flowExecutionsCount > 0 ||
      this.hasFlows
    );
  }

  private get activeSessions(): RuntimeSessionSummary[] {
    return [...this.runtimeSessions]
      .filter((session) => session.id && (session.total_requests || 0) > 0)
      .sort((left, right) => {
        const leftTs = left.last_activity_at || left.started_at;
        const rightTs = right.last_activity_at || right.started_at;
        return parseUTCDate(rightTs).getTime() - parseUTCDate(leftTs).getTime();
      });
  }

  private get gatewayFailures(): GatewayUsageSearchResultItem[] {
    return this.gatewayInteractions.filter(
      (item) => item.outcome !== 'success'
    );
  }

  private get failedFlowExecutions(): FlowExecution[] {
    return this.flowExecutions.filter(
      (execution) => execution.status === 'FAILED'
    );
  }

  private formatNumber(value: number | null | undefined): string {
    return Intl.NumberFormat().format(value || 0);
  }

  private formatDateTime(value: string | null | undefined): string {
    if (!value) {
      return 'Never';
    }
    return parseUTCDate(value).toLocaleString();
  }

  private getSessionDisplayTitle(
    session:
      | GatewayUsageBySession
      | RuntimeSessionSummary
      | GatewayUsageSearchResultItem
  ): string {
    return normalizeObservedSession(
      session as unknown as Record<string, unknown>
    ).title;
  }

  private getSessionDetailHref(
    session: GatewayUsageBySession | RuntimeSessionSummary
  ): string {
    if ('flow_execution_id' in session && session.flow_execution_id) {
      return `/console/flows/executions/${session.flow_execution_id}`;
    }
    if (
      session.session_source_type === 'flow_execution' &&
      session.session_source_id
    ) {
      return `/console/flows/executions/${session.session_source_id}`;
    }
    const observed = normalizeObservedSession(session);
    return observed.canLoadEvents
      ? `/console/runtime-sessions?sessionId=${observed.id}`
      : '/console/runtime-sessions';
  }

  private formatRelativeTime(value: string | null | undefined): string {
    return formatRelativeTime(value);
  }

  /**
   * The Fleet map button shows for anyone who may view at least one of the
   * map's sources; the server scopes what they then see. A profile without
   * a permission list (OSS, an older server) is the account's one operator.
   */
  private get canOpenFleetMap(): boolean {
    if (!this.profileResolved) return false;
    if (this.isAdmin || !Array.isArray(this.permissions)) return true;
    return FLEET_MAP_SOURCE_PERMISSIONS.some((name) =>
      this.permissions!.includes(name)
    );
  }

  /**
   * The freshness stamp beside the title. The element owns its own thirty
   * second timer, so ageing the label no longer re-renders this page.
   */
  private renderLastUpdated() {
    return html`<relative-time-label
      .timestamp=${this.lastUpdatedAt}
      .fallback=${this.lastUpdatedFallback}
    ></relative-time-label>`;
  }

  /** What the header shows when there is no timestamp to age yet. */
  private get lastUpdatedFallback(): string {
    if (
      this.loading ||
      this.fetchingGatewaySummary ||
      this.fetchingRecentExecutions ||
      this.fetchingBudget ||
      this.fetchingAgents
    ) {
      return 'Loading…';
    }
    return 'Never';
  }

  /**
   * Chip colour is a taxonomy, not decoration: success means finished or
   * live, danger means failed. A run that is still going is a state, so it
   * is neutral; amber is reserved for things asking for a human.
   */
  private getStatusColor(status: string): string {
    switch (status.toLowerCase()) {
      case 'active':
      case 'succeeded':
      case 'completed':
      case 'approved':
        return 'success';
      case 'failed':
      case 'error':
      case 'declined':
        return 'danger';
      default:
        return 'neutral';
    }
  }

  /**
   * The same derivation the Attention page uses, over data this view already
   * fetches, so the hero count, the side card and /console/attention can never
   * disagree.
   */
  private get attentionItems(): AttentionItem[] {
    if (!this.attentionInputs) {
      return [];
    }
    // Memoised on the inputs object: the derivation is a thousand-line rules
    // module and this getter is read from the template, so it used to run on
    // every render, including the forty a load causes.
    if (this.attentionMemo?.inputs === this.attentionInputs) {
      return this.attentionMemo.items;
    }
    const items = deriveAttentionItems({
      ...this.attentionInputs,
      priceAdvice: this.briefing || isNewConsole() ? undefined : this.prices,
    }).items;
    this.attentionMemo = { inputs: this.attentionInputs, items };
    return items;
  }

  /**
   * The bell in the header cannot afford this derivation's nine requests, and
   * "No notifications" over a strip saying "2 need attention" reads as a
   * contradiction, so the counts go out whenever the inputs change. Called
   * where the inputs are assigned rather than from the getter: a getter that
   * dispatches events during render is a trap for the next editor.
   */
  private publishAttentionCounts(): void {
    publishAttentionSummary(this.attentionItems);
  }

  /** Access can change while Inventory is still loading behind a visible strip. */
  private resetAttention(): void {
    if (!this.attentionInputs) return;
    this.attentionInputs = null;
    this.attentionMemo = null;
    publishAttentionSummary(null);
  }

  /** Bind the fold's inputs even when Classic has no console session. */
  private captureAttentionScope(): () => boolean {
    const generation = this.dashboardLoadGeneration;
    const scope = this.snapshotScope;
    return () =>
      this.isConnected &&
      generation === this.dashboardLoadGeneration &&
      scope === this.snapshotScope &&
      this.attentionSource === currentConsoleSession()?.cache;
  }

  /**
   * Same loader, same rules as the Attention page. Approvals, agents and
   * budget policies come from the fold; the usage breakdown is never reused
   * from the Overview range (a calendar month is not a rolling 30 days).
   * Starts after the first paint so a slow attention input never holds up
   * the cards above the fold.
   */
  private async refreshAttentionInputs(
    isCurrent = this.captureAttentionScope()
  ): Promise<void> {
    try {
      if (!isCurrent()) return;
      const priceScope =
        !this.briefing && !isNewConsole() ? this.prices.watch() : null;
      const inputs = await loadAttentionInputs({
        now: this.overviewLoadTime,
        includeAnsweredItems: false,
        prefetched: {
          approvals: this.pendingApprovals as AttentionApproval[],
          agents: this.managedAgents,
          budgetPolicies: this.budgetPolicies,
        },
      });
      if (!isCurrent()) return;
      if (priceScope) {
        if (!priceScope()) return;
        if (!hasPermission(this.permissions, 'view_cost'))
          inputs.usageSummary = null;
        void this.prices.load(inputs.usageSummary);
        if (this.prices.denied) inputs.usageSummary = null;
      }
      this.attentionInputs = inputs;
      this.publishAttentionCounts();
    } catch (error) {
      console.error('Failed to load attention inputs', error);
    }
  }

  /** The audit figures and the exceptions card, for the background timer. */
  private async refreshAuditExceptions(): Promise<void> {
    const overview = await this.catchWith403Handling(
      this.fetchAuditOverview(this.getGatewayStartDate()),
      null
    );
    if (!overview) return;
    this.auditGroups = overview.exceptions.groups || [];
    this.auditExceptionsTotal = overview.exceptions.total || 0;
    this.auditEventCount = overview.events_total;
    this.auditEventCountCapped = overview.events_total_capped === true;
    this.toolCallsCount = overview.tool_calls_total || 0;
    this.failedToolCallsCount = overview.tool_calls_failed || 0;
  }

  private get gatewayRangeLabel(): string {
    return timeRangeShortLabel(this.gatewayTimeRange);
  }

  /** "In the last 30d" for a rolling key, "This month" for a calendar key. */
  private get gatewayRangePhrase(): string {
    return timeRangePhrase(this.gatewayTimeRange);
  }

  /** True once an agent talks to both the model gateway and the tool firewall. */
  private get hasFullyOnboardedAgent(): boolean {
    return this.managedAgents.some(
      (agent) => agent.onboarding_state === 'fully_onboarded'
    );
  }

  /**
   * True when somebody on the account restricted a tool: a tool
   * configuration exists (`config_id`) and it disables the tool, gates it on
   * an approval or carries access rules. A builtin that ships disabled
   * (`default_enabled: false`) reports `is_enabled: false` with no
   * configuration, and counting it ticked this step on a brand new account.
   * Subject-scoped model lists and other Policies-page rules are not visible
   * here.
   */
  private get hasToolPolicy(): boolean {
    // Settings > Compliance counts restricted tools with the same test.
    return this.tools.some(isRestrictedTool);
  }

  /**
   * Some tool asks a person first: an enabled require-approval rule or an
   * approval route, the Tools page's own test. `has_approval_condition`
   * is not it: it marks any conditional rule, allow and deny included.
   */
  private get hasToolApproval(): boolean {
    return this.tools.some(
      (tool) =>
        !isSeededSendNote(tool) &&
        (Boolean(tool.approval_workflow_id) ||
          (tool.access_rules ?? []).some(
            (rule) =>
              rule.action === 'require_approval' && rule.is_enabled !== false
          ))
    );
  }

  /** What Next steps is decided on, from reads the page already makes. */
  private get guideInputs(): GuideInputs {
    return {
      intent: this.guidePreference?.intent ?? 'govern',
      permissions: this.permissions,
      managedAgents: this.managedAgents,
      totalAgentsCount: this.totalAgentsCount,
      hasFlows: this.hasFlows,
      budgetPolicies: this.budgetPolicies,
      hasToolPolicy: this.hasToolPolicy,
      hasToolApproval: this.hasToolApproval,
      hasMcpServer:
        this.fetchingMCPAndTools || this.mcpServersUnknown
          ? undefined
          : this.mcpServers.length > 0,
      userManagementEnabled: this.userManagementEnabled,
      enabledUsersCount: this.enabledUsersCount,
      discoveredNotOnboarded: this.discoveredNotOnboarded,
      unapprovedExtensions: this.unapprovedExtensions,
      outsideRequiredRunner: this.outsideRequiredRunner,
      flowExecutions: this.flowExecutions,
      deliveryReportEnabled:
        this.guidePreference?.delivery_report_enabled ?? null,
      recommendation: null,
    };
  }

  private get canGuideBudgets(): boolean {
    if (
      !this.budgetPoliciesReadable ||
      !this.profileUserId ||
      !this.guideLogin ||
      this.guideLogin !== getConsoleReaderIdentity()
    )
      return false;
    const session = currentConsoleSession();
    // Home embeds this card in the current reader's cache. Classic can run
    // without a preferences service, using just its own profile.
    if (this.briefing && this.stepsOnly && !session?.enabled) return false;
    if (this.attentionSource !== session?.cache) return false;
    if (session) {
      const { account, effectivePerson } = session.cache.scope;
      if (
        account !== this.profileAccountId ||
        effectivePerson !== this.profileUserId ||
        (session.permissions !== null && this.permissions == null)
      )
        return false;
    }
    const grants = [this.permissions, this.guidePermissions];
    if (session) grants.push(session.permissions);
    return grants.every(
      (permissions) =>
        permissions !== undefined &&
        hasPermission(permissions, 'view_cost') &&
        hasPermission(permissions, 'manage_budgets')
    );
  }

  /** Every applicable step, ranked, with this user's skips applied. */
  private get guideSteps(): ResolvedStep[] {
    const steps = retainPinnedSteps(
      resolveGuideSteps(
        this.guideInputs,
        this.guidePreference?.skipped_steps ?? {}
      ),
      this.pinnedSteps
    );
    return this.canGuideBudgets
      ? steps
      : steps.filter((step) => !BUDGET_GUIDE_STEPS.has(step.id));
  }

  /**
   * Skip one step, keyed by its fingerprint so a fix step comes back when
   * its count changes. Entries for steps that no longer exist are dropped,
   * which keeps the map inside the server's limit.
   */
  private skipGuideStep(id: string): void {
    const step = this.guideSteps.find((candidate) => candidate.id === id);
    if (!step || !this.guidePreference) return;
    const known = new Set(GUIDE_STEPS.map((def) => def.id));
    const skipped = Object.fromEntries(
      Object.entries(this.guidePreference.skipped_steps).filter(([key]) =>
        known.has(key)
      )
    );
    skipped[id] = step.fingerprint;
    this.pinnedSteps.delete(id);
    void this.patchGuide({ skipped_steps: skipped });
  }

  private unskipGuideStep(id: string): void {
    if (!this.guidePreference) return;
    const skipped = { ...this.guidePreference.skipped_steps };
    delete skipped[id];
    void this.patchGuide({ skipped_steps: skipped });
  }

  private openGuideTarget(target: GuideTarget): void {
    if (!('action' in target)) return;
    if (target.action === 'open-budget-limits' && this.canGuideBudgets)
      this.showBudgetDialog = true;
    if (target.action === 'open-invite') this.isInviteDialogOpen = true;
  }

  private handleGuideIntent(event: CustomEvent<{ intent: GuideIntent }>) {
    if (!this.guideOnServer) return;
    void this.patchGuide({ intent: event.detail.intent });
  }

  private get enabledToolsCount(): number {
    return this.tools.filter((tool) => tool.is_enabled).length;
  }

  private handleDeployAgentSuccess(event: CustomEvent): void {
    this.wizardDeployed = 'agent';
    const mockAgent = event.detail.agent;
    this.managedAgents = [mockAgent, ...(this.managedAgents || [])];
    this.totalAgentsCount = (this.totalAgentsCount || 0) + 1;
    this.requestUpdate();
  }

  private handleDeployFlowSuccess(event: CustomEvent): void {
    this.flowExecutionsCount = (this.flowExecutionsCount || 0) + 1;
    this.hasFlows = true;
    // The new flow onboards the account, which closes the takeover without
    // a deploy-wizard-done; this is the hand-over for that close.
    this.wizardDeployed = 'flow';
    this.handOverFromWizard();
    void this.fetchDashboardData();
    this.requestUpdate();
  }

  private handleDeployWizardDone(): void {
    this.dismissWelcomeCard();
    this.handOverFromWizard();
  }

  /**
   * After a deploy from the takeover, say what is next in one toast, so the
   * reader is not left on a page that changed under them. Nothing after
   * "Look around first" or the dismiss X (no deploy happened), and nothing
   * when no step remains.
   */
  private handOverFromWizard(): void {
    const deployed = this.wizardDeployed;
    this.wizardDeployed = null;
    if (!deployed) return;
    const next = collapsedGuideSteps(this.guideSteps)[0];
    if (!next) return;
    const lead = deployed === 'flow' ? 'Flow created.' : 'Connected.';
    this.announce(`${lead} Next: ${next.label}.`);
  }

  private announce(message: string): void {
    this.dispatchEvent(
      new CustomEvent('show-toast', {
        bubbles: true,
        composed: true,
        detail: { message },
      })
    );
  }

  private renderWelcomeCard() {
    if (!this.showWelcomeCard) {
      return nothing;
    }

    return html`
      <div
        class="welcome-container"
        style="background: transparent; width: 100%;  display: flex; flex-direction: column; align-items: center; padding: 0 0 var(--sl-spacing-large) 0; position: relative;"
      >
        <sl-button
          size="small"
          variant="text"
          style="position: absolute; right: 0; top: 0;"
          aria-label="Dismiss get started"
          @click=${() => this.dismissWelcomeCard({ intent: 'explore' })}
        >
          <sl-icon name="x-lg" label="Dismiss get started"></sl-icon>
        </sl-button>

        <span class="welcome-badge" aria-hidden="true"></span>

        <h2
          style="font-size: var(--console-text-h1); font-weight: 600; letter-spacing: -0.01em; color: var(--sl-color-neutral-900); margin: 0 0 var(--sl-spacing-medium) 0; text-align: center;"
        >
          Get started with Preloop
        </h2>
        ${
          this.ownerEmail
            ? html`
                <p
                  style="margin: 0 0 var(--sl-spacing-large); text-align: center; overflow-wrap: anywhere;"
                >
                  Waiting for an invitation? Ask your admin to invite
                  <strong>${this.ownerEmail}</strong>
                </p>
              `
            : nothing
        }

        <div
          class="welcome-content"
          style="width: 100%; display: flex; flex-direction: column; align-items: center;"
        >
          ${
            this.mountDeployWizard
              ? html`<preloop-deploy-wizard
                  remember-onboarding
                  .aiModels=${this.aiModels}
                  .modelsFromHost=${true}
                  .computeFeatureEnabled=${this.computeFeatureEnabled}
                  .edition=${this.edition}
                  .isAdmin=${this.isAdmin}
                  hide-cancel
                  show-explore
                  @guide-intent=${this.handleGuideIntent}
                  @deploy-custom-agent-success=${() =>
                    (this.wizardDeployed = 'agent')}
                  @deploy-agent-success=${this.handleDeployAgentSuccess}
                  @deploy-flow-success=${this.handleDeployFlowSuccess}
                  @deploy-wizard-done=${this.handleDeployWizardDone}
                ></preloop-deploy-wizard>`
              : nothing
          }
        </div>
      </div>
    `;
  }

  /**
   * Whether Next steps is drawn, and the rows of its collapsed list.
   *
   * Nothing is drawn until every input has resolved: the lists, the flags,
   * the guide read and the three compliance counts (empty arrays and null
   * counts before they land are not "the account has nothing"). Once drawn
   * for a load the card stays, and its rows keep their place while later
   * responses tick them done, until the next full load (DESIGN.md, Next
   * steps and the flash it used to cause).
   */
  private get nextStepsView(): {
    steps: ResolvedStep[];
    collapsed: ResolvedStep[];
  } | null {
    // The new Home replaces the checklist with Your plan, when there is one.
    if ((this.briefing && this.planShown) || this.nextStepsHidden) return null;
    if (!this.nextStepsInputsResolved || !this.guideResolved) return null;
    if (!guideInputsResolved(this.guideInputs)) return null;
    const steps = this.guideSteps;
    const collapsed = collapsedGuideSteps(
      steps,
      new Set(this.pinnedSteps.keys())
    );
    if (!this.nextStepsPainted && !collapsed.some(isOpenStep)) return null;
    return { steps, collapsed };
  }

  private renderNextStepsCard(
    view: { steps: ResolvedStep[]; collapsed: ResolvedStep[] } | null
  ) {
    if (!view) return nothing;
    return html`<next-steps-card
      .steps=${view.steps}
      .pinned=${new Set(this.pinnedSteps.keys())}
      ?skippable=${this.guideOnServer}
      @guide-step-open=${(event: CustomEvent<{ target: GuideTarget }>) =>
        this.openGuideTarget(event.detail.target)}
      @guide-step-skip=${(event: CustomEvent<{ id: string }>) =>
        this.skipGuideStep(event.detail.id)}
      @guide-step-unskip=${(event: CustomEvent<{ id: string }>) =>
        this.unskipGuideStep(event.detail.id)}
      @next-steps-hide=${() => void this.hideNextSteps()}
    ></next-steps-card>`;
  }

  /** The page range, from the Usage card or the Inventory: one range. */
  private onRangeChange = (event: CustomEvent<{ value: string }>) => {
    event.stopPropagation();
    this.gatewayTimeRange =
      normalizeTimeRangeKey(event.detail.value) ?? DEFAULT_USAGE_RANGE;
    try {
      localStorage.setItem(USAGE_RANGE_STORAGE_KEY, this.gatewayTimeRange);
    } catch {
      // Non-fatal: the range still applies for this session.
    }
    this.changeUsageRange();
  };

  private renderUsageCard() {
    return html`
      <usage-card
        .summary=${this.gatewaySummary}
        .priorSummary=${this.priorGatewaySummary}
        .policies=${this.budgetPolicies}
        .policiesRead=${this.budgetPoliciesReadable}
        .loading=${this.fetchingGatewaySummary || this.fetchingBudget}
        ?updating=${this.updatingUsage}
        .error=${this.error}
        .timeRange=${this.gatewayTimeRange}
        .series=${
          this.usageSeriesRange === this.gatewayTimeRange
            ? this.usageSeries
            : null
        }
        .seriesGranularity=${this.usageSeriesGranularity}
        ?seriesLoading=${this.usageSeriesRange !== this.gatewayTimeRange}
        .toolCallsCount=${this.toolCallsCount}
        @range-change=${this.onRangeChange}
        @configure-limits=${() => (this.showBudgetDialog = true)}
      ></usage-card>
    `;
  }

  private attentionTimer?: number;

  private cancelAttentionPreload(): void {
    window.clearTimeout(this.attentionTimer);
  }

  /** Only warm the ungated inbox module after sustained mouse or keyboard intent. */
  private scheduleAttentionPreload(event: PointerEvent | FocusEvent): void {
    const link = event.currentTarget as HTMLAnchorElement;
    if (
      event instanceof PointerEvent
        ? event.pointerType !== 'mouse'
        : !link.matches(':focus-visible')
    )
      return;
    this.cancelAttentionPreload();
    this.attentionTimer = window.setTimeout(() => {
      const connection = (
        navigator as Navigator & { connection?: { saveData?: boolean } }
      ).connection;
      if (
        !link.isConnected ||
        document.visibilityState !== 'visible' ||
        connection?.saveData ||
        customElements.get('attention-view')
      )
        return;
      void consoleRouteLoaders['attention-view']().catch(() => {
        // Navigation owns errors. A speculative load must never interrupt Overview.
      });
    }, 120);
  }

  private renderAttentionLink(inStrip = false) {
    return html`<a
      class="attention-strip-all"
      href=${isNewConsole() ? '/console/inbox' : '/console/attention'}
      aria-label=${inStrip ? 'View all items needing attention' : 'Attention'}
      @pointerenter=${this.scheduleAttentionPreload}
      @pointerleave=${this.cancelAttentionPreload}
      @focus=${this.scheduleAttentionPreload}
      @blur=${this.cancelAttentionPreload}
      >${inStrip ? 'View all' : 'Attention'}</a
    >`;
  }

  /** Keep the highest-priority issue readable and the full queue one click away. */
  private renderAttentionStrip() {
    const session = currentConsoleSession();
    const waiting = session?.waiting;
    const all =
      waiting === 0
        ? this.attentionItems.filter((item) => item.kind !== 'approval')
        : this.attentionItems;
    // Low-tone items (a model priced at $0) are a question, not a problem.
    // They never take a slot from something that is actually wrong, so the
    // strip shows them only when nothing louder is open.
    const loud = all.filter((item) => item.severity !== 'low');
    const lowOnly = loud.length === 0;
    const items = lowOnly ? all : loud;
    if (items.length === 0) return this.prices.recovery();
    const [item] = items;
    const models = item.evidence?.unpricedModels;
    const gap = models?.length === 1 ? models[0].gap : undefined;
    const total = inboxWaiting();
    const countLabel =
      session?.enabled && !lowOnly
        ? total
          ? `${this.formatNumber(total)} waiting`
          : 'Needs attention'
        : `${this.formatNumber(items.length)} ${lowOnly ? 'worth a look' : 'need attention'}`;

    return html`
      <div class="attention-strip ${lowOnly ? 'low-only' : item.severity}">
        <sl-icon
          class="attention-strip-icon"
          name=${lowOnly ? 'info-circle' : 'exclamation-triangle'}
          aria-hidden="true"
        ></sl-icon>
        <span class="attention-strip-count">${countLabel}</span>
        <div class="attention-strip-items">
          <a class="attention-chip-link" href=${attentionItemAnchor(item.id)}
            >${item.title}</a
          >
          ${gap ? html`<span> · ${gap.model_alias}</span>` : nothing}
          ${item.detail ? html`<span> · ${item.detail}</span>` : nothing}
          ${
            item.action?.event === 'configure-limits'
              ? html`<button
                  class="attention-action"
                  type="button"
                  @click=${() => (this.showBudgetDialog = true)}
                >
                  ${item.action.label}
                </button>`
              : html`<a
                  class="attention-action"
                  href=${item.action?.href || item.href}
                >
                  ${item.action?.href ? item.action.label : 'Open'}
                  <span aria-hidden="true">→</span>
                </a>`
          }
          ${gap ? this.prices.advice(gap, true) : nothing}
        </div>
        ${this.renderAttentionLink(true)}
      </div>
      ${this.prices.recovery()}
    `;
  }

  private get modelGatewayUrl(): string {
    return `${window.location.origin}${this.gatewayFormat}`;
  }

  private get toolFirewallUrl(): string {
    return `${window.location.origin}/mcp`;
  }

  private copyEndpoint(url: string, message: string): void {
    void navigator.clipboard.writeText(url);
    this.dispatchEvent(
      new CustomEvent('show-toast', {
        bubbles: true,
        composed: true,
        detail: { message },
      })
    );
  }

  /**
   * The host truncates and the path stays: a middle ellipsis without measuring
   * anything, so a long staging hostname never hides `/openai/v1`.
   */
  /**
   * The endpoint as a reader needs it: host first, path always.
   *
   * The scheme is dropped from the display (the copy button and the `title`
   * carry the exact URL) because on a card this narrow it costs seven
   * characters of hostname, and the path is what tells the two planes apart.
   * The host truncates from its end, the path never does: a middle ellipsis
   * in two spans, no width measuring.
   */
  private renderEndpoint(url: string) {
    const withoutScheme = url.replace(/^https?:\/\//, '');
    const separator = withoutScheme.indexOf('/');
    const head =
      separator === -1 ? withoutScheme : withoutScheme.slice(0, separator);
    const tail = separator === -1 ? '' : withoutScheme.slice(separator);
    return html`
      <span class="server-endpoint" title=${url}>
        <span class="endpoint-head">${head}</span
        ><span class="endpoint-tail">${tail}</span>
      </span>
    `;
  }

  /**
   * A dot, a plane, its endpoint and what it did. Green means the plane served
   * something in this window; it is never red, because a failure is a number
   * on the row and not a broken gateway.
   */
  private renderPlaneRow(options: {
    name: string;
    served: boolean;
    url: string;
    copyMessage: string;
    docsHref: string;
    docsLabel: string;
    stats: string[];
    formatSelect?: boolean;
    /** True while the request behind the dot and the numbers is in flight. */
    pending?: boolean;
  }) {
    const pending = options.pending === true;
    return html`
      <div class="plane-row">
        <span class="plane-name-cell">
          <span
            class="plane-dot ${
              pending ? 'pending' : options.served ? 'served' : ''
            }"
            aria-hidden="true"
          ></span>
          <span class="plane-name">${options.name}</span>
        </span>
        <span class="plane-endpoint">
          ${
            options.formatSelect
              ? html`<select
                  class="format-select"
                  aria-label="Gateway API format"
                  .value=${this.gatewayFormat}
                  @change=${(event: Event) =>
                    (this.gatewayFormat = (event.target as HTMLSelectElement)
                      .value as GatewayFormat)}
                >
                  <option value="/openai/v1">OpenAI</option>
                  <option value="/anthropic/v1">Anthropic</option>
                  <option value="/google/v1">Gemini</option>
                </select>`
              : nothing
          }
          ${this.renderEndpoint(options.url)}
          <sl-tooltip content="Copy URL">
            <sl-icon-button
              name="clipboard"
              label="Copy URL"
              @click=${() =>
                this.copyEndpoint(options.url, options.copyMessage)}
            ></sl-icon-button>
          </sl-tooltip>
          <sl-tooltip content=${options.docsLabel}>
            <a class="plane-docs" href=${options.docsHref} target="_blank">
              <sl-icon name="info-circle"></sl-icon>
            </a>
          </sl-tooltip>
        </span>
        ${
          // `sl-skeleton` carries no role, so a label on it is not reliably
          // announced. The cell itself says it is waiting, and the skeleton
          // is decoration inside it.
          pending
            ? html`<span
                class="plane-stats"
                role="status"
                aria-busy="true"
                aria-label="Loading ${options.name.toLowerCase()} activity"
              >
                <sl-skeleton effect="none" aria-hidden="true"></sl-skeleton>
              </span>`
            : html`<span class="plane-stats">
                ${
                  options.served
                    ? options.stats.join(' · ')
                    : html`<span class="plane-quiet">No traffic yet</span>`
                }
              </span>`
        }
      </div>
    `;
  }

  /** Nothing is connected yet: one line and the command that changes that. */
  private renderConnectFirstAgent() {
    const command = 'preloop agents onboard';
    return html`
      <div class="connect-first">
        <span>Connect your first agent</span>
        <span class="connect-command">
          <code>${command}</code>
          <sl-tooltip content="Copy command">
            <sl-icon-button
              name="clipboard"
              label="Copy command"
              @click=${() => this.copyEndpoint(command, 'Command copied')}
            ></sl-icon-button>
          </sl-tooltip>
        </span>
        <a class="header-action-link" href="/console/agents">Onboard</a>
      </div>
    `;
  }

  /**
   * Counts on the gateway rows follow the console rule: whole under 1000,
   * compact above it (`13.9K`). The row has to hold two numbers and a path
   * on a card that is a third of the window wide.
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

  private get modelGatewayStats(): string[] {
    const requests = this.gatewaySummary?.total_requests || 0;
    const failed = this.gatewaySummary?.failed_requests || 0;
    const rateLimited =
      this.rateLimitReport?.totals?.rate_limited_requests || 0;
    // A zero we do not measure is worse than a figure we leave out.
    const stats = [
      `${this.formatCompactNumber(requests)} request${requests === 1 ? '' : 's'}`,
    ];
    if (failed > 0) stats.push(`${this.formatCompactNumber(failed)} failed`);
    if (rateLimited > 0) {
      stats.push(`${this.formatCompactNumber(rateLimited)} rate limited`);
    }
    return stats;
  }

  private get toolFirewallStats(): string[] {
    const calls = this.toolCallsCount || 0;
    const failed = this.failedToolCallsCount || 0;
    const stats = [
      `${this.formatCompactNumber(calls)} tool call${calls === 1 ? '' : 's'}`,
    ];
    if (failed > 0) stats.push(`${this.formatCompactNumber(failed)} failed`);
    return stats;
  }

  /**
   * What the gateway is doing, one row per plane. The five inventory counts
   * that used to live here are the strip under the page title now: this card
   * is about traffic, not about how many things exist.
   */
  private renderGatewayCard() {
    // The prompt is the one thing on this card that a later response can
    // retract, so it waits for the agents list; the two rows never do. Until
    // the onboarding state is confirmed the card keeps its own shape with the
    // status and the metrics left blank (D32).
    const promptOnboarding =
      this.onboardingResolved &&
      this.managedAgents.length === 0 &&
      this.totalAgentsCount === 0;
    // An answer already in hand (the session cache, or the range before this
    // one) beats a skeleton over it: a slower call never blanks a row that
    // already has numbers (D32).
    const modelStatsPending =
      this.fetchingGatewaySummary && !this.gatewaySummary;
    const toolStatsPending = this.fetchingAudit && this.toolCallsCount === 0;
    return html`
      <sl-card class="content-card gateway-card">
        <div slot="header" class="card-header-with-action">
          <div class="chart-header">Gateway</div>
          <div class="gateway-header-meta">
            <span>${this.gatewayRangeLabel}</span>
            ${
              this.apiKeysCount !== null
                ? html`<span class=${isNewConsole() ? 'key-count' : ''}
                    >${this.formatNumber(this.apiKeysCount)} active API
                    key${this.apiKeysCount === 1 ? '' : 's'}</span
                  >`
                : isNewConsole() && this.fetchingMCPAndTools
                  ? html`<sl-skeleton class="key-count"></sl-skeleton>`
                  : nothing
            }
            <a href="/console/settings/api-keys" class="header-action-link"
              >Manage keys</a
            >
          </div>
        </div>

        ${
          promptOnboarding
            ? this.renderConnectFirstAgent()
            : html`
                ${this.renderPlaneRow({
                  name: 'Model gateway',
                  served: (this.gatewaySummary?.total_requests || 0) > 0,
                  url: this.modelGatewayUrl,
                  copyMessage: 'Model gateway URL copied',
                  docsHref: 'https://docs.preloop.ai/guide/ai-proxy',
                  docsLabel: 'Model gateway docs',
                  stats: this.modelGatewayStats,
                  formatSelect: true,
                  pending: modelStatsPending,
                })}
                ${this.renderPlaneRow({
                  name: 'Tool firewall',
                  served: (this.toolCallsCount || 0) > 0,
                  url: this.toolFirewallUrl,
                  copyMessage: 'Tool firewall URL copied',
                  docsHref: 'https://docs.preloop.ai/guide/mcp-server',
                  docsLabel: 'Tool firewall docs',
                  stats: this.toolFirewallStats,
                  pending: toolStatsPending,
                })}
              `
        }
      </sl-card>
    `;
  }

  /**
   * The Inventory tabs read two phases: a cheap list (agents, flows, models,
   * tools) that paints the row, then a usage request that fills the number
   * cells. Agents come from the agents list, their numbers from the gateway summary's
   * per-agent breakdown (`usage_by_agent`, the page range, by the same
   * attribution as the agents list and the agent page). Flows come from the flows list joined to the
   * executions the page already fetches. Models come from the AI models list
   * joined to `ai-models/overview`. Tools come from the tool catalogue joined
   * to `usage_by_tool`.
   */
  private get inventoryGatewayUsage(): OverviewInventoryUsage | undefined {
    return (
      (this.gatewayUsageRange === this.gatewayTimeRange
        ? this.gatewaySummary
        : this.snapshots.usage) ?? undefined
    );
  }

  private get inventoryAgentUsage(): OverviewAgentUsage | undefined {
    return this.gatewayAgentUsage?.range === this.gatewayTimeRange
      ? this.gatewayAgentUsage.data
      : this.snapshots.agentUsage;
  }

  private get inventoryAgentIdentities(): OverviewAgentIdentity[] {
    return (
      this.snapshots.agents?.rows ??
      this.managedAgents.map(overviewAgentIdentity)
    );
  }

  private get inventoryAgentRows(): InventoryAgentRow[] {
    const totals = agentUsageById(this.inventoryAgentUsage);
    const deferred = new Map(
      this.inventoryAgentUsage?.usage_by_agent?.map((row) => [
        row.agent_id,
        row.deferred_subscription_requests,
      ])
    );
    return this.inventoryAgentIdentities.map((agent) => {
      const usage = totals.get(agent.id);
      return {
        ...agent,
        requests: usage?.requests ?? 0,
        tokens: usage?.tokens ?? 0,
        tokenUsage: usage?.tokenUsage ?? null,
        cost: usage?.cost ?? 0,
        withoutSubscriptions: deferred.get(agent.id)
          ? null
          : (usage?.withoutSubscriptions ?? null),
        subscriptionRequests:
          deferred.get(agent.id) || usage?.subscriptionRequests || 0,
      };
    });
  }

  /**
   * Runs the page range contains, newest first. `$ est.` comes from the
   * range-scoped gateway summary, so runs, failures and the last run are
   * scoped the same way: one row of the table must not hold two time windows.
   */
  private get inventoryFlowExecutions(): Array<
    OverviewFlowRun & Partial<FlowExecution>
  > {
    return this.snapshots.runs ?? this.flowExecutions;
  }

  private get inRangeFlowExecutions() {
    const startMs = this.getGatewayStartMs();
    return this.inventoryFlowExecutions.filter((execution) => {
      if (!execution.start_time) return false;
      return parseUTCDate(execution.start_time).getTime() >= startMs;
    });
  }

  /**
   * True when the executions page came back full and its oldest row is still
   * inside the range: the account ran more than one page inside the window, so
   * the counts below are "from the most recent 100 runs", not "in the range".
   */
  private get flowRunsCapped(): boolean {
    const runs = this.inventoryFlowExecutions;
    if (runs.length < FLOW_EXECUTIONS_PAGE_SIZE) return false;
    const oldest = runs[runs.length - 1];
    if (!oldest?.start_time) return false;
    return (
      parseUTCDate(oldest.start_time).getTime() >= this.getGatewayStartMs()
    );
  }

  private get inventoryFlowRows(): InventoryFlowRow[] {
    const costs = new Map<string, number>();
    // Tokens come from the same per-flow aggregate as the cost, so the row
    // states the volume that earned the dollar figure over the same range.
    const tokens = new Map<string, GatewayTokenUsage | null>();
    for (const flow of this.inventoryFlowCosts ?? []) {
      if (flow.flow_id) {
        costs.set(flow.flow_id, flow.estimated_cost || 0);
        tokens.set(flow.flow_id, flow.token_usage || null);
      }
    }

    const runs = new Map<
      string,
      {
        runs: number;
        failed: number;
        last: (OverviewFlowRun & Partial<FlowExecution>) | null;
      }
    >();
    for (const execution of this.inRangeFlowExecutions) {
      if (!execution.flow_id) continue;
      const running = runs.get(execution.flow_id) || {
        runs: 0,
        failed: 0,
        last: null,
      };
      running.runs += 1;
      if (execution.status === 'FAILED') {
        running.failed += 1;
      }
      // The list arrives newest first, so the first row wins.
      running.last = running.last || execution;
      runs.set(execution.flow_id, running);
    }

    // Names for flows the list no longer holds come from every execution the
    // page fetched, in range or not: a deleted flow's spend is in the summary
    // and the row that carries it needs a name.
    const names = new Map<string, string>();
    for (const execution of this.inventoryFlowExecutions) {
      if (execution.flow_id && execution.flow_name) {
        names.set(execution.flow_id, execution.flow_name);
      }
    }

    const flows = this.snapshots.flows ?? this.flows;
    const known = new Set(flows.map((flow) => flow.id));
    const listed = flows.map((flow) => ({ id: flow.id, name: flow.name }));
    // A run whose flow was deleted still has spend in the window; show it
    // rather than losing the money. Only in-range spend or in-range runs earn
    // the row, so a flow that was deleted before the window opened is gone.
    for (const [flowId, name] of names) {
      if (!known.has(flowId) && (costs.has(flowId) || runs.has(flowId))) {
        listed.push({ id: flowId, name });
      }
    }

    return listed.map((flow) => {
      const counted = runs.get(flow.id);
      return {
        id: flow.id,
        name: flow.name,
        lastRun: counted?.last
          ? {
              id: counted.last.id,
              status: counted.last.status,
              start_time: counted.last.start_time,
              end_time: counted.last.end_time,
              trigger_subject: counted.last.trigger_subject,
              trigger_subject_url: counted.last.trigger_subject_url,
              trigger_event_details: counted.last.trigger_event_details,
              failure_category: counted.last.failure_category,
              failure_cause: counted.last.failure_cause,
            }
          : null,
        runs: counted?.runs ?? 0,
        failed: counted?.failed ?? 0,
        tokenUsage: tokens.get(flow.id) ?? null,
        cost: costs.get(flow.id) ?? 0,
      };
    });
  }

  /**
   * One row per configured model, plus the aliases the gateway still serves.
   *
   * Configured models come from the batch overview, which joins usage on the
   * model id. The account breakdown is only consulted for aliases that no
   * longer map to a configured model, so a model renamed at the gateway no
   * longer reads as zero traffic next to a phantom row for its old name.
   */
  private get inventoryModelRows(): InventoryModelRow[] {
    const models = this.snapshots.models ?? this.aiModels;
    const modelUsage =
      this.modelUsageRange === this.gatewayTimeRange
        ? this.aiModelOverview
        : (this.snapshots.modelUsage ?? []);
    const overview = new Map(
      modelUsage.map((item) => [item.ai_model_id, item])
    );
    const knownModelIds = new Set(models.map((model) => model.id));
    const withheld =
      this.modelSpendWithheld ||
      this.modelBreakdown === 'denied' ||
      !hasPermission(this.permissions, 'view_cost') ||
      this.modelUsageRange !== this.gatewayTimeRange;

    const rows: InventoryModelRow[] = models.map((model) => {
      const used = overview.get(model.id);
      return {
        id: model.id,
        alias: model.name,
        provider: model.provider_name || 'Unknown',
        requests: used?.total_requests ?? 0,
        tokens: used?.token_usage?.total_tokens ?? 0,
        tokenUsage: used?.token_usage ?? null,
        cost: withheld ? null : knownModelSpend(used),
        costWithheld: withheld,
      };
    });

    // Alias-only rows need a breakdown from this range too: the model
    // overview can finish first while the summary still holds old usage.
    // Aliases the gateway served that are no longer in the models list.
    const seenAliases = new Set<string>();
    for (const model of this.inventoryGatewayUsage?.usage_by_model || []) {
      const alias = model.model_alias || model.ai_model_id;
      if (!alias || seenAliases.has(alias)) continue;
      if (model.ai_model_id && knownModelIds.has(model.ai_model_id)) continue;
      if (models.some((known) => known.name === alias)) continue;
      seenAliases.add(alias);
      rows.push({
        id: model.ai_model_id,
        alias,
        provider: model.provider_name || 'Unknown',
        requests: model.request_count || 0,
        tokens: model.token_usage?.total_tokens || 0,
        tokenUsage: model.token_usage || null,
        cost:
          withheld ||
          this.modelBreakdown !== 'allowed' ||
          this.gatewayUsageRange !== this.gatewayTimeRange
            ? null
            : knownModelSpend(model),
        costWithheld: withheld,
      });
    }
    return rows;
  }

  /**
   * One row per active teammate. Spend reaches a person through the agents
   * they own, which is the only link the gateway records between a request
   * and a human; flows carry no owner at all, so there is no flows column.
   */
  private get inventoryDeviceRows(): InventoryDeviceRow[] {
    return this.snapshots.devices?.rows ?? this.liveInventoryDeviceRows;
  }

  private get liveInventoryDeviceRows(): InventoryDeviceRow[] {
    return this.fleetDevices.map((device) => {
      const chip = runnerStateChip(device.runner_state);
      const people = new Map<string, InventoryDeviceRow['people'][number]>();
      for (const user of device.users) {
        const key = user.id ? `id:${user.id}` : `label:${user.label}`;
        if (people.has(key)) continue;
        people.set(key, {
          id: user.id,
          label: user.label,
          href: user.id ? userHref(user.id) : null,
        });
      }
      return {
        key: device.device_key,
        name: deviceLabel(device),
        os: osLabel(device.os),
        href: fleetHref(device.device_key),
        people: [...people.values()],
        runnerState: device.runner_state,
        runnerLabel: chip.label,
        runnerLive: chip.variant === 'success',
        agentsGoverned: device.agents_onboarded,
        agentsUngoverned: device.agents_not_onboarded,
        lastSeenAt: device.last_seen_at,
      };
    });
  }

  /** Tabs whose list could not be read, so they do not claim "0". */
  private get unavailableInventoryTabs(): InventoryTab[] {
    const tabs: InventoryTab[] = [];
    for (const section of [
      'agents',
      'flows',
      'tools',
      'models',
      'users',
    ] as const) {
      if (
        this.unansweredInputs.has(section) &&
        this.snapshots[section] === undefined
      )
        tabs.push(section);
    }
    if (this.devicesUnavailable && this.snapshots.devices === undefined)
      tabs.push('devices');
    return tabs;
  }

  private get liveInventoryUserIdentities(): OverviewSnapshots['users']['rows'] {
    return this.accountUsers.map((user) => {
      const roles = [...(user.roles || []), ...(user.inherited_roles || [])]
        .map((role) => role?.name)
        .filter((name): name is string => Boolean(name));
      return {
        id: user.id,
        name: memberName(user) || 'Unknown',
        role: [...new Set(roles)].join(', '),
        lastLoginAt: user.last_login || null,
      };
    });
  }

  private get inventoryUserRows(): InventoryUserRow[] {
    const usage = this.inventoryAgentUsage?.usage_by_agent || [];
    const users =
      this.snapshots.users?.rows ?? this.liveInventoryUserIdentities;
    const agents = this.inventoryAgentIdentities;
    return users.map((user) => {
      const owned = usageForOwner(user.id, usage, agents);
      return {
        ...user,
        agentsOwned: owned.agents,
        tokens: owned.tokens,
        tokenUsage: owned.tokenUsage,
        cost: owned.cost,
        withoutSubscriptions: owned.deferredRequests
          ? null
          : owned.withoutSubscriptions,
        subscriptionRequests:
          owned.deferredRequests ?? owned.subscription?.request_count ?? 0,
      };
    });
  }

  private get inventoryToolRows(): InventoryToolRow[] {
    const usage = new Map<string, OverviewToolUsage>();
    for (const tool of this.inventoryGatewayUsage?.usage_by_tool || []) {
      usage.set(tool.tool_name, tool);
    }
    const missing =
      this.inventoryGatewayUsage?.tool_invocations_truncated === true
        ? null
        : 0;
    return (this.snapshots.tools ?? this.tools)
      .filter((tool) => tool.is_enabled)
      .map((tool) => {
        const used = usage.get(tool.name);
        return {
          name: tool.name,
          server: tool.source_name || 'Built in',
          calls: used?.invocation_count ?? missing,
          failed: used?.failed_invocations ?? missing,
        };
      });
  }

  /** Keep same-range values during refresh; never relabel another range. */
  private get usageColumnsPending(): boolean {
    return (
      !this.inventoryGatewayUsage &&
      (this.fetchingUsageBreakdown ||
        this.fetchingGatewaySummary ||
        this.updatingUsage)
    );
  }

  /**
   * Flows run/fail cells wait on executions. The $ cell waits on the
   * breakdown, which is a slower sibling, so the two flags stay separate.
   */
  private get flowUsagePending(): boolean {
    return (
      this.fetchingFlowUsage &&
      this.snapshots.runs === undefined &&
      this.flowExecutions.length === 0
    );
  }

  private get modelUsagePending(): boolean {
    return (
      this.modelUsageRange !== this.gatewayTimeRange &&
      this.snapshots.modelUsage === undefined &&
      (this.fetchingModelUsage ||
        this.fetchingGatewaySummary ||
        this.updatingUsage)
    );
  }

  private get inventorySnapshotRefreshing(): boolean {
    const saved = this.snapshots;
    return (
      (saved.agents !== undefined && this.fetchingAgents) ||
      (saved.devices !== undefined && this.fetchingDevices) ||
      (saved.flows !== undefined && this.fetchingFlows) ||
      (saved.models !== undefined && this.fetchingModels) ||
      (saved.tools !== undefined && this.fetchingTools) ||
      (saved.users !== undefined && this.fetchingUsers) ||
      (saved.runs !== undefined && this.fetchingFlowUsage) ||
      (saved.usage !== undefined && this.fetchingUsageBreakdown) ||
      (saved.flowUsage !== undefined && this.fetchingFlowCosts) ||
      (saved.agentUsage !== undefined && this.fetchingAgentUsage) ||
      (saved.modelUsage !== undefined && this.fetchingModelUsage)
    );
  }

  /**
   * One box for what the account has: the counts that used to sit in the
   * stat strip now label its tabs, and the page range drives every column.
   */
  private renderInventoryCard() {
    const source = this.inventoryAgentUsage;
    return html`
      <inventory-card
        @inventory-tab=${this.onInventoryTab}
        ?refreshing=${this.inventorySnapshotRefreshing}
        .agentRows=${this.inventoryAgentRows}
        .flowRows=${this.inventoryFlowRows}
        .modelRows=${this.inventoryModelRows}
        .toolRows=${this.inventoryToolRows}
        .userRows=${this.inventoryUserRows}
        .deviceRows=${this.inventoryDeviceRows}
        .devicesTotal=${this.snapshots.devices?.total ?? this.fleetDevicesTotal}
        ?showDevices=${this.canViewFleet}
        .unavailableTabs=${this.unavailableInventoryTabs}
        .agentsTotal=${this.snapshots.agents?.total ?? this.totalAgentsCount}
        .flowsTotal=${this.snapshots.flows?.length ?? this.totalFlowsCount}
        .modelsTotal=${this.snapshots.models?.length ?? this.aiModelsCount}
        .toolsTotal=${this.snapshots.tools?.filter((tool) => tool.is_enabled).length ?? this.enabledToolsCount}
        .usersTotal=${this.snapshots.users?.total ?? this.enabledUsersCount}
        ?showUsers=${this.canViewUsers}
        .rangeLabel=${this.gatewayRangeLabel}
        .timeRange=${this.gatewayTimeRange}
        .flowRunsCapped=${this.flowRunsCapped}
        ?loading=${this.loading}
        .loadingAgents=${this.fetchingAgents && this.snapshots.agents === undefined}
        .loadingFlows=${this.fetchingFlows && this.snapshots.flows === undefined}
        .loadingModels=${this.fetchingModels && this.snapshots.models === undefined}
        .loadingTools=${this.fetchingTools && this.snapshots.tools === undefined}
        .loadingUsers=${this.fetchingUsers && this.snapshots.users === undefined}
        .loadingDevices=${this.fetchingDevices && this.snapshots.devices === undefined}
        .deferredEstimate=${
          source?.usage_by_agent?.some(
            (row) => row.deferred_subscription_requests
          )
            ? {
                source,
                state: this.fetchingAgentUsage
                  ? 'refreshing'
                  : this.estimateRequest === source
                    ? 'loading'
                    : this.estimateFailed === source
                      ? 'failed'
                      : 'idle',
                load: () => {
                  if (source === this.inventoryAgentUsage)
                    void this.loadAgentEstimates();
                },
              }
            : undefined
        }
        .usageAvailable=${!!this.inventoryAgentUsage}
        .flowToolUsageAvailable=${!!this.inventoryGatewayUsage}
        .modelUsageAvailable=${this.modelUsageRange === this.gatewayTimeRange || this.snapshots.modelUsage !== undefined}
        ?usageLoading=${!this.inventoryAgentUsage && (this.fetchingAgentUsage || this.fetchingGatewaySummary || this.updatingUsage)}
        .usageLoadingFlows=${this.flowUsagePending}
        .flowCostAvailable=${!!this.inventoryFlowCosts}
        .usageLoadingFlowCost=${!this.inventoryFlowCosts && (this.fetchingFlowCosts || (!this.flowWindow && this.usageColumnsPending))}
        .usageLoadingModels=${this.modelUsagePending}
        .usageLoadingTools=${this.usageColumnsPending}
      ></inventory-card>
    `;
  }

  /**
   * How many approvals were decided inside the page range.
   *
   * Decisions are not inventory: an approval that has been answered is a
   * record of something that happened, so it belongs on the Audit trail
   * line and not in the Inventory box. Pending ones stay in the attention
   * strip, where there is something to do about them.
   */
  private get decidedApprovalsInRange(): number {
    const start = this.getGatewayStartMs();
    return this.decidedApprovalTimes.filter((time) => {
      const at = parseUTCDate(time).getTime();
      return Number.isFinite(at) && at >= start;
    }).length;
  }

  /**
   * True once every figure on the Audit trail line has answered for the
   * range on screen. The line arrives complete rather than growing an item
   * at a time under the reader's eyes, and a range change hides it until
   * the new window's numbers are in: a figure from the last window under a
   * new label is worse than no line.
   *
   * Sessions land with the fold (`loading`), decided approvals with the
   * inventory wave (`fetchingRecentExecutions`), and the audit count with
   * `fetchingAuditTrail`. `fetchingAudit` is the secondary pass
   * (exceptions, trackers, tool metrics) and is not a figure on this line.
   */
  private get auditTrailResolved(): boolean {
    return (
      !this.loading &&
      !this.fetchingRecentExecutions &&
      !this.fetchingAuditTrail
    );
  }

  /**
   * What the account did, kept as a record: approvals decided, sessions and
   * audit events in the page range, each a way into the page that holds
   * them. The Inventory box above says what the account has; this line says
   * what there is a trail of, and it is one line because a record nobody is
   * being asked to act on does not need a card.
   */
  private renderAuditTrail() {
    if (!this.auditTrailResolved) {
      return nothing;
    }
    const decided = this.decidedApprovalsInRange;
    const sessions = this.totalRuntimeSessionsCount;
    const events = this.auditEventCount;
    // Nothing has happened in this window, so there is no trail to offer.
    if (decided === 0 && sessions === 0 && !events) {
      return nothing;
    }
    const items = [
      decided > 0
        ? html`<a
            href="/console/approvals"
            title=${
              this.approvalsSampled
                ? `${this.gatewayRangePhrase} (from the most recent ${APPROVALS_PAGE_SIZE} approval requests)`
                : this.gatewayRangePhrase
            }
            >${this.formatNumber(decided)} approval${decided === 1 ? '' : 's'}
            decided</a
          >`
        : nothing,
      sessions > 0
        ? html`<a href="/console/runtime-sessions"
            >${this.formatNumber(sessions)}
            session${sessions === 1 ? '' : 's'}</a
          >`
        : nothing,
      // A figure we could not measure is omitted, never rendered as a zero.
      // A count that stopped at the server's cap is a floor: "10K+", with
      // the exact floor in the title, never "10,000" as if it were exact.
      events
        ? this.auditEventCountCapped
          ? html`<a
              href="/console/audit"
              title=${`At least ${this.formatNumber(events)} audit events`}
              >${this.formatCompactNumber(events)}+ audit events</a
            >`
          : html`<a href="/console/audit"
              >${this.formatNumber(events)} audit
              event${events === 1 ? '' : 's'}</a
            >`
        : nothing,
    ].filter((item) => item !== nothing);

    return html`
      <div class="audit-trail">
        <span class="audit-trail-label">Audit trail</span>
        <span class="audit-trail-range" title="Range set on the Usage card"
          >${this.gatewayRangeLabel}</span
        >
        <span class="audit-trail-items">${items}</span>
      </div>
    `;
  }

  /** "Nov 1": the Audit page's day filter for the page range. */
  private get auditStartDay(): string | null {
    const start = new Date(this.getGatewayStartDate());
    if (Number.isNaN(start.getTime())) return null;
    const pad = (n: number) => String(n).padStart(2, '0');
    return `${start.getFullYear()}-${pad(start.getMonth() + 1)}-${pad(start.getDate())}`;
  }

  /**
   * The window the pulse covers, in words. "All time" has no period, so the
   * pulse reads the last twelve months and says so.
   */
  private get pulseRangePhrase(): string {
    return normalizeTimeRangeKey(this.gatewayTimeRange) === 'all'
      ? 'in the last 12 months'
      : this.gatewayRangePhrase.toLowerCase();
  }

  /** The pulse on screen, only when it belongs to the range on screen. */
  private get currentPulse(): OverviewPulse | null {
    return (
      (this.pulseRange === this.gatewayTimeRange ? this.pulse : null) ??
      this.snapshots.pulse ??
      null
    );
  }

  /**
   * How active the fleet is and how much of it fails: the histogram over
   * the page range, then the live feed as a bounded preview.
   */
  private renderFleetActivity() {
    return html`
      <fleet-activity-card
        .pulse=${this.currentPulse}
        ?refreshing=${this.snapshots.pulse !== undefined && this.pulseInFlight?.range === this.gatewayTimeRange}
        ?failed=${this.pulseFailed && this.pulseRange === this.gatewayTimeRange && !this.currentPulse}
        .rangePhrase=${this.pulseRangePhrase}
        .feedContext=${{
          flows: this.flows,
          agents: this.managedAgents,
          executions: this.flowExecutions,
          budgetPolicies: this.budgetPolicies,
          users:
            this.fetchingUsers && !this.accountUsers.length
              ? undefined
              : this.accountUsers,
        }}
        usersFromHost
        ?canManageTools=${hasPermission(this.permissions, 'manage_tools') && hasPermission(this.permissions, 'view_audit_logs')}
        ?canDefineOutcomes=${hasPermission(this.permissions, 'manage_budgets')}
        @open-budget-limits=${() => (this.showBudgetDialog = true)}
      ></fleet-activity-card>
    `;
  }

  /** How much work the fleet delivered in the page range. */
  private renderDelivery() {
    const modern = isNewConsole();
    // The new console offers the account definition from the card, for
    // people who may manage it. A confirmed empty period with nowhere to go
    // is hidden; loading, unavailable and real outputs always show.
    const manage =
      modern &&
      this.profileUserId &&
      canManageDelivery(this.permissions, getNavigation()?.children.reports)
        ? '/console/delivery'
        : null;
    if (
      modern &&
      !manage &&
      isConfirmedEmptyDelivery(this.currentPulse, this.pulseFailed)
    )
      return nothing;
    return html`
      <delivery-card
        .manageHref=${manage}
        .pulse=${this.currentPulse}
        ?refreshing=${this.snapshots.pulse !== undefined && this.pulseInFlight?.range === this.gatewayTimeRange}
        ?failed=${this.pulseFailed && this.pulseRange === this.gatewayTimeRange && !this.currentPulse}
        .rangePhrase=${this.pulseRangePhrase}
        .timeRange=${this.gatewayTimeRange}
        ?hasSource=${
          this.trackers.length > 0 ||
          this.totalAgentsCount > 0 ||
          this.totalFlowsCount > 0
        }
      ></delivery-card>
    `;
  }

  /** Whether the fleet keeps to the account's standards, now and in range. */
  private renderCompliance() {
    const pulse = this.currentPulse;
    const failed =
      this.pulseFailed &&
      this.pulseRange === this.gatewayTimeRange &&
      !this.currentPulse;
    const period = (value: number | undefined): CheckValue =>
      failed ? 'unavailable' : pulse ? (value ?? 0) : null;
    const checks = buildComplianceChecks({
      discoveredNotOnboarded: this.discoveredNotOnboarded ?? null,
      unapprovedExtensions: this.unapprovedExtensions ?? null,
      outsideRequiredRunner: this.outsideRequiredRunner,
      budgetPolicies: this.fetchingBudget ? null : this.budgetPolicies,
      // A failed read is not a clean result.
      budgetFailed: this.unansweredInputs.has('budget'),
      redactions: period(pulse?.governance?.redactions),
      policyBlocks: period(pulse?.governance?.policy_blocks),
      startDay: this.auditStartDay,
    }).filter(
      (check) =>
        !(
          (check.id === 'not-onboarded' &&
            this.discoveredNotOnboarded === undefined) ||
          (check.id === 'unapproved-extensions' &&
            this.unapprovedExtensions === undefined)
        )
    );
    return html`
      <compliance-card
        .checks=${checks}
        .policiesConfigured=${
          this.fetchingTools || this.unansweredInputs.has('tools')
            ? null
            : this.hasToolPolicy
        }
        ?oss=${this.edition === 'oss'}
        .rangePhrase=${this.pulseRangePhrase}
        @open-budget-limits=${() => (this.showBudgetDialog = true)}
      ></compliance-card>
    `;
  }

  /** Next steps and the dialogs its steps open, without the operator cards. */
  private stepsShown?: boolean;
  private renderStepsOnly() {
    if (this.planShown) return nothing;
    return html`${this.renderNextStepsCard(this.nextStepsView)}
      <mcp-setup-dialog
        ?open=${this.showSetupDialog}
        @close=${() => (this.showSetupDialog = false)}
      ></mcp-setup-dialog>
      <budget-limits-dialog
        ?open=${this.showBudgetDialog}
        billingEnabled
        @budget-limits-hide=${() => (this.showBudgetDialog = false)}
        @budget-policies-changed=${this.handleBudgetPoliciesChanged}
      ></budget-limits-dialog>
      <preloop-invite-dialog
        ?open=${this.isInviteDialogOpen}
        @close=${() => {
          this.isInviteDialogOpen = false;
        }}
      ></preloop-invite-dialog>`;
  }

  private pendingSection() {
    return html`<div class="preparing" aria-hidden="true">
      ${Array.from({ length: 5 }, () => html`<sl-skeleton></sl-skeleton>`)}
    </div>`;
  }

  render() {
    if (this.showWelcomeCard) {
      return html`
        <div
          class="extra-wide"
          style="margin-top: var(--sl-spacing-large); display: flex; flex-direction: column; min-height: 80vh;"
        >
          ${isNewConsole() ? html`<inbox-needs-you></inbox-needs-you>` : this.renderAttentionLink()}
          ${this.renderWelcomeCard()}
        </div>
        <preloop-invite-dialog
          ?open=${this.isInviteDialogOpen}
          @close=${() => {
            this.isInviteDialogOpen = false;
          }}
        ></preloop-invite-dialog>
      `;
    }

    const modern = isNewConsole();
    if (this.briefing)
      return html`${
        // Each Home section reports its own failure; a legacy read error
        // behind Next steps must not paint a page-wide alert.
        this.error && !this.stepsOnly
          ? html`<sl-alert variant="danger" open>${this.error}</sl-alert>`
          : nothing
      }${this.renderOverview(modern)}`;
    return html`
      <view-header headerText="Overview" width="extra-wide">
        <span slot="meta" class="header-meta">
          ${isNewConsole() || this.attentionItems.length ? nothing : this.renderAttentionLink()}
          ${
            this.canOpenFleetMap
              ? html`<fleet-map-launcher
                  time-range=${this.gatewayTimeRange}
                  user-id=${this.profileUserId}
                  ?instance-admin=${this.isAdmin}
                ></fleet-map-launcher>`
              : nothing
          }
          <span
            class="updated-at"
            title=${
              this.lastUpdatedAt
                ? parseUTCDate(this.lastUpdatedAt).toLocaleString()
                : 'Not loaded yet'
            }
            >Updated ${this.renderLastUpdated()}</span
          >
        </span>
      </view-header>
      <div class="extra-wide" style="margin-bottom: var(--sl-spacing-large);">
        <allowance-notice></allowance-notice>
        ${
          this.error
            ? html`<sl-alert variant="danger" open>${this.error}</sl-alert>`
            : nothing
        }
        ${
          modern
            ? html`<inbox-needs-you
                @inbox-ready=${() => {
                  this.inboxReady = true;
                }}
              ></inbox-needs-you>`
            : this.renderAttentionStrip()
        }
        ${this.renderWelcomeCard()}
      </div>

      ${this.renderOverview(modern)}
    `;
  }

  private renderOverview(modern: boolean) {
    if (this.briefing && this.stepsOnly) return this.renderStepsOnly();
    // The strip and dashboard read independently. Keep the first fill in
    // skeletons until either one answers, so a slow queue can't block Home.
    if (
      modern &&
      (this.briefing || !this.inboxReady) &&
      this.fetchingMCPAndTools
    ) {
      return html`<div class="overview-grid extra-wide" aria-busy="true">
        ${this.pendingSection()}${this.pendingSection()}
      </div>`;
    }
    const nextSteps = this.nextStepsView;
    const guidePending =
      modern &&
      !this.briefing &&
      !this.nextStepsHidden &&
      !this.nextStepsPainted &&
      (!this.guideResolved ||
        this.fetchingMCPAndTools ||
        this.fetchingAgents ||
        this.fetchingFlows ||
        this.fetchingTools ||
        this.fetchingBudget ||
        this.fetchingRecentExecutions ||
        (this.userManagementEnabled && this.fetchingUsers));
    return html`<div
      class="overview-grid extra-wide ${modern ? 'with-inbox' : ''}"
    >
      <div class="main-stack">
        <div class="slot slot-gateway">${this.renderGatewayCard()}</div>
        <div class="slot slot-inventory">${this.renderInventoryCard()}</div>
        <div class="slot slot-fleet">
          ${this.renderFleetActivity()}${this.renderAuditTrail()}
        </div>
      </div>
      <div class="side-stack">
        ${
          nextSteps
            ? html`<div
                class="slot slot-next ${
                  nextSteps.collapsed.some(
                    (step) => step.kind === 'fix' && isOpenStep(step)
                  )
                    ? 'has-fix'
                    : ''
                }"
              >
                ${this.renderNextStepsCard(nextSteps)}
              </div>`
            : guidePending
              ? this.pendingSection()
              : nothing
        }
        <div class="slot slot-usage">${this.renderUsageCard()}</div>
        <div class="slot slot-delivery">${this.renderDelivery()}</div>
        <div class="slot slot-compliance">${this.renderCompliance()}</div>
      </div>
      <mcp-setup-dialog
        ?open=${this.showSetupDialog}
        @close=${() => (this.showSetupDialog = false)}
      ></mcp-setup-dialog>
      <budget-limits-dialog
        ?open=${this.showBudgetDialog}
        billingEnabled
        @budget-limits-hide=${() => (this.showBudgetDialog = false)}
        @budget-policies-changed=${this.handleBudgetPoliciesChanged}
      ></budget-limits-dialog>
      <preloop-invite-dialog
        ?open=${this.isInviteDialogOpen}
        @close=${() => {
          this.isInviteDialogOpen = false;
        }}
      ></preloop-invite-dialog>
    </div> `;
  }
}
