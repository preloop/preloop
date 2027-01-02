import { readTrail, startedBy, trailEvents, type RunTrail } from './run-trail';
import { agentText } from '../../utils/agent-text';
import { agentMarkdownCss } from '../../utils/markdown';
import { readRunOutput, type RunOutput } from '../../utils/run-output';
import { disclose } from '../../console-motion';
import { caseLines, readPull, type PullDetail } from '../../pull-request-cost';
import { SpendReadError } from '../../spend-api';
import { bindRetryAccess, retryDisplayedRun } from './execution-retry';
import { pressConsoleLink } from '../../console-transition';
import { runtimeSessionPathRedirect } from '../../utils/runtime-session-route';
import { openSessionWindow, sessionHref } from '../../utils/session-window';
import {
  currentConsoleSession,
  matchesConsoleReader,
  readKept,
} from '../../console-session';
import { SectionRefused, type ConsoleScope } from '../../console-read-cache';
import { getConsoleReaderIdentity } from '../../utils/console-auth-identity';
import { pageTitle } from '../../utils/page-title';
import {
  isNewConsole,
  preparedConsoleFrame,
  subscribeConsolePreferences,
} from '../../utils/console-preferences';
import '../../components/work-case';
import type { CaseStep, CaseTab, ChipTone } from '../../components/work-case';
import { formatElapsedCompact } from '../../utils/duration';
import {
  CaseReadError,
  invalidateCase,
  beginRunCase,
  readRunCase,
  type CaseLink,
  type RunApprovalEvidence,
  type RunCase,
} from '../../work-case-api';
import { visibleExecution, visibleEvent } from './execution-cost';
import { consoleHref } from '../../console-route-aliases';
import { blockedByMissingProfile } from '../../utils/verification-profile';
import { ExecutionSequence } from '../../utils/execution-sequence';
import { repeat } from 'lit/directives/repeat.js';
import { keyed } from 'lit/directives/keyed.js';
import { flowRuntimeLabel } from '../../utils/flow-runtime';
import { ConsoleStatus } from '../../controllers/console-status';
import {
  FollowLatest,
  jumpToLatestLabel,
} from '../../controllers/follow-latest';
import { formatUsd } from '../../utils/money';
import { errorHeadline } from '../../utils/attention';
import { plainFailure, runCause } from '../../utils/failure-category';
import { verdictChip } from '../../utils/delivery-report';
import { isSafeSubjectUrl } from '../../utils/execution-subject';
import { isUuid } from '../../utils/records-format';

import {
  LitElement,
  html,
  css,
  nothing,
  unsafeCSS,
  type TemplateResult,
} from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { unsafeHTML } from 'lit/directives/unsafe-html.js';
import { AnsiUp } from 'ansi_up';
import DOMPurify from 'dompurify';
import { router } from '../../router';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';

const ansiConverter = new AnsiUp();
import consoleStyles from '../../styles/console-styles.css?inline';
import { reducedMotionStyles } from '../../styles/reduced-motion';
import {
  getFlowExecution,
  getUserProfile,
  hasConsoleIdentity,
  ApiError,
  currentUserProfile,
  onApiCachesInvalidated,
  onUserProfileRead,
  type UserProfile,
  getFlowExecutionLifecycle,
  getFlow,
  sendCommandToExecution,
  getFlowExecutionMetrics,
  getFlowExecutionLogs,
  getFlowExecutionGatewayEvents,
  getFlowExecutionHostSessions,
  getFlowExecutionGatewayEvent,
  recoverNativeReview,
} from '../../api';
import type { HostExecSessionsResponse } from '../../api';
import type {
  FlowGatewayEvent,
  FlowGatewayEventsResponse,
  GatewayTokenUsage,
  GitCloneConfig,
} from '../../types';
import {
  formatLocalDateTime,
  formatLocalTime,
  formatRelativeTime,
  formatUTCDateTime,
  parseUTCDate,
} from '../../utils/date';
import { EventDetails } from '../../utils/event-details';
import { RUNNING_STATUSES, executionDurationText } from '../../utils/execution';
import { actionsFor } from '../../actions';
import {
  canRetryExecution,
  retryUnavailableReason,
  executionFlowUrl,
  isManualRepair,
} from '../../actions/flow-execution-actions';
import { confirmDialog, showToast } from '../../components/confirm-dialog';
import '../../components/resource-actions.ts';
import '../../components/operator-note-composer.ts';
import {
  executionCaseSentence,
  executionSubjectCss,
  executionSubjectText,
  executionSubjectUrl,
  isSubjectFallback,
  renderExecutionSubject,
} from '../../utils/execution-subject';
import {
  executionModelCss,
  executionStatusLabel,
  executionStatusVariant,
  toolCallStatusVariant,
  isExecutionRequestFailureStatus,
  parkWaitingSummary,
  type ExecutionPark,
  formatEstimatedCost,
  isWaitingForRunnerOwner,
  formatTokenCount,
  executionEffortSent,
  renderExecutionModel,
  renderExecutionRunner,
  type ExecutionEffectiveRequest,
  type ExecutionModelSource,
  type ExecutionModelUsage,
  type ExecutionRunner,
} from '../../utils/execution-presentation';
import { renderFailureCategoryChip } from '../../utils/failure-category';
import {
  renderResultSchemaErrors,
  type ResultSchemaValidation,
} from '../../utils/result-schema';
import '../../components/token-figures.ts';
import {
  inputTokensOf,
  outputTokensOf,
  tokenFiguresTitle,
} from '../../components/token-figures';
import '../../components/preloop-gateway-event.ts';
import '../../components/preloop-execution-continuation';
import '../../components/preloop-execution-tree';
import '../../components/view-header.ts';
import '../../components/execution-records-card';
import type { EarlyEvidence } from '../../components/execution-records-card';
import '../../components/execution-report-panel';
import '../../components/execution-platform-review';
import '../../components/flow-precheck-decision';
import type { PrecheckDocument } from '../../utils/flow-precheck';
import '../../components/execution-refinalize';
import '../../components/run-investigation';
import '../../components/execution-routing-receipt';
import { hasPermission } from '../../permissions';
import { renderReviewReport, reviewReport } from '../../utils/review-report';
import type { PlatformReviewRecord } from '../../utils/platform-review';
import { getEvidenceStatus, type EvidenceStatus } from '../../records-api';
import {
  findingsSummaryLabel,
  sameEvidencePack,
} from '../../utils/evidence-report';
import '../../components/json-tree.ts';
import '../../components/session-chat-view';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/icon-button/icon-button.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import '@shoelace-style/shoelace/dist/components/tab-group/tab-group.js';
import '@shoelace-style/shoelace/dist/components/tab/tab.js';
import '@shoelace-style/shoelace/dist/components/tab-panel/tab-panel.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/details/details.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import '@shoelace-style/shoelace/dist/components/tooltip/tooltip.js';
import { suggestedRepair } from '../../components/run-repair';
import { limitCauseLine, type RunLimit } from '../../utils/run-limit';
import {
  BILLING_NOT_RECORDED,
  billingAttribution,
} from '../../utils/billing-attribution';

interface FlowExecutionUpdate {
  log_id?: string;
  execution_id: string;
  timestamp: string;
  type: string;
  payload: any;
}

/** Stable runner row identity survives storage timestamps and line/message shaping. */
function executionLogIdentity(log: FlowExecutionUpdate): string {
  if (typeof log.log_id === 'string' && log.log_id) return `row:${log.log_id}`;
  // Legacy sources have no shared identity. Never collapse them by text alone.
  return JSON.stringify([log.type, log.timestamp, log.payload]);
}

/** Guide section on pinning an OpenRouter upstream for structured results. */
const STRUCTURED_RESULTS_DOCS_HREF =
  'https://docs.preloop.ai/guide/providers/openrouter/#structured-results-and-upstream-providers';

interface ExecutionUpstreamRoute {
  upstream_providers: { provider: string; request_count: number }[];
  final_answer_upstream_provider?: string | null;
  upstream_provider_pinned?: boolean;
  /** One sentence for a native-result failure that may depend on the host. */
  upstream_hint?: string | null;
}

interface FlowExecution {
  native_review_recoverable?: boolean;
  paused_project_revision?: number | null;
  agent_type?: string | null;
  pull_request?:
    import('../../delivery-reports-api').ExecutionPullRequest | null;
  id: string;
  flow_id: string;
  /** Set on the detail row, so the title paints before the flow loads. */
  flow_name?: string | null;
  /** Which limit stopped a failed run, when one did. */
  stop_limit?: RunLimit | null;
  status: string;
  start_time: string;
  end_time?: string;
  result?: any;
  model_alias?: string | null;
  provider_name?: string | null;
  models_used?: ExecutionModelUsage[] | null;
  /**
   * OpenRouter upstream providers that served this run's requests. Absent
   * for other routes and on older servers.
   */
  upstream_route?: ExecutionUpstreamRoute | null;
  /** What reached the provider, grouped. Absent on older servers. */
  effective_requests?: ExecutionEffectiveRequest[] | null;
  runner?: ExecutionRunner | null;
  actions_taken_summary?: any[];
  model_output_summary?: string;
  resolved_input_prompt?: string;
  trigger_event_details?: any;
  trigger_event_id?: string;
  agent_session_reference?: string;
  runtime_session_id?: string | null;
  error_message?: string;
  queued_reason?: string | null;
  routing_reason?: string | null;
  /**
   * Why an automatic stop ended this run, e.g. its pull request was merged
   * (#1032). Absent on a run an operator stopped and on older servers.
   */
  stop_reason?: string | null;
  /** Machine-readable cause of the automatic stop (`pr_merged`, ...). */
  stop_source?: string | null;
  /**
   * Which layer broke this run (#361). Absent on a run that did not fail and
   * on servers that do not derive it yet.
   */
  failure_category?: string | null;
  failure_cause?: string | null;
  /**
   * The captured result.json checked against the flow result schema (#868).
   * Null when the flow sets no schema.
   */
  result_schema_validation?: ResultSchemaValidation | null;
  /**
   * What Preloop posted on the pull request for a read-only review flow
   * with platform_review on. Null without the opt-in or on older servers.
   */
  platform_review?: PlatformReviewRecord | null;
  /**
   * The flow pre-check's decision document (#2541): what a run was started
   * with, or why it was skipped or failed. Null when no pre-check ran.
   */
  precheck?: PrecheckDocument | null;
  refinalization?: { at: string; user_name: string } | null;
  mcp_usage_logs?: any[];
  tool_calls_count?: number;
  total_tokens?: number | null;
  /** The in/out/cache split behind `total_tokens`, when the server attributes one. */
  token_usage?: GatewayTokenUsage | null;
  estimated_cost?: number | null;
  cost_withheld?: boolean;
  cost_is_partial?: boolean;
  /**
   * When the usage rows behind `estimated_cost` were last priced or
   * repriced. Absent when the run has no attributed gateway usage.
   */
  cost_priced_at?: string | null;
  /**
   * Publishing execution this repair resumes. Absent on a first publication.
   * Distinct from parent_execution_id (delegation tree).
   */
  resume_of?: string | null;
  continuation_navigation?: {
    original_execution_id: string;
    issue_url?: string | null;
    pr_url?: string | null;
    follow_ups: { id: string; status: string; start_time: string }[];
    follow_ups_truncated?: boolean;
  } | null;
  /**
   * Summed tokens and cost for the publishing execution plus every repair
   * that points at it. Absent when the row is not part of a multi-turn chain.
   */
  resume_totals?: {
    total_tokens: number;
    /** Null when a member's usage could not be priced (unknown, not free). */
    estimated_cost: number | null;
  } | null;
  execution_logs?: FlowExecutionUpdate[];
  /**
   * Why a WAITING_FOR_HUMAN run is waiting, and until when. Present only
   * while the run is parked on a decision.
   */
  park?: ExecutionPark | null;
}

/** Lifecycle changes alone leave the last metrics measurement valid. */
function sameUsage(a: FlowExecution | null, b: FlowExecution): boolean {
  return (
    a?.id === b.id &&
    a.estimated_cost === b.estimated_cost &&
    a.cost_priced_at === b.cost_priced_at &&
    a.cost_is_partial === b.cost_is_partial &&
    a.total_tokens === b.total_tokens &&
    a.token_usage?.total_tokens === b.token_usage?.total_tokens
  );
}

interface FlowExecutionLimits {
  max_total_tokens?: number;
  max_usd?: number;
  max_turns?: number;
}

interface Flow {
  retired_at?: string | null;
  is_enabled?: boolean;
  git_clone_config?: GitCloneConfig | null;
  id: string;
  name: string;
  description?: string;
  agent_type: string;
  trigger_event_source: string;
  trigger_event_type: string;
  ai_model_name?: string | null;
  /** Per-execution ceilings the run is measured against, when configured. */
  agent_config?: { limits?: FlowExecutionLimits } | null;
}

interface ToolActivityEntry {
  key: string;
  timestamp: string;
  toolName: string;
  serverName: string;
  status?: string;
  detail?: string;
  payload?: any;
}

/** Tabs of the execution page, in the order they are shown. */
const EXECUTION_TABS = [
  'timeline',
  'output',
  'report',
  'transcript',
  'logs',
  'input',
] as const;
type ExecutionTab = (typeof EXECUTION_TABS)[number];

const TAB_STORAGE_KEY = 'preloop.execution-view.tab';

/** Same threshold the session widget uses before it offers "jump to latest". */

function isExecutionTab(value: unknown): value is ExecutionTab {
  return (
    typeof value === 'string' &&
    (EXECUTION_TABS as readonly string[]).includes(value)
  );
}

function timelineTime(timestamp: string): number {
  const parsed = timestamp ? parseUTCDate(timestamp).getTime() : NaN;
  return Number.isNaN(parsed) ? 0 : parsed;
}

/**
 * Failed runs get one danger-toned line under the strip, so the first line
 * of the error is what has to fit; the full text lives in the Output tab.
 */
function firstErrorLine(message?: string | null): string {
  return errorHeadline(message);
}

/**
 * Why a stopped run stopped, when the server stopped it on its own: its
 * pull request was merged, closed or got a new head (#1032). The row's
 * error_message is overwritten by the orchestrator's generic "stopped by
 * user request" line once the container is gone, so stop_reason is the
 * durable answer.
 */
function automaticStopReason(execution: {
  status: string;
  stop_reason?: string | null;
}): string {
  if ((execution.status || '').toUpperCase() !== 'STOPPED') return '';
  return (execution.stop_reason || '').trim();
}

/**
 * What the runtime said about the container exit, in one readable line.
 *
 * The runner writes `container_termination` onto the stored result: it is the
 * only account of a run the agent never got to summarize, because a container
 * killed for memory leaves nothing but heartbeats behind. Buried in the result
 * tree that reads as noise, so the failure summary states the reason. What to
 * do about a memory kill is in the run's own error, which knows the limit.
 */
export interface ContainerTerminationNotice {
  reason: string;
  exitCode: number | null;
}

export function containerTerminationNotice(
  result: unknown
): ContainerTerminationNotice | null {
  if (!result || typeof result !== 'object') return null;
  const termination = (result as Record<string, unknown>).container_termination;
  if (!termination || typeof termination !== 'object') return null;

  const record = termination as Record<string, unknown>;
  const rawReason =
    typeof record.reason === 'string' ? record.reason.trim() : '';
  const oomKilled =
    record.oom_killed === true || rawReason.toLowerCase() === 'oomkilled';
  // A clean Kubernetes exit also carries a reason ("Completed"); that is
  // not a failure and must not render as one.
  if (!oomKilled && rawReason.toLowerCase() === 'completed') return null;
  const reason = oomKilled ? 'Out of memory' : rawReason;
  if (!reason) return null;

  return {
    reason,
    exitCode: typeof record.exit_code === 'number' ? record.exit_code : null,
  };
}

/**
 * The `error.error` (or `error`) field of a logfmt record, moved to the front.
 *
 * Agents log the failure as one logfmt line whose last field is the only one
 * that says what happened (`error.error="AI_APICallError: Insufficient
 * Balance"`). Read left to right that line is a timestamp, a level and a
 * span id, and the part a human needs is the part a narrow column drops.
 * Nothing is discarded: the rest of the record follows the lifted value.
 */
export function liftLogfmtErrorField(line: string): string {
  if (!line || !/\berror(?:\.\w+)?=/.test(line)) return line;
  for (const field of ['error.error', 'error']) {
    const pattern = new RegExp(
      `(?:^|\\s)${field.replace('.', '\\.')}=(?:"([^"]*)"|(\\S+))`
    );
    const match = line.match(pattern);
    if (!match) continue;
    const value = (match[1] ?? match[2] ?? '').trim();
    if (!value) continue;
    const rest = (
      line.slice(0, match.index) +
      line.slice((match.index || 0) + match[0].length)
    )
      .replace(/\s+/g, ' ')
      .trim();
    return rest ? `${value} · ${rest}` : value;
  }
  return line;
}

/** The provider's own sentence, out of whatever shape it arrived in. */
function providerErrorMessage(detail?: string | null): string {
  const text = (detail || '').trim();
  if (!text) return '';
  if (text.startsWith('{')) {
    try {
      const parsed = JSON.parse(text) as any;
      const message =
        parsed?.error?.message ?? parsed?.message ?? parsed?.error ?? '';
      if (typeof message === 'string' && message.trim()) {
        return message.trim();
      }
    } catch {
      // Not JSON after all; fall through to the raw first line.
    }
  }
  return liftLogfmtErrorField(firstErrorLine(text));
}

/**
 * Log rows the page asks for before it has painted anything else. The
 * newest ones: older rows load on demand. 500 rows of agent output were
 * megabytes on a long run (#1586).
 */
const INITIAL_LOGS_TAIL = 200;

/**
 * Model calls the page reads up front. Most runs make fewer, so for them the
 * first read is the whole list; a longer run shows its newest calls and the
 * timeline offers the rest.
 */
export const INITIAL_GATEWAY_EVENTS_TAIL = 200;

/**
 * Model calls one transcript page reads (#1208). A long run replays its whole
 * conversation in every call, so the transcript reads the newest calls with
 * replayed history elided and fetches older ones on request, rather than
 * every call's full payload at once.
 */
export const TRANSCRIPT_PAGE_SIZE = 25;

/** Messages each call keeps on a transcript page; matches Talk. */
export const TRANSCRIPT_HISTORY_WINDOW = 40;

/** Timeline rows drawn at first, and how many more each "earlier" click adds. */
export const TIMELINE_ROWS_SHOWN = 60;
const TIMELINE_ROWS_STEP = 100;

/**
 * The gateway-events endpoint returns every log row of the execution; only
 * the model calls carry request/response detail worth a card.
 */
function isModelGatewayCall(event: FlowGatewayEvent): boolean {
  return (event.type || '').includes('model_gateway_call');
}

type LinkedApproval = RunApprovalEvidence & { link: CaseLink };

function approvalResult(item: RunApprovalEvidence): string {
  const scope = {
    once: 'once',
    session: 'for this session',
    always: 'for future calls',
  };
  const automatic = {
    ai: 'Approved by AI review',
    timeout: 'Approved on timeout',
    unreviewed: 'Approved without review',
  };
  const labels = {
    pending: item.deadline_passed
      ? 'Deadline passed · Decision unavailable'
      : 'Requested · Pending decision',
    approved: item.automatic
      ? automatic[item.automatic]
      : item.scope
        ? `Approved ${scope[item.scope]}`
        : 'Approved',
    declined: item.automatic === 'ai' ? 'Denied by AI review' : 'Denied',
    expired: 'Not answered',
    cancelled: 'Cancelled',
  };
  const wait =
    item.wait_seconds == null
      ? ''
      : ' after ' + formatElapsedCompact(item.wait_seconds * 1000);
  const missingScope =
    item.status === 'approved' && !item.automatic && !item.scope;
  return (
    labels[item.status] + wait + (missingScope ? ' · Scope unavailable' : '')
  );
}

function casePrice(cost: NonNullable<RunCase['cost']>): string {
  if (
    cost.estimated_cost === 0 &&
    cost.metered &&
    !cost.partial &&
    !cost.unpriced_requests
  )
    return '$0.00';
  return formatEstimatedCost(cost.estimated_cost);
}

function shortenIdentifier(value: string, length = 8): string {
  if (!value) return '';
  return value.length <= length ? value : `${value.slice(0, length)}…`;
}

/** One entry of the merged timeline before consecutive log lines are folded. */
interface TimelineItem {
  kind: 'gateway' | 'tool' | 'status' | 'log' | 'trail';
  body?: TemplateResult;
  key: string;
  timestamp: string;
  gatewayEvent?: FlowGatewayEvent;
  tool?: ToolActivityEntry;
  log?: FlowExecutionUpdate;
  statusLabel?: string;
  statusVariant?: string;
  statusDetail?: string;
}

/** A timeline entry as rendered: either one event or a run of log lines. */
type TimelineRow =
  | { kind: 'event'; key: string; timestamp: string; item: TimelineItem }
  | {
      kind: 'logs';
      key: string;
      timestamp: string;
      logs: FlowExecutionUpdate[];
    };

type ReviewOutcome =
  { childId: string } | { refusal: string; status: number } | { unknown: true };

interface ReviewAttempt {
  controller: AbortController;
  current: () => boolean;
  trigger: HTMLElement;
  outcome?: ReviewOutcome;
}

@customElement('flow-execution-view')
export class FlowExecutionView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  // Vaadin Router lifecycle callback
  onBeforeEnter(location: any) {
    if (location.params.executionId !== this.executionId) {
      this.dismissReview();
      this.renewedRun = undefined;
      if (this.accessWithdrawn) this.executionGeneration++;
    }
    this.executionId = location.params.executionId;
  }

  static styles = [
    reducedMotionStyles,
    unsafeCSS(consoleStyles),
    unsafeCSS(executionSubjectCss),
    unsafeCSS(executionModelCss),
    unsafeCSS(agentMarkdownCss),
    css`
      sl-button.pending {
        opacity: 0.7;
      }
      :host {
        display: block;
      }
      /* New console run case: parts slotted into work-case. */
      .case-stroke {
        display: inline-block;
        width: 12em;
        height: 0.8em;
        border-radius: 4px;
        background: var(--sl-color-neutral-200);
      }
      .case-side {
        display: flex;
        flex-direction: column;
        gap: 12px;
        background: var(--console-surface);
        border: var(--console-card-border);
        border-radius: var(--console-card-radius);
        padding: 16px 18px;
      }
      .case-side-buttons {
        display: flex;
        flex-wrap: wrap;
        gap: 8px;
      }
      .case-attempts {
        display: flex;
        flex-direction: column;
        gap: 4px;
      }
      .case-attempt {
        font-size: var(--console-text-meta);
        min-height: 28px;
        display: flex;
        align-items: center;
        gap: 4px;
      }
      .case-attempt[aria-current='page'] {
        font-weight: 600;
        color: inherit;
        text-decoration: none;
      }
      .case-more .header-actions {
        display: flex;
        flex-wrap: wrap;
        gap: 8px;
        align-items: center;
      }
      .case-run-details {
        margin-top: 16px;
      }
      .run-reference {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        gap: 4px 24px;
        margin-bottom: 12px;
      }
      /* Closed it is a word in the line; open it takes the width it needs. */
      .run-reference execution-routing-receipt {
        flex: 0 1 auto;
        min-width: 0;
        margin: 0;
      }
      .case-run-details > summary {
        cursor: pointer;
        font-weight: 600;
        min-height: 32px;
        display: flex;
        align-items: center;
      }
      .case-repair-links {
        display: flex;
        flex-wrap: wrap;
        gap: 8px 16px;
      }
      @media (max-width: 767px), (pointer: coarse) {
        .case-attempt,
        .case-run-details > summary,
        .case-side-buttons sl-button,
        .case-more sl-button,
        .case-repair-links a {
          min-height: 44px;
          display: inline-flex;
          align-items: center;
        }
        /* Header actions are touch targets too. */
        sl-button[slot='actions'] {
          --sl-input-height-small: 44px;
        }
      }
      .page-loading {
        display: flex;
        flex-direction: column;
        align-items: center;
        justify-content: center;
        padding: 48px;
        gap: 16px;
      }
      .recovery-notice {
        margin-bottom: var(--sl-spacing-medium);
      }
      .recovery-options {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
        margin-top: var(--sl-spacing-small);
      }
      .back-row {
        margin-bottom: var(--sl-spacing-small);
        margin-left: -12px;
      }
      /* Body size, not meta: this line says what the run was about, and on
         this page that is second in importance only to the flow name. */
      .execution-subject-line {
        font-size: var(--console-text-body);
        margin-top: var(--sl-spacing-2x-small);
        max-width: 100%;
      }
      .status-pill {
        display: flex;
        align-items: center;
        gap: 8px;
      }
      .resume-line {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        margin-top: var(--sl-spacing-2x-small);
      }
      .resume-line a {
        color: var(--sl-color-primary-600);
        text-decoration: none;
      }
      .resume-line a:hover {
        text-decoration: underline;
      }
      /* #1692: the issue and PR links are one line, not a boxed card; the
         box only appears when there are follow-up runs to list. */
      .status-row {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        gap: 0 24px;
        /* Tucked under the summary strip: it reads as the strip's last line. */
        margin: -16px 0 -8px;
      }
      .status-row:not(:has(:not(preloop-execution-continuation[data-empty]))) {
        display: none;
      }
      .status-row > * {
        margin: 0;
      }
      .continuation-navigation {
        margin: 0;
      }
      .continuation-navigation:not(.has-follow-ups) sl-button::part(base) {
        height: auto;
        line-height: 1.6;
      }
      .continuation-navigation.has-follow-ups {
        margin-bottom: var(--sl-spacing-medium);
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-small);
      }
      .continuation-navigation li {
        margin-block: var(--sl-spacing-small);
        color: var(--console-meta-color);
      }
      .continuation-navigation a {
        color: var(--sl-color-primary-600);
      }
      .published-prs {
        margin: var(--sl-spacing-medium) 0;
      }
      .published-prs ul {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small) var(--sl-spacing-large);
        list-style: none;
        padding: 0;
        margin: var(--sl-spacing-x-small) 0 0;
      }
      .published-prs li {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
      }
      /* One of the page's two ambient animations: the dot that says this run
         is still going. The chip beside it stays a soft tint. */
      .status-dot {
        width: 8px;
        height: 8px;
        border-radius: 50%;
        background: var(--sl-color-primary-600);
        animation: execution-pulse 2s infinite;
      }
      @keyframes execution-pulse {
        0%,
        100% {
          opacity: 1;
        }
        50% {
          opacity: 0.4;
        }
      }
      .header-actions {
        display: flex;
        align-items: center;
        justify-content: flex-end;
        flex: 1;
        min-width: 0;
        gap: 8px;
        flex-wrap: wrap;
      }
      @media (max-width: 640px) {
        .header-actions {
          flex-basis: 100%;
        }
      }
      /* The facts about the run live on one hairline row, not in five boxes:
         labels in the meta register, values in body ink. */
      .summary-strip {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        gap: 8px 28px;
        padding: 12px 0;
        border-top: 1px solid var(--console-hairline);
        border-bottom: 1px solid var(--console-hairline);
        margin-bottom: 4px;
      }
      .host-sessions {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        gap: 4px 20px;
        margin: -8px 0 16px;
      }
      .host-session {
        display: inline-flex;
        align-items: baseline;
        gap: 6px;
        min-width: 0;
      }
      .strip-item {
        display: flex;
        align-items: baseline;
        gap: 6px;
        min-width: 0;
      }
      .strip-label {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .strip-value {
        display: inline-flex;
        align-items: baseline;
        gap: 6px;
        color: var(--sl-color-neutral-900);
        font-size: var(--console-text-body);
        font-variant-numeric: tabular-nums;
        overflow-wrap: anywhere;
      }
      .strip-note {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .upstream-hint {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .strip-code {
        font-family: var(--sl-font-mono);
        font-size: var(--console-text-meta);
      }
      .strip-link {
        color: var(--sl-color-primary-700);
        font-family: var(--sl-font-mono);
        font-size: var(--console-text-meta);
        text-decoration: none;
      }
      .strip-link:hover,
      .strip-link:focus-visible {
        text-decoration: underline;
      }
      button.strip-link {
        background: none;
        border: 0;
        cursor: pointer;
        font-family: inherit;
        padding: 0;
      }
      .strip-value sl-copy-button::part(button) {
        padding: 0 2px;
      }
      /* Red appears twice on this page: the status pill and this line. */
      .error-line {
        display: flex;
        align-items: flex-start;
        gap: 8px;
        margin: -4px 0 16px;
        color: var(--sl-color-danger-700);
        font-size: var(--console-text-body);
      }
      .error-line sl-icon {
        flex-shrink: 0;
        margin-top: 3px;
      }
      /* One unwrapped logfmt record cut at the viewport hid the only part
         that said what happened. Three lines that wrap, and the rest stays
         in the Output tab. */
      .error-line .error-text {
        display: -webkit-box;
        -webkit-box-orient: vertical;
        -webkit-line-clamp: 3;
        line-clamp: 3;
        overflow: hidden;
        overflow-wrap: anywhere;
        white-space: normal;
      }
      /* The line plus its "Show full error" control, which opens Output. */
      /* #1692: the error and its "Show full error" share one line. */
      .error-block-line {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        gap: 0 8px;
        margin: -4px 0 12px;
      }
      .error-block-line .error-line {
        margin: 0;
      }
      .error-block-line .show-full-error::part(base) {
        padding-left: 0;
        height: auto;
        line-height: 1.6;
      }
      .records-after-tabs {
        display: block;
        margin-top: var(--sl-spacing-large);
      }
      /* A run the server stopped because its pull request moved on is not
         broken: neutral, and it says why. */
      .stop-line {
        display: flex;
        align-items: flex-start;
        gap: 8px;
        margin: -4px 0 16px;
        color: var(--sl-color-neutral-700);
        font-size: var(--console-text-body);
        overflow-wrap: anywhere;
      }
      .stop-line sl-icon {
        flex-shrink: 0;
        margin-top: 3px;
      }
      /* A parked run is waiting on a person, not broken: amber, and it says
         who and until when rather than spinning. */
      .waiting-line {
        display: flex;
        align-items: flex-start;
        gap: 8px;
        margin: -4px 0 16px;
        padding: 10px 12px;
        border-radius: var(--sl-border-radius-medium);
        background: var(--sl-color-warning-50);
        border: 1px solid var(--sl-color-warning-200);
        color: var(--sl-color-warning-800);
        font-size: var(--console-text-body);
      }
      .waiting-line sl-icon {
        flex-shrink: 0;
        margin-top: 3px;
      }
      .waiting-text {
        display: flex;
        flex-direction: column;
        gap: 4px;
      }
      .waiting-question {
        color: var(--sl-color-neutral-700);
        overflow-wrap: anywhere;
      }
      .failure-link {
        border: 0;
        padding: 0;
        background: none;
        font: inherit;
        cursor: pointer;
        overflow-wrap: anywhere;
      }
      .execution-tabs {
        margin-bottom: 16px;
      }
      .execution-tabs::part(base) {
        --indicator-color: var(--sl-color-primary-600);
      }
      .panel-empty {
        padding: 32px 0;
        color: var(--console-meta-color);
        font-size: var(--console-text-body);
      }
      .panel-loading {
        display: flex;
        align-items: center;
        gap: 8px;
        padding: 16px 0;
        color: var(--console-meta-color);
        font-size: var(--console-text-body);
      }
      .timeline-truncated {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 12px;
        color: var(--console-meta-color);
        font-size: var(--console-text-body);
      }
      .timeline-panel {
        position: relative;
      }
      .timeline-toolbar {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 12px;
        padding-bottom: 8px;
      }
      .timeline-count {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        font-variant-numeric: tabular-nums;
      }
      /* While the run is live the stream owns a viewport-sized region and
         scrolls inside itself, so the newest item stays where the eye is.
         A finished run is a document: it scrolls with the page, up to two
         viewports (#1692). A heavier run (80+ entries) scrolls inside that
         region, so the page stays within three screens. */
      /* Reserve the first activity rows while the two reads settle. */
      work-case .timeline-stream:not(.is-live) {
        min-height: 7rem;
      }
      .timeline-stream:not(.is-live) {
        max-height: calc(200dvh - 400px);
        overflow-y: auto;
      }
      .timeline-stream.is-live {
        height: calc(100dvh - 340px);
        min-height: 320px;
        overflow-y: auto;
        padding-right: 4px;
      }
      .timeline-row {
        display: grid;
        grid-template-columns: max-content minmax(0, 1fr);
        gap: 12px;
        /* #1692: rows are dense so a long run stays within three screens. */
        padding: 4px 0;
        border-bottom: 1px solid var(--console-hairline);
      }
      .trail-link {
        display: flex;
        align-items: baseline;
        flex-wrap: wrap;
        gap: 4px 12px;
        overflow-wrap: anywhere;
      }
      .trail-link a,
      .trail-receipt summary {
        color: var(--sl-color-primary-600);
        font-weight: 600;
        cursor: pointer;
      }
      .trail-link,
      .timeline-trail,
      .trail-notice {
        font-size: var(--console-text-body);
        line-height: 1.5;
        overflow-wrap: anywhere;
      }
      .timeline-trail {
        padding-block: 8px;
      }
      .trail-receipt summary {
        width: fit-content;
      }
      .trail-notice {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      @media (max-width: 520px) {
        .trail-link {
          flex-direction: column;
          align-items: stretch;
          gap: 2px;
        }
        .timeline-row.timeline-trail {
          grid-template-columns: minmax(0, 1fr);
          gap: 2px;
        }
      }
      .timeline-row:last-child {
        border-bottom: none;
      }
      .timeline-time {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        font-variant-numeric: tabular-nums;
        white-space: nowrap;
      }
      .timeline-body {
        min-width: 0;
      }
      .timeline-title {
        color: var(--sl-color-neutral-900);
        font-size: var(--console-text-body);
        font-weight: 600;
      }
      .timeline-status .timeline-meta {
        unicode-bidi: isolate;
      }
      .timeline-meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        overflow-wrap: anywhere;
      }
      .timeline-detail {
        margin: 6px 0;
      }
      .timeline-summary {
        display: flex;
        align-items: center;
        gap: 10px;
        flex-wrap: wrap;
      }
      .timeline-details::part(base) {
        border: none;
        background: transparent;
      }
      .timeline-details::part(header) {
        padding: 0;
      }
      .timeline-details::part(content) {
        padding: 8px 0 0;
        border: none;
      }
      .log-group-toggle {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        border: none;
        background: none;
        padding: 0;
        color: var(--console-meta-color);
        font-family: inherit;
        font-size: var(--console-text-meta);
        cursor: pointer;
      }
      .log-group-toggle:hover {
        color: var(--sl-color-neutral-900);
      }
      .log-group-lines {
        margin-top: 8px;
        padding: 8px 12px;
        border-radius: var(--sl-border-radius-medium);
        background: var(--sl-color-neutral-100);
        font-family: var(--sl-font-mono);
        font-size: 12px;
        max-height: 320px;
        overflow: auto;
      }
      .jump-latest {
        position: sticky;
        bottom: 12px;
        display: block;
        width: fit-content;
        margin: -12px auto 0;
        /* It floats over the lines, so they must not show through it. */
        --console-button-face: var(--sl-panel-background-color);
        --console-button-face-hover: var(--sl-color-neutral-100);
      }
      .output-panel,
      .input-panel {
        display: flex;
        flex-direction: column;
        gap: 24px;
      }
      .precheck-panel {
        margin: var(--sl-spacing-medium) 0;
      }
      .precheck-panel-lead {
        margin: 0 0 var(--sl-spacing-x-small);
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .section-title {
        display: flex;
        align-items: center;
        gap: 8px;
        margin: 0 0 8px;
        font-size: var(--console-text-body);
        font-weight: 600;
        color: var(--sl-color-neutral-900);
      }
      .error-block,
      .prompt-block,
      .output-summary {
        margin: 0;
        padding: 12px;
        border-radius: var(--sl-border-radius-medium);
        background: var(--sl-color-neutral-100);
        font-family: var(--sl-font-mono);
        font-size: 12px;
        line-height: 1.5;
        white-space: pre-wrap;
        word-break: break-word;
        max-height: 420px;
        overflow: auto;
      }
      .error-block {
        color: var(--sl-color-danger-700);
      }
      .termination-reason {
        margin: 0;
        font-family: var(--sl-font-mono);
        font-size: 12px;
        color: var(--sl-color-danger-700);
      }
      .logs-panel {
        display: flex;
        flex-direction: column;
        gap: 12px;
      }
      .logs-toolbar {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 12px;
        flex-wrap: wrap;
      }
      .logs-toolbar-meta {
        display: flex;
        align-items: center;
        gap: 12px;
      }
      .log-search {
        max-width: 320px;
        flex: 1;
      }
      .load-previous {
        text-align: center;
        padding: 6px 0 10px;
      }
      .transcript-panel {
        min-height: 240px;
      }
      .transcript-page-note {
        padding: 6px 0 10px;
        color: var(--console-meta-color);
        font-size: var(--console-text-body);
      }
      .log-container {
        background-color: #1e1e1e;
        color: #d4d4d4;
        border: 1px solid var(--sl-color-neutral-300);
        border-radius: 4px;
        padding: 16px;
        height: 500px;
        overflow-y: auto;
        font-family: 'Monaco', 'Menlo', 'Ubuntu Mono', 'Consolas', monospace;
        font-size: 13px;
        line-height: 1.5;
      }
      .log-container::-webkit-scrollbar {
        width: 8px;
      }
      .log-container::-webkit-scrollbar-track {
        background: #2d2d2d;
      }
      .log-container::-webkit-scrollbar-thumb {
        background: #555;
        border-radius: 4px;
      }
      .log-container::-webkit-scrollbar-thumb:hover {
        background: #666;
      }
      .log-entry {
        display: flex;
        margin-bottom: 4px;
        line-height: 1.5;
      }
      .log-timestamp {
        color: #858585;
        margin-right: 12px;
        user-select: none;
        -webkit-user-select: none;
        -moz-user-select: none;
        min-width: 90px;
        flex-shrink: 0;
      }
      .log-type {
        color: #4ec9b0;
        font-weight: 600;
        margin-right: 8px;
      }
      .log-type-error {
        color: #f48771;
      }
      .log-type-success {
        color: #b5cea8;
      }
      .log-type-warning {
        color: #dcdcaa;
      }
      .log-stderr {
        color: #f48771;
      }
      .log-metadata {
        background-color: #2d2d30;
        border-left: 3px solid #4ec9b0;
        padding-left: 8px;
      }
      .log-content {
        white-space: pre-wrap;
        word-wrap: break-word;
        flex: 1;
        overflow-wrap: break-word;
      }
      .empty-logs {
        display: flex;
        flex-direction: column;
        align-items: center;
        justify-content: center;
        height: 100%;
        color: #858585;
        gap: 12px;
      }
      /* Log lines folded into the timeline read on the page surface, not in
         the terminal box the Logs tab uses. */
      .log-group-lines .log-entry {
        color: var(--sl-color-neutral-800);
      }
      .log-group-lines .log-timestamp {
        color: var(--console-meta-color);
      }
      /* The two navigations are buttons on a desktop and menu items on a
         phone, where the header only has room for the primary action. */
      @media (max-width: 700px) {
        .summary-strip {
          gap: 8px 20px;
        }
        .timeline-row {
          grid-template-columns: max-content minmax(0, 1fr);
          gap: 8px;
        }
        .timeline-stream.is-live {
          height: calc(100dvh - 420px);
        }
      }
    `,
  ];

  @property()
  executionId?: string;

  @state()
  private execution: FlowExecution | null = null;

  @state()
  private flow: Flow | null = null;

  /** New console only: the run case read (lineage, cost, receipts, record). */
  @state() private runCase: RunCase | null = null;
  @state() private runCaseError = false;
  @state() private repairOpen = false;
  private trackerReturn = '';
  @state() private runCaseLoading = false;
  private runCaseKey = '';
  private runCaseAbort?: AbortController;
  @state() private pullCost?: PullDetail | 'loading' | 'error';
  private canSeeProjects = false;
  private async loadPull(id: string, signal: AbortSignal) {
    if (!this.showCost || !this.canSeeProjects) return;
    this.pullCost = 'loading';
    try {
      const row = await readPull(new URLSearchParams({ run: id }), signal);
      if (
        !signal.aborted &&
        this.executionId === id &&
        this.showCost &&
        this.canSeeProjects
      )
        this.pullCost = row;
    } catch (e) {
      if (!signal.aborted && this.executionId === id)
        this.pullCost =
          e instanceof SpendReadError && [403, 404].includes(e.status)
            ? undefined
            : 'error';
    }
  }
  private pullLines() {
    if (!this.canSeeProjects || !this.pullCost) return nothing;
    if (this.pullCost === 'loading')
      // Most runs have no pull request, so a line that may not stay is not
      // announced: it would push the timeline down and back up.
      return nothing;
    if (this.pullCost === 'error')
      return html`<div>
        Could not load the pull request’s cost.
        <button @click=${() => this.loadRunCase(true)}>Retry</button>
      </div>`;
    return caseLines(this.pullCost);
  }

  @state()
  private logs: FlowExecutionUpdate[] = [];

  @state()
  private hasMoreLogs = false;

  @state()
  private logsSkip = 0;

  @state()
  private isFetchingMoreLogs = false;

  @state()
  private gatewayEvents: FlowGatewayEvent[] = [];

  @state()
  private gatewayEventsSource: 'container' | 'database' | null = null;

  @state()
  private gatewayEventsError: string | null = null;

  @state()
  private isLoadingGatewayEvents = false;

  /**
   * The events on the page are the newest calls of a run that made more.
   * Their sum is then a floor, not the run's usage.
   */
  @state()
  private gatewayEventsTruncated = false;

  /** The last read asked for the short first page, so more can be fetched. */
  private gatewayEventsBounded = false;

  /**
   * The transcript's own pages of model calls, newest first as read. Kept
   * apart from `gatewayEvents`: those are metadata for the timeline and the
   * strip, these carry the conversation and are read a page at a time.
   */
  @state()
  private transcriptEvents: FlowGatewayEvent[] = [];

  /** Full content of the shortened events the reader opened. */
  private readonly eventDetails = new EventDetails(this, (eventId) =>
    this.readTranscriptEvent(eventId)
  );

  @state()
  private transcriptLoading = false;

  @state()
  private transcriptLoadingMore = false;

  @state()
  private transcriptError: string | null = null;

  /** Model calls the run made, from the first page's pagination. */
  @state()
  private transcriptTotal: number | null = null;

  /** Cursor for the next older page; null once the first call is read. */
  @state()
  private transcriptNextCursor: string | null = null;

  /** The first transcript page was read (or attempted) for this execution. */
  private transcriptRequested = false;

  /**
   * A newest page has landed, so `transcriptNextCursor` belongs to the older
   * pages and a later newest-page refresh must not move it.
   */
  private transcriptPageLoaded = false;

  /** The failed read was an older page, so Retry replays that one. */
  private transcriptFailedOlder = false;

  /**
   * Keys of the calls read through pages, contiguous from the newest page
   * down to `transcriptNextCursor`. Live calls are not in it: one can land
   * after a gap the pages have not covered yet.
   */
  private transcriptPagedKeys = new Set<string>();

  /**
   * The first page of logs is in flight. The page itself is already painted
   * from the detail row; only the logs panel and the timeline wait.
   */
  @state()
  private isLoadingLogs = false;

  @state()
  private toolCalls = 0;

  @state()
  private liveToolActivityEvents: FlowExecutionUpdate[] = [];

  @state()
  private budgetUsed = 0;

  @state()
  private totalTokens = 0;

  /**
   * The in/out/cache split behind `totalTokens`, or null when the run has no
   * attributable gateway usage. Null is "not measured", never "zero".
   */
  @state()
  private tokenUsage: GatewayTokenUsage | null = null;

  @state()
  private hasPricing = false;

  // Metrics can report incomplete coverage even on older, unmarked detail.
  @state() private metricsPartial = false;

  // A stored zero alone can be a placeholder from an older runner.
  @state() private measuredZeroTokens?: number;

  private get measuredZero(): boolean {
    return (
      this.budgetUsed === 0 &&
      !this.execution?.cost_is_partial &&
      !this.metricsPartial &&
      this.measuredZeroTokens === this.totalTokens
    );
  }

  @state()
  private loadingError: string | null = null;

  @state()
  private isLoading = false;

  @state()
  private isRetrying = false;

  @state()
  private recovery:
    'idle' | 'confirming' | 'sending' | 'waiting' | 'checking' | 'unverified' =
    'idle';
  private review?: ReviewAttempt;
  private renewedRun?: { id: string; flowId: string; sent: boolean };
  private recoveryAllowed = () => false;

  private dismissReview(): void {
    const review = this.review;
    this.review = undefined;
    this.recovery = 'idle';
    review?.controller.abort();
  }

  protected willUpdate(): void {
    if (this.review && !this.review.current()) this.dismissReview();
  }

  /**
   * Clock used to render the elapsed time of a still-running execution.
   * Advanced once a second by `durationTickIntervalId` so the Timing card
   * counts up without waiting for a log message or a page reload.
   */
  @state()
  private durationNow: Date = new Date();

  /** Which tab is showing; seeded from `?tab=` or the remembered choice. */
  @state()
  private activeTab: ExecutionTab = 'timeline';

  /** How many of the newest timeline rows are drawn. */
  @state()
  private timelineRowsShown = TIMELINE_ROWS_SHOWN;

  /** Anchor an earlier window while reading evidence, even as live rows arrive. */
  @state() private timelineEndKey?: string;

  /** Hook sessions and seat usage of a Copilot or Cursor host run. */
  @state()
  private hostSessions: HostExecSessionsResponse | null = null;

  /** Same receipt the Records card reads, so the Report tab cannot disagree. */
  @state()
  private evidenceStatus: EvidenceStatus | null = null;

  /** Keeps the timeline at its newest entry while the run is live. */
  private readonly timelineFollow = new FollowLatest(this, {
    container: () =>
      this.renderRoot?.querySelector<HTMLElement>('.timeline-stream'),
    // An older page of the timeline ends before the newest entry.
    canResume: () => !this.timelineEndKey,
    newest: () => this.getTimelineRows().slice(-1)[0]?.key,
  });

  /** The same for the log tab, whose box holds a window of the lines. */
  private readonly logFollow = new FollowLatest(this, {
    container: () =>
      this.renderRoot?.querySelector<HTMLElement>('.log-container'),
    // The box holds the newest lines there were when following was paused.
    canResume: () =>
      this.logWindowStart + this.LOG_WINDOW_SIZE + this.newLogLines() >=
      this.getFilteredLogs().length,
    onPause: () => {
      this.logWindowStart = Math.max(
        0,
        this.getFilteredLogs().length - this.LOG_WINDOW_SIZE
      );
    },
    newest: () => {
      const [last] = this.getFilteredLogs().slice(-1);
      return last && executionLogIdentity(last);
    },
  });

  @state()
  private logSearchQuery = '';

  @state()
  private expandedLogGroups: Set<string> = new Set();
  private expandedGatewayEvents = new Set<string>();
  private expandedToolEntries = new Set<string>();

  private durationTickIntervalId?: number;
  private executionGeneration = 0;
  private metadataRevision = 0;
  private observedAgentStart?: string;
  private metadataRefreshTimer?: number;
  private metadataRefreshRunning = false;
  private metadataRefreshPending = false;
  private realtimeSequence = new ExecutionSequence();
  private activitySequences = new Set<number>();
  private realtimeRecovery?: Promise<void>;
  private realtimeRecoveryTimer?: number;
  private realtimeRecoveryPending = false;
  private nextRealtimeRecoveryAt = 0;

  private scheduleRealtimeRecovery() {
    if (!this.isConnected) return;
    if (this.realtimeRecovery) {
      this.realtimeRecoveryPending = true;
      return;
    }
    if (this.realtimeRecoveryTimer !== undefined) return;
    this.realtimeRecoveryTimer = window.setTimeout(
      () => {
        this.realtimeRecoveryTimer = undefined;
        const generation = this.executionGeneration;
        this.realtimeRecoveryPending = false;
        this.nextRealtimeRecoveryAt = Date.now() + 2000;
        this.realtimeRecovery = this.recoverRealtime().finally(() => {
          if (generation !== this.executionGeneration) return;
          this.realtimeRecovery = undefined;
          if (this.realtimeRecoveryPending) this.scheduleRealtimeRecovery();
        });
      },
      Math.max(100, this.nextRealtimeRecoveryAt - Date.now())
    );
  }

  private async recoverRealtime() {
    const executionId = this.executionId;
    const generation = this.executionGeneration;
    const usage = this.usageRevision;
    if (!executionId) return;
    const signal = this.detailRead?.signal;
    const current = () =>
      !signal?.aborted &&
      this.isConnected &&
      this.executionId === executionId &&
      this.executionGeneration === generation;
    const [snapshot, persisted, gateway] = await Promise.allSettled([
      getFlowExecutionLifecycle(executionId, this.detailRead?.signal),
      getFlowExecutionLogs(executionId, {
        signal: this.detailRead?.signal,
        tail: INITIAL_LOGS_TAIL,
        excludeModelCalls: true,
      }),
      getFlowExecutionGatewayEvents(
        executionId,
        INITIAL_GATEWAY_EVENTS_TAIL,
        true,
        true,
        { signal: this.detailRead?.signal }
      ),
    ]);
    if (!current()) return;
    if (
      [snapshot, persisted, gateway].some(
        (read) => read.status === 'rejected' && this.readRefused(read.reason)
      )
    )
      return;
    if (snapshot.status === 'fulfilled')
      this.applyLifecycleSnapshot(snapshot.value);
    this.scheduleMetadataRefresh();
    if (gateway.status === 'fulfilled' && Array.isArray(gateway.value?.logs)) {
      for (const event of gateway.value.logs)
        this.appendGatewayEvent(this.projectEvent(event, usage));
    }
    // Calls made during the gap reach the transcript through its own page:
    // the metadata above carries no conversation.
    if (this.transcriptRequested) void this.loadTranscript();
    if (
      persisted.status === 'fulfilled' &&
      Array.isArray(persisted.value?.logs)
    ) {
      // Persistence is best effort. Merge retained records without discarding
      // live lines that arrived while the recovery request was in flight.
      const key = executionLogIdentity;
      const seen = new Set([...this.logs, ...this.logBuffer].map(key));
      const recovered = this.visibleLogs(persisted.value.logs, usage).filter(
        (log) => {
          const id = key(log);
          if (seen.has(id)) return false;
          seen.add(id);
          return true;
        }
      );
      this.logs = [...recovered, ...this.logs].sort((a, b) =>
        (a.timestamp || '').localeCompare(b.timestamp || '')
      );
      this.hydrateToolActivityLogs();
    }
  }

  private applyLifecycleSnapshot(snapshot: any) {
    if (
      !this.execution ||
      !this.matchesRun(snapshot) ||
      snapshot.execution_id !== this.executionId ||
      !Number.isSafeInteger(snapshot.seq) ||
      (this.realtimeSequence.value !== undefined &&
        snapshot.seq < this.realtimeSequence.value)
    )
      return;
    this.realtimeSequence.value = snapshot.seq;
    this.metadataRevision++;
    const fields = [
      'status',
      'agent_session_reference',
      'start_time',
      'end_time',
      'stop_requested_at',
      'stop_confirmed_at',
    ];
    const values = Object.fromEntries(
      fields
        .filter((field) =>
          Object.prototype.hasOwnProperty.call(snapshot, field)
        )
        .map((field) => [field, snapshot[field]])
    );
    this.execution = { ...this.execution, ...values };
  }

  private invalidateExecutionRequests(): void {
    this.dismissReview();
    this.detailRead?.abort();
    this.isRetrying = false;
    if (
      this.access?.signal.aborted ||
      this.execution?.id !== this.executionId
    ) {
      this.clearTrail();
      this.runCaseAbort?.abort();
      this.runCase = null;
      this.runCaseKey = '';
      this.runCaseLoading = false;
      this.runCaseError = false;
      this.repairOpen = false;
      this.trackerReturn = '';
      this.evidenceStatus = null;
      this.liveToolActivityEvents = [];
      this.execution = null;
      this.flow = null;
      this.logs = [];
      this.gatewayEvents = [];
      this.eventDetails.clear();
      this.transcriptEvents = [];
      this.hostSessions = null;

      this.tokenUsage = null;
      this.totalTokens = this.budgetUsed = this.toolCalls = 0;
      this.metricsPartial = this.hasPricing = false;
      this.measuredZeroTokens = undefined;
      this.awaitingUsage = false;
    }
    this.expandedLogGroups.clear();
    this.expandedGatewayEvents.clear();
    this.expandedToolEntries.clear();
    this.resetLogStream();
    this.executionGeneration++;
    this.realtimeSequence = new ExecutionSequence();
    this.activitySequences.clear();
    window.clearTimeout(this.realtimeRecoveryTimer);
    this.realtimeRecoveryTimer = undefined;
    this.realtimeRecovery = undefined;
    this.realtimeRecoveryPending = false;
    this.nextRealtimeRecoveryAt = 0;
    this.timelineRowsShown = TIMELINE_ROWS_SHOWN;
    this.timelineEndKey = undefined;
    this.metadataRevision++;
    this.observedAgentStart = undefined;
    window.clearTimeout(this.metadataRefreshTimer);
    this.metadataRefreshTimer = undefined;
    this.metadataRefreshRunning = false;
    this.metadataRefreshPending = false;
  }

  /** Refresh the detail row, never logs, on lifecycle changes.
   * Bursts share one request; changes during a request get one follow-up.
   */
  private scheduleMetadataRefresh() {
    if (!this.isConnected || !this.executionId) return;
    this.metadataRefreshPending = true;
    if (this.metadataRefreshRunning || this.metadataRefreshTimer !== undefined)
      return;
    this.metadataRefreshTimer = window.setTimeout(() => {
      this.metadataRefreshTimer = undefined;
      void this.refreshExecutionMetadata();
    }, 100);
  }

  private async refreshExecutionMetadata() {
    const executionId = this.executionId;
    const generation = this.executionGeneration;
    const usage = this.usageRevision;
    const revision = this.metadataRevision;
    const signal = this.detailRead?.signal;
    if (
      !executionId ||
      !this.isConnected ||
      signal?.aborted ||
      this.access?.signal.aborted
    )
      return;
    this.metadataRefreshRunning = true;
    this.metadataRefreshPending = false;
    try {
      const execution = await getFlowExecution(executionId, signal);
      if (
        signal?.aborted ||
        usage !== this.usageRevision ||
        !this.isConnected ||
        this.executionId !== executionId ||
        this.executionGeneration !== generation ||
        execution.id?.toLowerCase() !== executionId.toLowerCase() ||
        execution.flow_id !== this.execution?.flow_id
      )
        return;
      if (
        this.metadataRevision !== revision ||
        (!this.isExecutionRunning() && RUNNING_STATUSES.has(execution.status))
      ) {
        if (execution.cost_withheld && this.execution) this.withholdUsage();
        return;
      }
      const needsMetrics =
        this.awaitingUsage ||
        (execution.estimated_cost === 0 &&
          !sameUsage(this.execution, execution));
      this.acceptDetail(execution);
      this.hydrateMetricsFromExecution();
      if (needsMetrics && this.showCost && signal)
        void this.loadMetricsForExecution(
          executionId,
          () => !signal.aborted && generation === this.executionGeneration,
          signal
        );
      this.hydrateToolActivityLogs();
      void this.loadEvidenceStatus(executionId);
    } catch (error) {
      if (
        signal?.aborted ||
        usage !== this.usageRevision ||
        !this.isConnected ||
        this.executionId !== executionId ||
        this.executionGeneration !== generation
      )
        return;
      if (error instanceof ApiError && [401, 403, 404].includes(error.status)) {
        this.withdrawAccess();
        return;
      }
      // Preserve live event details if the authoritative read fails.
      console.error('Failed to refresh execution metadata:', error);
    } finally {
      if (
        this.executionGeneration === generation &&
        this.usageRevision === usage
      ) {
        this.metadataRefreshRunning = false;
        if (this.metadataRefreshPending) this.scheduleMetadataRefresh();
      }
    }
  }

  private wsConnected = false;
  private unsubscribe?: () => void;
  /** The connection-state listener, kept so it can be dropped on disconnect. */
  private unsubscribeState?: () => void;
  // Buffered log rendering - prevents scroll issues when many lines arrive at once
  private logBuffer: FlowExecutionUpdate[] = [];
  private bufferFlushInterval?: number;
  private readonly BUFFER_FLUSH_INTERVAL_MS = 500;
  // Bound each task, then yield and continue until caught up. The periodic
  // timer batches quiet streams; it is not a fixed lines/second limit.
  private readonly MAX_LINES_PER_FLUSH = 250;
  private bufferDrainTimer?: number;
  private logIdentitySource?: FlowExecutionUpdate[];
  private logIdentities = new Set<string>();
  private readonly LOG_WINDOW_SIZE = 1000;
  @state() private logWindowStart = 0;
  @state() private canViewSessions = false;
  @state() private retryAllowed = () => false;
  /** Whether the viewer may edit flows, which "Publish again" requires. */
  @state() private canEditFlows = false;
  @state() private canEditTrackers = false;
  @state() private canEditRules = false;

  @state() private canViewCost = false;
  @state() private canCheckSavedAnswer = false;
  @state() private isPrimaryOwner = false;
  @state() private canViewApprovals = false;
  private accessWithdrawn = false;
  private accessReady?: Promise<void>;
  private scope = currentConsoleSession()?.cache;
  private removeScopeListener?: () => void;

  private access?: AbortController;
  private accessLogin: string | null = null;
  private detailRead?: AbortController;
  private flowRead?: Promise<void>;
  private usageRevision = 0;
  private investigationRevision = 0;
  private awaitingUsage = false;

  /** What the server refused, or hid the price of, is not shown again. */
  private forgetCopies(): void {
    currentConsoleSession()?.cache.expire('run', 'run-logs', 'run-calls');
  }

  private readonly withdrawAccess = (): void => {
    this.forgetCopies();
    this.retire();
  };

  /** Stop everything the page does. Leaving it keeps the copies. */
  private retire(): void {
    this.accessWithdrawn = true;
    this.isPrimaryOwner = false;
    this.accessLogin = null;
    this.access?.abort();
    this.removeScopeListener?.();
    this.removeScopeListener = undefined;
    this.recoveryAllowed = () => false;
    this.invalidateExecutionRequests();
    this.hasPricing = this.canViewCost = this.canViewApprovals = false;
    this.retryAllowed = () => false;
    this.canCheckSavedAnswer = false;
    this.canViewSessions =
      this.canEditFlows =
      this.canEditTrackers =
      this.canEditRules =
        false;
    this.unsubscribe?.();
    this.unsubscribe = undefined;
    this.unsubscribeState?.();
    this.unsubscribeState = undefined;
    this.wsConnected = this.isLoading = false;
    this.loadingError = 'Your access changed.';
    this.requestUpdate();
  }

  /** A rejected execution read retires all copies of that run. */
  private readRefused(error: unknown): boolean {
    if (
      !(error instanceof SectionRefused) &&
      (!(error instanceof ApiError) || ![401, 403].includes(error.status))
    )
      return false;
    this.withdrawAccess();
    return true;
  }

  private resolveAccess(): void {
    this.access?.abort();
    this.access = new AbortController();
    const { signal } = this.access;
    const session = currentConsoleSession();
    const scope = (this.scope = session?.cache);
    const membership = scope?.scope;
    const frame = preparedConsoleFrame();
    const member = currentUserProfile() ?? frame?.profile;
    const login = getConsoleReaderIdentity();
    this.accessLogin = login;
    this.accessWithdrawn = false;
    this.removeScopeListener?.();
    let unbindScope: (() => void) | undefined;
    let stopProfile: (() => void) | undefined;
    // The shell disposes the cache just before publishing its successor.
    // A navigation recheck can take longer. Retain only the run identity
    // and whether to warn about a send, never a result or pending control.
    const replaced = (): void => {
      const retired = this.scope;
      const id = this.executionId;
      if (this.execution && this.execution.id === id) {
        this.renewedRun = {
          id,
          flowId: this.execution.flow_id,
          sent:
            (this.renewedRun?.id === id && this.renewedRun.sent) ||
            (!!this.review && this.recovery !== 'confirming'),
        };
      }
      this.dismissReview();
      // Never let updated() restart the run on a merely available cache.
      this.scope = undefined;
      if (retired?.permissionCheck) {
        this.withdrawAccess();
        const generation = this.executionGeneration;
        void retired.permissionCheck.then((successor) => {
          const next = currentConsoleSession();
          const profile = currentUserProfile();
          if (
            id &&
            this.isConnected &&
            this.access?.signal === signal &&
            this.executionGeneration === generation &&
            this.executionId === id &&
            successor &&
            next?.cache === successor &&
            next.enabled === session?.enabled &&
            next.enabled === isNewConsole() &&
            successor.scope.scope === retired.scope.scope &&
            profile &&
            readable(profile) &&
            next.permissions === profile.permissions
          ) {
            this.resolveAccess();
            this.requestUpdate('executionId', undefined);
          }
        });
        return;
      }
      const profile = currentUserProfile();
      if (!profile?.id || !profile.account_id) {
        this.withdrawAccess();
        return;
      }
      queueMicrotask(() => {
        if (signal.aborted) return;
        const next = currentConsoleSession();
        if (
          !next ||
          !hasConsoleIdentity(profile) ||
          next.enabled !== session?.enabled ||
          next.cache.scope.scope !== membership?.scope ||
          JSON.stringify(next.permissions?.slice().sort()) !==
            JSON.stringify(profile.permissions?.slice().sort())
        ) {
          this.withdrawAccess();
          return;
        }
        this.scope = next.cache;
        reconcile(profile);
        if (!signal.aborted) unbindScope = next.cache.onDispose(replaced);
      });
    };
    let identity:
      Pick<ConsoleScope, 'account' | 'person' | 'effectivePerson'> | undefined =
      membership;
    let rbac = Array.isArray(session?.permissions);
    const readable = (
      user: UserProfile
    ): user is UserProfile & { permissions: string[] | null } =>
      !!identity &&
      hasConsoleIdentity(user) &&
      matchesConsoleReader(user) &&
      login === getConsoleReaderIdentity() &&
      user.id === identity.effectivePerson &&
      user.account_id === identity.account &&
      (user.person_id ?? user.id) === identity.person &&
      (!rbac || user.permissions !== null) &&
      hasPermission(user.permissions, 'view_flows');
    // A profile may narrow access before the shell publishes its next cache.
    this.recoveryAllowed = () => {
      const frame = currentConsoleSession();
      const profile = currentUserProfile();
      return (
        !signal.aborted &&
        !!login &&
        login === getConsoleReaderIdentity() &&
        !!identity?.account &&
        !!identity.effectivePerson &&
        frame?.cache === this.scope &&
        frame?.enabled === session?.enabled &&
        (!frame ||
          (hasPermission(frame.permissions, 'view_flows') &&
            hasPermission(frame.permissions, 'edit_flows'))) &&
        (!profile ||
          (readable(profile) &&
            hasPermission(profile.permissions, 'edit_flows')))
      );
    };
    const reconcile = (user: UserProfile): void => {
      if (!readable(user)) {
        this.withdrawAccess();
        return;
      }
      rbac = Array.isArray(user.permissions);
      const allowed = this.canViewCost;
      this.applyPermissions(user.permissions, user.is_account_owner);
      void this.loadTrail(0, true);
      if (allowed !== this.canViewCost) this.renewUsage();
      else if (session?.enabled) this.loadRunCase(true);
    };
    unbindScope = scope?.onDispose(replaced);
    const unbindFrame = subscribeConsolePreferences((change) => {
      if (change === 'reset') this.withdrawAccess();
    });
    const unbindApi = onApiCachesInvalidated((reason) => {
      if (reason !== 'refresh' || login !== getConsoleReaderIdentity())
        this.withdrawAccess();
    });
    this.removeScopeListener = () => {
      unbindScope?.();
      stopProfile?.();
      unbindFrame();
      unbindApi();
    };
    const access = session ?? member;
    if (
      (frame && !access) ||
      member?.enroll_only ||
      (access && !hasPermission(access.permissions, 'view_flows'))
    ) {
      this.withdrawAccess();
      this.loadingError = 'You cannot see runs in this scope.';
      return;
    }
    const profile = access ? Promise.resolve(access) : getUserProfile();
    this.accessReady = profile
      .then((user) => {
        if (
          signal.aborted ||
          !this.isConnected ||
          this.accessWithdrawn ||
          scope?.disposed ||
          this.scope !== scope ||
          !user ||
          (user.permissions !== null && !Array.isArray(user.permissions))
        )
          return;
        if (
          (!access && currentUserProfile() !== user) ||
          ('enroll_only' in user && user.enroll_only) ||
          !hasPermission(user.permissions, 'view_flows') ||
          currentConsoleSession()?.cache !== scope
        ) {
          this.withdrawAccess();
          return;
        }
        // The session has permissions but no role. Only use an owner flag
        // from the same membership. The server verifies the actual role.
        const owner = membership
          ? member?.id === membership.effectivePerson &&
            member.account_id === membership.account &&
            member.is_account_owner
          : 'is_account_owner' in user && user.is_account_owner;
        this.applyPermissions(user.permissions, owner);
        if (scope) {
          // A malformed profile may never cause a cache replacement. Never
          // promote a known allow-list to unrestricted OSS on such a reply.
          stopProfile = onUserProfileRead((next) => {
            if (
              next.permissions === undefined ||
              (next.id && rbac && next.permissions === null) ||
              !hasPermission(next.permissions, 'view_flows')
            )
              this.withdrawAccess();
            else {
              this.isPrimaryOwner =
                readable(next) && next.is_account_owner === true;
              if (this.review && !this.review.current()) this.dismissReview();
            }
          });
        } else if ('id' in user) {
          identity = {
            effectivePerson: user.id,
            person: user.person_id ?? user.id,
            account: user.account_id,
          };
          rbac = Array.isArray(user.permissions);
          stopProfile = onUserProfileRead(reconcile);
        }
      })
      .catch((error: unknown) => {
        if (signal.aborted) return;
        if (error instanceof ApiError && [401, 403].includes(error.status)) {
          this.withdrawAccess();
          return;
        }
        this.retryAllowed = () => false;
        this.canCheckSavedAnswer = false;
        this.canEditFlows =
          this.canViewCost =
          this.canViewApprovals =
          this.canEditRules =
          this.canEditTrackers =
          this.canViewSessions =
            false;
      });
  }

  private applyPermissions(
    permissions: string[] | null,
    owner?: boolean
  ): void {
    this.canViewSessions = hasPermission(permissions, 'view_runtime_sessions');
    this.retryAllowed = bindRetryAccess(permissions);
    this.canEditFlows = hasPermission(permissions, 'edit_flows');
    if (!this.canEditFlows && this.renewedRun) this.renewedRun.sent = false;
    // A change of owner or edit permission can leave the same run open.
    this.isPrimaryOwner = owner === true;
    if (!this.canEditFlows || (this.review && !this.review.current()))
      this.dismissReview();
    this.canCheckSavedAnswer =
      owner === true || hasPermission(permissions, 'manage_account');
    this.canEditRules = hasPermission(permissions, 'manage_policies');
    this.canEditTrackers = hasPermission(permissions, 'edit_trackers');
    this.canViewCost = hasPermission(permissions, 'view_cost');
    this.canSeeProjects = hasPermission(permissions, 'view_projects');
    if (!this.canViewCost || !this.canSeeProjects) this.pullCost = undefined;
    this.canViewApprovals = hasPermission(permissions, 'view_approvals');
  }

  private get showCost(): boolean {
    return (
      this.canViewCost && !!this.execution && !this.execution.cost_withheld
    );
  }

  private matchesRun(event: {
    execution_id?: string | null;
    flow_id?: string | null;
  }): boolean {
    const run = this.execution;
    return (
      !!run &&
      !!event &&
      !this.accessWithdrawn &&
      run.id.toLowerCase() === this.executionId?.toLowerCase() &&
      (event.execution_id == null || event.execution_id === run.id) &&
      (event.flow_id == null || event.flow_id === run.flow_id)
    );
  }

  private projectEvent<T extends FlowExecutionUpdate | FlowGatewayEvent>(
    event: T,
    usage: number
  ): T {
    return visibleEvent(event, usage === this.usageRevision && this.showCost);
  }

  private visibleLogs(
    logs: FlowExecutionUpdate[],
    usage = this.usageRevision
  ): FlowExecutionUpdate[] {
    return logs
      .filter((log) => this.matchesRun(log))
      .map((log) => this.projectEvent(log, usage));
  }

  private withholdUsage(): void {
    this.awaitingUsage = false;
    this.forgetCopies();
    if (this.execution)
      this.setExecution({ ...this.execution, cost_withheld: true });
  }

  private onTreeRestriction(
    event: CustomEvent<{
      executionId: string;
      flowId: string;
      revision: number;
    }>
  ): void {
    const { executionId, flowId, revision } = event.detail;
    if (
      revision === this.usageRevision &&
      this.executionId === executionId &&
      this.execution?.flow_id === flowId
    )
      this.withholdUsage();
  }

  /** Only a fresh detail under the new grant may release the local mask. */
  private acceptDetail(row: FlowExecution): void {
    this.setExecution(row);
    this.loadRunCase();
    if (this.awaitingUsage && this.showCost)
      this.investigationRevision = this.usageRevision;
    this.awaitingUsage = false;
  }

  private setExecution(row: FlowExecution): void {
    if (!sameUsage(this.execution, row)) {
      this.measuredZeroTokens = undefined;
      this.metricsPartial = false;
    }
    this.execution = visibleExecution(
      row,
      this.canViewCost && (this.awaitingUsage || !this.execution?.cost_withheld)
    );
    // A replacement row starts a new set of figures. Keep the existing
    // precedence of current gateway calls for authorized live runs.
    if (this.awaitingUsage || !this.showCost || !this.hasGatewayUsageEvents()) {
      this.tokenUsage = row.token_usage ?? null;
      this.totalTokens = row.total_tokens ?? this.tokenUsage?.total_tokens ?? 0;
      this.budgetUsed = this.execution.estimated_cost ?? 0;
      this.hasPricing =
        this.budgetUsed > 0 || this.measuredZero || this.metricsPartial;
    }
    if (!this.showCost) {
      this.tokenUsage = null;
      this.totalTokens = this.budgetUsed = 0;
      this.metricsPartial = this.hasPricing = false;
      this.measuredZeroTokens = undefined;
      this.logs = this.visibleLogs(this.logs);
      this.logBuffer = this.visibleLogs(this.logBuffer);
      this.gatewayEvents = this.gatewayEvents.map((event) =>
        visibleEvent(event, this.showCost)
      );
      this.transcriptEvents = this.transcriptEvents.map((event) =>
        visibleEvent(event, this.showCost)
      );
    }
  }

  private renewUsage(): void {
    this.usageRevision++;
    // Retire both prices and counts without losing the live run or its tabs.
    this.withholdUsage();
    this.awaitingUsage = this.canViewCost;
    if (isNewConsole() && this.execution) {
      if (this.runCase) {
        this.runCase = {
          ...this.runCase,
          cost: null,
          attempts: this.runCase.attempts.map((attempt) => ({
            ...attempt,
            estimated_cost: null,
          })),
        };
      }
      this.loadRunCase(true);
    }
    if (!this.execution || this.isLoading) {
      // Supersede an initial read without ever painting its response.
      this.detailRead?.abort();
      this.requestUpdate('executionId', undefined);
      return;
    }
    this.metadataRefreshRunning = false;
    this.scheduleMetadataRefresh();
  }

  connectedCallback(): void {
    super.connectedCallback();
    const reconnect = !!this.access;
    if (isNewConsole()) document.title = pageTitle('Run case');
    this.resolveAccess();
    if (reconnect && this.executionId)
      this.requestUpdate('executionId', undefined);
    // A deep link wins over the remembered tab, so a shared "?tab=logs" URL
    // opens on logs for whoever receives it.
    this.activeTab = this.resolveInitialTab();
    this.syncDurationTicker();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    // Live updates moved the run on: the copy from the first read is history.
    const kept = currentConsoleSession()?.cache.peek<FlowExecution>({
      resource: 'run',
      filters: { id: this.executionId ?? '' },
    });
    if (kept && kept.value.status !== this.execution?.status)
      this.forgetCopies();
    this.retire();
    this.renewedRun = undefined;
    this.stopDurationTicker();
  }

  /** Whether the loaded execution has not reached a terminal state yet. */
  private isExecutionRunning(): boolean {
    const status = this.execution?.status;
    return status !== undefined && RUNNING_STATUSES.has(status);
  }

  private startDurationTicker() {
    // Started from updated(); do not touch reactive state here, or every
    // render of a running execution would schedule another one.
    if (this.durationTickIntervalId !== undefined) return;
    this.durationTickIntervalId = window.setInterval(() => {
      this.durationNow = new Date();
    }, 1000);
  }

  private stopDurationTicker() {
    if (this.durationTickIntervalId !== undefined) {
      clearInterval(this.durationTickIntervalId);
      this.durationTickIntervalId = undefined;
    }
  }

  /**
   * Own the ticker only while attached to the loaded live execution. Lit can
   * finish queued updates after removal, or while a new execution is loading.
   */
  private syncDurationTicker() {
    if (
      this.isConnected &&
      (!this.executionId || this.execution?.id === this.executionId) &&
      this.isExecutionRunning()
    ) {
      this.startDurationTicker();
    } else {
      this.stopDurationTicker();
    }
  }

  /**
   * Duration for the summary strip: the final span once the run ended, a
   * live-ticking elapsed value while it runs (measured against
   * `durationNow`, which the ticker refreshes), and a dash when the
   * timestamps cannot produce anything meaningful.
   */
  private renderDurationText(): string {
    const execution = this.execution;
    if (!execution) return '-';

    return executionDurationText(execution, this.durationNow) || '-';
  }

  async updated(changedProperties: Map<string, any>) {
    super.updated(changedProperties);

    if (changedProperties.has('execution')) {
      this.loadRunCase();
      void this.loadTrail();
    }

    // Keep the elapsed-duration ticker aligned with the execution's state:
    // start it once a running execution is loaded, stop it as soon as the
    // status turns terminal.
    this.syncDurationTicker();

    // When executionId property changes, fetch execution data
    const renewed =
      !this.accessWithdrawn &&
      this.scope?.disposed &&
      !!currentConsoleSession();
    if (renewed && this.isConnected) this.resolveAccess();
    if (this.scope?.disposed || this.accessWithdrawn) return;
    if ((renewed || changedProperties.has('executionId')) && this.executionId) {
      this.invalidateExecutionRequests();
      this.unsubscribe?.();
      this.unsubscribe = undefined;
      this.unsubscribeState?.();
      this.unsubscribeState = undefined;
      this.wsConnected = false;
      const generation = this.executionGeneration;
      // First, fetch execution data (which loads persisted logs)
      await this.fetchExecution();
      if (!this.isConnected || generation !== this.executionGeneration) return;

      // Check if execution is still running
      const isRunning =
        this.execution &&
        (this.execution.status === 'RUNNING' ||
          this.execution.status === 'STARTING' ||
          this.execution.status === 'INITIALIZING' ||
          this.execution.status === 'PENDING');

      // If finished, show model_output_summary in logs
      if (!isRunning && this.execution?.model_output_summary) {
        this.logs = [
          ...this.logs,
          {
            execution_id: this.executionId,
            timestamp: this.execution.end_time || new Date().toISOString(),
            type: 'model_output',
            payload: { content: this.execution.model_output_summary },
          },
        ];
      }

      // Only connect to WebSocket if execution is still running
      if (isRunning) {
        this.wsConnected = true;
        this.startBufferFlush(); // Start buffered log rendering

        // Subscribe to flow execution updates for this specific execution
        this.unsubscribe = unifiedWebSocketManager.subscribe(
          'flow_executions',
          (message: any) => {
            if (generation === this.executionGeneration)
              this.handleWebSocketMessage(message);
          },
          // Filter to only receive messages for this execution
          (message: any) => message.execution_id === this.executionId
        );

        this.scheduleRealtimeRecovery();

        // Track connection state. The unsubscribe is kept and dropped in
        // disconnectedCallback: discarding it leaked a listener holding this
        // view for every connect.
        this.unsubscribeState = unifiedWebSocketManager.onStateChange(
          (state) => {
            if (generation !== this.executionGeneration) return;
            const wasConnected = this.wsConnected;
            this.wsConnected = state === 'connected';

            // Add connection log if this is initial connection
            if (
              state === 'connected' &&
              !wasConnected &&
              this.logs.length === 0
            ) {
              this.logs = [
                {
                  execution_id: this.executionId!,
                  timestamp: new Date().toISOString(),
                  type: 'connected',
                  payload: { message: 'Connected to flow execution stream' },
                },
              ];
            }

            if (state === 'connected') {
              if (!wasConnected) this.scheduleRealtimeRecovery();
              // A reconnect has to put back what the drop stopped, or the
              // logs stay frozen for the rest of the session: the socket is
              // delivering lines again but nothing flushes the buffer.
              if (this.isExecutionRunning()) this.startBufferFlush();
            } else {
              this.stopBufferFlush();
            }
          }
        );
      }
    }
  }

  async loadPreviousLogs() {
    if (!this.executionId || !this.hasMoreLogs || this.isFetchingMoreLogs)
      return;

    const executionId = this.executionId;
    const generation = this.executionGeneration;
    const signal = this.detailRead?.signal;
    const usage = this.usageRevision;
    const current = () =>
      !signal?.aborted &&
      this.isConnected &&
      this.executionId === executionId &&
      this.executionGeneration === generation;
    this.isFetchingMoreLogs = true;
    const FETCH_LIMIT = 500;

    try {
      const scrollElement = this.shadowRoot?.querySelector(
        '.log-container'
      ) as HTMLElement | null;

      const logsResult = await getFlowExecutionLogs(executionId, {
        signal: this.detailRead?.signal,
        tail: FETCH_LIMIT,
        skip: this.logsSkip,
        excludeModelCalls: true,
      });

      if (!current()) return;
      if (
        logsResult &&
        Array.isArray(logsResult.logs) &&
        logsResult.logs.length > 0
      ) {
        // Recovery/live appends can shift this offset. Dedupe overlapping
        // pages while still advancing by the number of stored rows read.
        const key = executionLogIdentity;
        const seen = new Set([...this.logs, ...this.logBuffer].map(key));
        const older = this.visibleLogs(logsResult.logs, usage).filter((log) => {
          const id = key(log);
          if (seen.has(id)) return false;
          seen.add(id);
          return true;
        });
        this.logFollow.pause();
        // Measured now, not before the read: lines arrive in between.
        const prevScrollHeight = scrollElement?.scrollHeight ?? 0;
        const prevScrollTop = scrollElement?.scrollTop ?? 0;
        this.logs = [...older, ...this.logs];
        this.logWindowStart += older.length;
        this.hydrateToolActivityLogs();
        // `logsSkip` counts the newest rows already read, so the next page
        // starts where this one ended whatever size the first read was.
        this.logsSkip += logsResult.logs.length;
        this.hasMoreLogs = !!logsResult.has_more;

        // Restore scroll position so content doesn't jump
        if (scrollElement) {
          // Wait for render cycle to complete
          this.updateComplete.then(() => {
            if (!current()) return;
            this.logFollow.move(() => {
              scrollElement.scrollTop =
                prevScrollTop + (scrollElement.scrollHeight - prevScrollHeight);
            });
          });
        }
      } else {
        // No more logs actually returned
        this.hasMoreLogs = false;
      }
    } catch (error) {
      if (current() && !this.readRefused(error))
        console.error('Failed to load previous logs:', error);
    } finally {
      if (current()) {
        this.isFetchingMoreLogs = false;
        this.requestUpdate();
      }
    }
  }

  private handleWebSocketMessage(message: any) {
    if (
      this.access?.signal.aborted ||
      !this.matchesRun(message) ||
      (message.type === 'status_update' && !this.matchesRun(message.payload))
    )
      return;

    // Handle connection confirmation
    if (message.type === 'connected') {
      return; // Already handled in onOpen callback
    }

    if (
      message.execution_id === this.executionId &&
      message.type === 'snapshot'
    ) {
      this.applyLifecycleSnapshot(message);
      return;
    }
    if (message.execution_id === this.executionId) {
      const activity = [
        'agent_log_line',
        'model_gateway_call',
        'tool_call',
        'mcp_call',
        'tool_calls_update',
      ].includes(message.type);
      const sequenced = Number.isSafeInteger(message.seq) && message.seq >= 0;
      if (activity && sequenced) {
        if (this.activitySequences.has(message.seq)) return;
        this.activitySequences.add(message.seq);
        // Bound duplicate tracking independently of the snapshot watermark:
        // lifecycle snapshots do not contain activity payloads.
        if (this.activitySequences.size > 4096)
          this.activitySequences.delete(
            this.activitySequences.values().next().value!
          );
      }
      const order = this.realtimeSequence.accept(message.seq);
      if (order === 'stale' && !activity) return;
      if (order === 'gap' || message.resync_required)
        this.scheduleRealtimeRecovery();
    }

    // Handle NATS forwarded messages
    if (message.execution_id === this.executionId) {
      if (message.type === 'model_gateway_call') {
        this.appendGatewayEvent(message as FlowGatewayEvent);
        this.appendTranscriptEvent(
          visibleEvent(message as FlowGatewayEvent, this.showCost)
        );
        return;
      }

      if (
        message.type === 'status_update' &&
        message.payload?.cost_withheld &&
        this.execution
      )
        this.withholdUsage();
      message = visibleEvent(message, this.showCost);
      if (message.type === 'tool_call' || message.type === 'mcp_call') {
        this.liveToolActivityEvents = [...this.liveToolActivityEvents, message];
        this.toolCalls++;
        return;
      }

      // For agent log lines, add to buffer for controlled rendering
      // For other message types (status updates, etc.), add directly
      if (message.type === 'agent_log_line') {
        this.logBuffer.push(message);
      } else {
        this.logs = [...this.logs, message];
      }

      // Update execution status
      if (message.type === 'status_update' && this.execution) {
        const previousStatus = this.execution.status;

        if (message.payload.status) {
          this.execution = {
            ...this.execution,
            status: message.payload.status,
          };
        }
        // Show terminal details immediately, including when a refetch fails.
        const fields = [
          'error_message',
          'end_time',
          'failure_category',
          'failure_cause',
          'result_schema_validation',
          'agent_session_reference',
          'runner',
          'result',
          'actions_taken_summary',
        ] as const;
        let metadataChanged = false;
        for (const field of fields) {
          if (Object.prototype.hasOwnProperty.call(message.payload, field)) {
            metadataChanged ||=
              this.execution[field] !== message.payload[field];
            this.execution = {
              ...this.execution,
              [field]: message.payload[field],
            };
          }
        }
        if (previousStatus !== this.execution.status || metadataChanged) {
          this.metadataRevision++;
          this.scheduleMetadataRefresh();
        }
        // Update other fields if provided
        if (message.payload.resolved_input_prompt) {
          this.execution.resolved_input_prompt =
            message.payload.resolved_input_prompt;
        }
        if (message.payload.model_output_summary) {
          this.execution.model_output_summary =
            message.payload.model_output_summary;

          // Check if execution just finished and model_output_summary is provided
          const wasRunning =
            previousStatus === 'RUNNING' ||
            previousStatus === 'STARTING' ||
            previousStatus === 'INITIALIZING' ||
            previousStatus === 'PENDING';
          const isNowFinished =
            this.execution.status !== 'RUNNING' &&
            this.execution.status !== 'STARTING' &&
            this.execution.status !== 'INITIALIZING' &&
            this.execution.status !== 'PENDING';

          // If execution just finished, flush remaining buffer and add model output
          if (wasRunning && isNowFinished) {
            // Flush any remaining buffered logs first
            this.stopBufferFlush();

            // Check if we haven't already added it
            const hasModelOutput = [...this.logs, ...this.logBuffer].some(
              (log) => log.type === 'model_output'
            );
            if (!hasModelOutput) {
              const summary: FlowExecutionUpdate = {
                execution_id: this.executionId!,
                timestamp: new Date().toISOString(),
                type: 'model_output',
                payload: { content: this.execution.model_output_summary },
              };
              // The drain yields between batches. Keep the final summary
              // behind any lines still queued when the run finishes.
              if (this.logBuffer.length > 0) this.logBuffer.push(summary);
              else this.logs = [...this.logs, summary];
            }
          }
        }
        this.requestUpdate();
      }
      if (message.type === 'agent_started') {
        const reference =
          message.payload?.agent_session_reference ||
          message.payload?.session_reference ||
          'started';
        if (reference !== this.observedAgentStart) {
          this.observedAgentStart = reference;
          this.metadataRevision++;
          this.scheduleMetadataRefresh();
        }
      }
      // Handle real-time tool calls update
      if (message.type === 'tool_calls_update') {
        this.toolCalls = Math.max(
          this.toolCalls,
          message.payload.tool_calls || 0
        );
      }

      // Handle real-time token usage update
      if (
        this.showCost &&
        message.type === 'token_usage_update' &&
        !this.hasGatewayUsageEvents()
      ) {
        if (Number.isFinite(message.payload.total_tokens))
          this.totalTokens = message.payload.total_tokens;
        if (typeof message.payload.estimated_cost === 'number') {
          this.budgetUsed = message.payload.estimated_cost;
          this.hasPricing = true;
          this.measuredZeroTokens = undefined;
        }
      }

      // Track budget usage
      if (
        this.showCost &&
        message.type === 'budget_update' &&
        !this.hasGatewayUsageEvents()
      ) {
        if (typeof message.payload.budget_used === 'number')
          this.budgetUsed = message.payload.budget_used;
      }
    }
  }

  /**
   * The clipboard write can be refused — no permission, an insecure origin,
   * an unfocused document — so the toast waits for it. Claiming a copy that
   * did not happen sends the operator to paste nothing.
   */
  private async copyAllLogs() {
    const text = this.logs
      .map((l) =>
        typeof l.payload === 'string'
          ? l.payload
          : l.payload?.content ||
            l.payload?.message ||
            l.payload?.line ||
            JSON.stringify(l.payload)
      )
      .join('\n');
    try {
      await navigator.clipboard.writeText(text);
    } catch (error) {
      console.error('Failed to copy logs to clipboard:', error);
      this.dispatchEvent(
        new CustomEvent('show-toast', {
          bubbles: true,
          composed: true,
          detail: {
            message: 'Could not copy the logs to the clipboard.',
            variant: 'danger',
          },
        })
      );
      return;
    }
    this.dispatchEvent(
      new CustomEvent('show-toast', {
        bubbles: true,
        composed: true,
        detail: { message: 'Logs copied to clipboard!' },
      })
    );
  }

  /** A router id change and a detach both end ownership of queued logs. */
  private resetLogStream() {
    if (this.bufferFlushInterval !== undefined)
      clearInterval(this.bufferFlushInterval);
    if (this.bufferDrainTimer !== undefined)
      clearTimeout(this.bufferDrainTimer);
    this.bufferFlushInterval = undefined;
    this.bufferDrainTimer = undefined;
    this.logBuffer = [];
    this.logIdentitySource = undefined;
    this.logIdentities.clear();
    this.logWindowStart = 0;
    this.logFollow.resume();
    this.timelineFollow.resume();
    this.isFetchingMoreLogs = false;
  }

  startBufferFlush() {
    if (this.bufferFlushInterval) clearInterval(this.bufferFlushInterval);

    // Flush buffer periodically
    this.bufferFlushInterval = window.setInterval(() => {
      this.flushLogBuffer();
    }, this.BUFFER_FLUSH_INTERVAL_MS);
  }

  stopBufferFlush() {
    if (this.bufferFlushInterval) {
      clearInterval(this.bufferFlushInterval);
      this.bufferFlushInterval = undefined;
    }
    // Drain through the same recovery-aware deduplication as periodic flushes.
    this.flushLogBuffer();
  }

  flushLogBuffer(limit = this.MAX_LINES_PER_FLUSH) {
    if (this.bufferDrainTimer !== undefined) {
      clearTimeout(this.bufferDrainTimer);
      this.bufferDrainTimer = undefined;
    }
    if (!this.isConnected || this.logBuffer.length === 0) return;

    // A late live event may already be in an initial/recovery persisted page.
    // Deduplicate at flush time because recovery can finish after enqueueing.
    const key = executionLogIdentity;
    if (this.logIdentitySource !== this.logs) {
      this.logIdentities = new Set(this.logs.map(key));
      this.logIdentitySource = this.logs;
    }
    const seen = this.logIdentities;
    const linesToAdd = this.logBuffer.splice(0, limit).filter((log) => {
      if (log.execution_id !== this.executionId) return false;
      const id = key(log);
      if (seen.has(id)) return false;
      seen.add(id);
      return true;
    });
    if (this.logBuffer.length > 0) {
      this.bufferDrainTimer = window.setTimeout(() => this.flushLogBuffer(), 0);
    }
    if (linesToAdd.length === 0) return;
    this.logs = [...this.logs, ...linesToAdd];
    this.logIdentitySource = this.logs;
  }

  gatewayEventsLoaded = false;

  /**
   * Read the execution's gateway events.
   *
   * @param metadataOnly Drop the large payloads. The transcript reads its
   *   own pages (`loadTranscript`), so every caller passes true.
   * @param bounded Ask only for the newest `INITIAL_GATEWAY_EVENTS_TAIL`
   *   model calls. This is the page's first read: without it the endpoint
   *   returns every log row of the run, agent log lines included. Unbounded
   *   is the older read, kept for "load earlier calls".
   */
  async loadGatewayEvents(
    metadataOnly: boolean = false,
    bounded: boolean = false
  ) {
    const executionId = this.executionId;
    const generation = this.executionGeneration;
    const usage = this.usageRevision;
    const signal = this.detailRead?.signal;
    if (!executionId) return;
    const current = () =>
      !signal?.aborted &&
      this.isConnected &&
      this.executionId === executionId &&
      this.executionGeneration === generation;
    this.isLoadingGatewayEvents = true;
    // A retry starts clean, so the banner belongs to this attempt.
    this.gatewayEventsError = null;
    try {
      // Every metadata read feeds only model-call consumers (timeline cards,
      // the strip, the model list, the error line), so it asks for model
      // calls alone.
      const modelCallsOnly = metadataOnly;
      const tail = bounded ? INITIAL_GATEWAY_EVENTS_TAIL : undefined;
      const load = (inner?: AbortSignal) =>
        getFlowExecutionGatewayEvents(
          executionId,
          tail,
          metadataOnly,
          modelCallsOnly,
          { signal: inner }
        );
      const events = (response: FlowGatewayEventsResponse) =>
        (response.logs || [])
          .filter((event) => this.matchesRun(event))
          // Opening a call adds its full text to the row, never to the copy.
          .map((event) => ({ ...this.projectEvent(event, usage) }));
      // Only the page's first, bounded read of metadata is kept.
      const read =
        bounded && metadataOnly
          ? readKept(
              { resource: 'run-calls', filters: { id: executionId } },
              (inner) => this.readFirstCalls(executionId, inner),
              signal
            )
          : { refresh: load(signal) };
      if (read.hit) {
        if (!this.gatewayEvents.length)
          this.gatewayEvents = events(read.hit.value);
        this.isLoadingGatewayEvents = false;
      }
      const response = await read.refresh;
      if (!current()) return;
      this.gatewayEvents = events(response);
      this.gatewayEventsSource = response.source;
      this.gatewayEventsLoaded = true;
      this.gatewayEventsBounded = bounded;
      this.gatewayEventsTruncated = !!response.has_more;
      this.applyGatewayMetricsFromEvents();
    } catch (error) {
      if (!current() || this.readRefused(error)) return;
      console.error('Failed to fetch gateway events:', error);
      this.gatewayEventsError =
        error instanceof Error
          ? error.message
          : 'Failed to load execution gateway events';
    } finally {
      if (current()) this.isLoadingGatewayEvents = false;
    }
  }

  /**
   * Read the newest transcript page, or with `older` the page before the
   * oldest call already shown (#1208). Each page is a bounded delta read:
   * history an older call on the page carried is left out, so a page costs
   * what its calls add, not what they replay.
   */
  async loadTranscript(older: boolean = false) {
    const executionId = this.executionId;
    const generation = this.executionGeneration;
    const usage = this.usageRevision;
    if (!executionId) return;
    if (this.transcriptLoading || this.transcriptLoadingMore) return;
    const before = older ? this.transcriptNextCursor : null;
    if (older && !before) return;
    const signal = this.detailRead?.signal;
    const current = () =>
      !signal?.aborted &&
      this.isConnected &&
      this.executionId === executionId &&
      this.executionGeneration === generation;
    this.transcriptRequested = true;
    if (older) this.transcriptLoadingMore = true;
    else this.transcriptLoading = true;
    this.transcriptError = null;
    try {
      const response = await getFlowExecutionGatewayEvents(
        executionId,
        TRANSCRIPT_PAGE_SIZE,
        false,
        true,
        {
          signal: this.detailRead?.signal,
          history: 'delta',
          historyWindow: TRANSCRIPT_HISTORY_WINDOW,
          before: before ?? undefined,
        }
      );
      if (!current()) return;
      // Keyed like the timeline: a live call has no row id, only its usage
      // id, and the stored row of the same call must replace it, not join it.
      const byKey = new Map<string, FlowGatewayEvent>();
      for (const event of this.transcriptEvents)
        byKey.set(this.getGatewayEventKey(event), event);
      // A refreshed newest page that shares no call with the paged calls
      // is newer than all of them, and calls between may be unread. A live
      // call does not count: the one that revealed a gap is on this page.
      const pageEvents = (response.logs || []).filter((event) =>
        this.matchesRun(event)
      );
      const pageKeys = pageEvents.map((event) =>
        this.getGatewayEventKey(event)
      );
      const overlaps = pageKeys.some((key) =>
        this.transcriptPagedKeys.has(key)
      );
      for (const key of pageKeys) this.transcriptPagedKeys.add(key);
      for (const event of pageEvents)
        byKey.set(
          this.getGatewayEventKey(event),
          this.projectEvent(event, usage)
        );
      this.transcriptEvents = Array.from(byKey.values());
      const pagination = response.pagination;
      this.transcriptTotal =
        typeof pagination?.total === 'number' ? pagination.total : null;
      // A newest-page refresh (realtime recovery) that overlaps the paged
      // calls cannot change what is older than them: keep their cursor.
      // One that does not overlap may have skipped a gap longer than a
      // page, so paging back starts from it and walks through the gap.
      if (older || !this.transcriptPageLoaded || !overlaps) {
        this.transcriptNextCursor =
          (pagination?.has_more ?? response.has_more)
            ? (pagination?.next_cursor ?? null)
            : null;
      }
      if (!older) this.transcriptPageLoaded = true;
    } catch (error) {
      if (!current() || this.readRefused(error)) return;
      console.error('Failed to fetch the transcript:', error);
      // A failed first page is retried by reopening the tab or the retry
      // action; a failed older page keeps its cursor for the button.
      if (!older && !this.transcriptPageLoaded)
        this.transcriptRequested = false;
      this.transcriptFailedOlder = older;
      this.transcriptError =
        error instanceof Error
          ? error.message
          : 'Failed to load the transcript';
    } finally {
      if (current()) {
        this.transcriptLoading = false;
        this.transcriptLoadingMore = false;
      }
    }
  }

  /** A live model call joins the transcript once its first page is read. */
  private appendTranscriptEvent(event: FlowGatewayEvent) {
    if (!this.transcriptRequested) return;
    const key = this.getGatewayEventKey(event);
    if (
      this.transcriptEvents.some(
        (existing) => this.getGatewayEventKey(existing) === key
      )
    )
      return;
    this.transcriptEvents = [event, ...this.transcriptEvents];
    if (this.transcriptTotal !== null) this.transcriptTotal += 1;
  }

  private async readTranscriptEvent(
    eventId: string
  ): Promise<FlowGatewayEvent> {
    const event: FlowGatewayEvent = await getFlowExecutionGatewayEvent(
      this.executionId || '',
      eventId,
      this.detailRead?.signal
    );
    if (!this.matchesRun(event) || event.id !== eventId)
      throw new Error('The event belongs to another run');
    return event;
  }

  async handleGatewayEventExpand(eventId: string) {
    if (!this.executionId || !eventId || this.access?.signal.aborted) return;
    const generation = this.executionGeneration;
    const usage = this.usageRevision;

    const event = this.gatewayEvents.find((ev) => ev.id === eventId);
    if (!event || (event as any).fullPayloadLoaded) return;

    try {
      const fullEvent = await getFlowExecutionGatewayEvent(
        this.executionId,
        eventId,
        this.detailRead?.signal
      );
      if (
        this.executionGeneration !== generation ||
        !this.matchesRun(fullEvent) ||
        !this.gatewayEvents.includes(event) ||
        fullEvent.execution_id !== this.executionId ||
        fullEvent.id !== eventId
      )
        return;
      event.payload = this.projectEvent(fullEvent, usage).payload;
      (event as any).fullPayloadLoaded = true;
      this.requestUpdate();
    } catch (error) {
      if (
        this.executionGeneration !== generation ||
        !this.gatewayEvents.includes(event) ||
        !this.matchesRun(event) ||
        this.readRefused(error)
      )
        return;
      console.error('Failed to load full gateway event payload:', error);
    }
  }

  /**
   * Load the execution page.
   *
   * The detail row alone is enough to paint the header, status, metadata and
   * the strip's figures, so the page renders as soon as it lands. Logs, the
   * flow, the metrics and the gateway events then load side by side; each
   * fills its own section when it arrives and a failure in one leaves the
   * others alone.
   *
   * Resolves once the logs have settled: `updated()` appends the summary line
   * to them and subscribes to the live stream only after that, so a late
   * logs response cannot overwrite either. The flow, metrics and gateway
   * reads keep going in the background.
   */
  async fetchExecution() {
    if (!this.executionId || !this.isConnected || this.access?.signal.aborted)
      return;
    this.detailRead?.abort();
    this.detailRead = new AbortController();
    const revision = this.metadataRevision;
    const previous = this.execution;
    const { signal } = this.detailRead;
    const executionId = this.executionId;
    const generation = this.executionGeneration;
    const current = () => {
      if (
        signal.aborted ||
        !this.isConnected ||
        this.executionId !== executionId ||
        this.executionGeneration !== generation
      )
        return false;
      // Another tab can replace the login before its storage event arrives.
      if (this.accessLogin !== getConsoleReaderIdentity()) {
        this.withdrawAccess();
        return false;
      }
      return true;
    };
    this.isLoading = true;
    await this.accessReady;
    if (!current() || this.accessWithdrawn) return;

    this.isLoadingGatewayEvents = true;
    this.isLoadingLogs = true;
    this.loadingError = null;
    this.gatewayEventsError = null;
    this.gatewayEvents = [];
    this.gatewayEventsSource = null;
    this.gatewayEventsLoaded = false;
    this.gatewayEventsTruncated = false;
    this.gatewayEventsBounded = false;
    this.eventDetails.clear();
    this.transcriptEvents = [];
    this.transcriptLoading = false;
    this.transcriptLoadingMore = false;
    this.transcriptError = null;
    this.transcriptTotal = null;
    this.transcriptNextCursor = null;
    this.transcriptRequested = false;
    this.transcriptPageLoaded = false;
    this.transcriptFailedOlder = false;
    this.transcriptPagedKeys = new Set();
    this.liveToolActivityEvents = [];
    // Sessions belong to one execution; a refresh of the same one keeps
    // them so the panel does not flicker, a new execution starts empty.
    if (this.hostSessions?.execution_id !== executionId) {
      this.hostSessions = null;
    }

    // The case has the run's own address, so it need not wait for the run.
    // Nor need the timeline, which is shown only once the run is read.
    if (isNewConsole() && !this.runCaseKey) {
      beginRunCase(executionId, signal);
      const cache = currentConsoleSession()?.cache;
      const filters = { id: executionId };
      cache?.begin(
        { resource: 'run-logs', filters },
        (inner) => this.readFirstLogs(executionId, inner),
        signal
      );
      cache?.begin(
        { resource: 'run-calls', filters },
        (inner) => this.readFirstCalls(executionId, inner),
        signal
      );
    }

    let execution: FlowExecution;
    try {
      const read = readKept<FlowExecution>(
        { resource: 'run', filters: { id: executionId } },
        (inner) => getFlowExecution(executionId, inner),
        signal
      );
      const kept = read.hit?.value;
      // A return paints the run as last seen, then the live answer replaces it.
      if (
        kept &&
        !this.execution &&
        !this.renewedRun &&
        !this.awaitingUsage &&
        kept.id?.toLowerCase() === executionId.toLowerCase()
      ) {
        this.acceptDetail(kept);
        this.hydrateMetricsFromExecution();
        this.isLoading = false;
        this.paintKeptTimeline(executionId);
      }
      execution = await read.refresh;
      if (
        execution.id?.toLowerCase() !== executionId.toLowerCase() ||
        (previous && previous.flow_id !== execution.flow_id) ||
        (this.renewedRun?.id === executionId &&
          this.renewedRun.flowId !== execution.flow_id)
      )
        throw new Error('Unexpected execution.');
    } catch (error) {
      if (!current()) return;
      if (
        error instanceof SectionRefused ||
        (error instanceof ApiError && [401, 403, 404].includes(error.status))
      ) {
        this.withdrawAccess();
        return;
      }
      console.error('Failed to fetch execution:', error);
      const sent = this.review?.current() && this.recovery !== 'confirming';
      this.loadingError = sent
        ? `The recovery request was sent. Check ${isNewConsole() ? 'Runs' : 'All executions'} for the result.`
        : isNewConsole()
          ? 'Could not load run evidence.'
          : error instanceof Error
            ? error.message
            : 'Failed to load execution details';
      this.dismissReview();
      this.isLoading = false;
      this.isLoadingGatewayEvents = false;
      this.isLoadingLogs = false;
      return;
    }
    if (!current()) return;
    if (this.execution && revision !== this.metadataRevision) {
      // A newer lifecycle update won the race with a manual refresh.
      execution = {
        ...this.execution,
        cost_withheld: this.execution.cost_withheld || execution.cost_withheld,
      };
    }
    this.measuredZeroTokens = undefined;
    this.metricsPartial = false;
    this.acceptDetail(execution);
    this.hydrateMetricsFromExecution();
    // First paint: everything below fills in its own section.
    this.isLoading = false;
    // Superseded reads cannot reach this point or release a held reply.
    if (this.review && this.recovery === 'waiting')
      void this.openReviewResult(this.review);
    void this.loadEvidenceStatus(executionId);

    // The timeline is the default tab and merges model calls, so their first
    // read starts with the page rather than on tab open. The strip and the
    // error line read the same metadata, so a deep link to the transcript
    // asks for it too, and for the transcript's own first page.
    void this.loadGatewayEvents(true, true);
    if (this.activeTab === 'transcript') void this.loadTranscript();
    this.flowRead = this.loadFlowForExecution(execution, current);
    if (this.showCost)
      void this.loadMetricsForExecution(executionId, current, signal);
    await this.loadInitialLogs(executionId, current);
  }

  /** The timeline as last seen, until this visit's reads of it answer. */
  private paintKeptTimeline(id: string): void {
    const cache = currentConsoleSession()?.cache;
    const filters = { id };
    const logs = cache?.peek<Awaited<ReturnType<typeof getFlowExecutionLogs>>>({
      resource: 'run-logs',
      filters,
    });
    const calls = cache?.peek<FlowGatewayEventsResponse>({
      resource: 'run-calls',
      filters,
    });
    if (logs) {
      this.logs = this.visibleLogs(logs.value.logs ?? []);
      this.isLoadingLogs = false;
    }
    if (calls) {
      this.gatewayEvents = (calls.value.logs ?? [])
        .filter((event) => this.matchesRun(event))
        .map((event) => ({ ...this.projectEvent(event, this.usageRevision) }));
      this.isLoadingGatewayEvents = false;
    }
  }

  private readFirstLogs(id: string, signal?: AbortSignal) {
    return getFlowExecutionLogs(id, {
      signal,
      tail: INITIAL_LOGS_TAIL,
      // Model calls come from the gateway-events read as cards; as log
      // rows they were a second, much larger copy of each call.
      excludeModelCalls: true,
    });
  }

  /** The newest model calls without their text, as the timeline opens. */
  private readFirstCalls(id: string, signal?: AbortSignal) {
    return getFlowExecutionGatewayEvents(
      id,
      INITIAL_GATEWAY_EVENTS_TAIL,
      true,
      true,
      { signal }
    );
  }

  private async loadInitialLogs(executionId: string, current: () => boolean) {
    const usage = this.usageRevision;
    this.logsSkip = 0;
    const read = readKept(
      { resource: 'run-logs', filters: { id: executionId } },
      (signal) => this.readFirstLogs(executionId, signal),
      this.detailRead?.signal
    );
    if (read.hit) {
      if (!this.logs.length)
        this.logs = this.visibleLogs(read.hit.value.logs ?? [], usage);
      this.isLoadingLogs = false;
    }
    const logsResult = await read.refresh.catch((error) => {
      if (!current() || this.readRefused(error)) return;
      console.error('Failed to fetch logs:', error);
      if (
        this.execution &&
        this.execution.execution_logs &&
        Array.isArray(this.execution.execution_logs)
      ) {
        return {
          logs: this.execution.execution_logs,
          source: 'fallback',
          has_more: false,
        };
      }
      return { logs: [], source: 'none', has_more: false };
    });

    if (!current()) return;
    if (logsResult && Array.isArray(logsResult.logs)) {
      this.logs = this.visibleLogs(logsResult.logs, usage);
      this.logsSkip = logsResult.logs.length;
      this.hasMoreLogs = !!logsResult.has_more;
    }
    this.hydrateToolActivityLogs();
    this.isLoadingLogs = false;
  }

  private async loadFlowForExecution(
    execution: FlowExecution,
    current: () => boolean
  ) {
    if (!execution.flow_id) return;
    try {
      const flow = await getFlow(execution.flow_id, this.detailRead?.signal);
      if (
        !current() ||
        !this.matchesRun({
          execution_id: execution.id,
          flow_id: execution.flow_id,
        }) ||
        flow.id !== execution.flow_id
      )
        return;
      this.flow = flow;
      if (
        execution.agent_type === 'copilot' ||
        execution.agent_type === 'cursor'
      ) {
        void this.loadHostSessions(execution.id, current);
      }
    } catch (error) {
      // The title falls back to the detail row's flow name.
      console.error('Failed to fetch flow details:', error);
    }
  }

  /** Host sessions for the execution on screen, never a previous one. */

  private currentHostSessions(): HostExecSessionsResponse | null {
    const sessions = this.hostSessions;
    return sessions && sessions.execution_id === this.executionId
      ? sessions
      : null;
  }

  private async loadHostSessions(executionId: string, current: () => boolean) {
    try {
      const sessions = await getFlowExecutionHostSessions(
        executionId,
        this.detailRead?.signal
      );
      if (
        !current() ||
        sessions.execution_id !== executionId ||
        !this.matchesRun(sessions)
      )
        return;
      this.hostSessions = sessions;
    } catch (error) {
      // The strip still reads the premium count from the result.
      console.error('Failed to fetch host execution sessions:', error);
    }
  }

  private async loadMetricsForExecution(
    executionId: string,
    current: () => boolean,
    signal: AbortSignal
  ) {
    const usage = this.usageRevision;
    const detail = this.execution;
    const active = (): boolean => current() && usage === this.usageRevision;
    try {
      const metrics = await getFlowExecutionMetrics(executionId, signal);
      if (!active() || !this.showCost || !this.execution) return;
      if (
        (metrics.execution_id && metrics.execution_id !== this.execution.id) ||
        (metrics.flow_id && metrics.flow_id !== this.execution.flow_id)
      )
        return;
      if (metrics.cost_withheld) {
        this.withholdUsage();
        return;
      }
      if (Number.isFinite(metrics.tool_calls))
        this.toolCalls = Math.max(this.toolCalls, metrics.tool_calls);
      if (!sameUsage(detail, this.execution)) return;
      if (
        typeof metrics.estimated_cost === 'number' &&
        Number.isFinite(metrics.estimated_cost)
      ) {
        this.budgetUsed =
          this.settledServerCost() ??
          Math.max(this.budgetUsed, metrics.estimated_cost);
        this.measuredZeroTokens =
          metrics.estimated_cost === 0 &&
          metrics.has_pricing === true &&
          !this.execution.cost_is_partial &&
          !metrics.cost_is_partial
            ? (metrics.token_usage?.total_tokens ?? this.totalTokens)
            : undefined;
        this.metricsPartial = metrics.cost_is_partial === true;
        this.hasPricing ||= metrics.has_pricing === true;
      }
      if (Number.isFinite(metrics.token_usage?.total_tokens))
        this.totalTokens = Math.max(
          this.totalTokens,
          metrics.token_usage.total_tokens
        );
      this.tokenUsage = this.pickRicherUsage(
        this.tokenUsage,
        metrics.token_usage as GatewayTokenUsage
      );
    } catch (error) {
      if (!active()) return;
      if (
        error instanceof ApiError &&
        [401, 403].includes(error.status) &&
        this.execution
      ) {
        this.withholdUsage();
        return;
      }
      // The strip keeps the figures the detail row hydrated.
      console.error('Failed to fetch execution metrics:', error);
    }
  }

  private appendGatewayEvent(event: FlowGatewayEvent) {
    if (!this.matchesRun(event)) return;
    event = visibleEvent(event, this.showCost);
    const nextEventKey = this.getGatewayEventKey(event);
    const exists = this.gatewayEvents.some(
      (existingEvent) => this.getGatewayEventKey(existingEvent) === nextEventKey
    );
    if (!exists) {
      this.gatewayEvents = [...this.gatewayEvents, event];
      this.gatewayEventsSource = 'container';
      this.applyGatewayMetricsFromEvents();
    }
  }

  /**
   * The first failed model call, excluding request cancellations. A cancelled
   * stream can belong to background work even when the review completed.
   */
  private firstFailedGatewayEvent(): FlowGatewayEvent | null {
    const failed = this.gatewayEvents
      .filter((event) => {
        if (!isModelGatewayCall(event)) return false;
        const status = event.payload.status_code;
        return typeof status === 'number' && status >= 400 && status !== 499;
      })
      .sort(
        (a, b) =>
          timelineTime(a.timestamp || '') - timelineTime(b.timestamp || '')
      );
    return failed[0] || null;
  }

  /** True when a model request got a 4xx response other than cancellation. */
  private hasClientErrorGatewayEvent(): boolean {
    return this.gatewayEvents.some((event) => {
      const status = event.payload.status_code;
      return (
        typeof status === 'number' &&
        status >= 400 &&
        status < 500 &&
        status !== 499
      );
    });
  }

  /**
   * The one line a parked run owes the reader: who it is waiting for, since
   * when, and when the window closes.
   *
   * Not a spinner. Nothing is running: the container was released and the
   * question is with a person, possibly for days.
   */
  /**
   * The note box for a run in flight.
   *
   * Only while the run is live: a note is delivered at the next turn
   * boundary, so a finished run has no next turn and offering the box would
   * be offering a message nobody will read. The composer addresses the
   * execution, and the server resolves that to the session the run is
   * actually talking on.
   */
  private renderOperatorNotes(execution: FlowExecution) {
    const live =
      execution.status === 'RUNNING' ||
      execution.status === 'STARTING' ||
      execution.status === 'INITIALIZING' ||
      execution.status === 'PENDING' ||
      execution.status === 'WAITING_FOR_HUMAN';
    if (!live || !execution.id) return '';
    return html`<operator-note-composer
      data-testid="execution-note-composer"
      execution-id=${execution.id}
      @operator-note-sent=${() => void this.fetchExecution()}
    ></operator-note-composer>`;
  }

  /** Session rows carry prices of their own. Re-read them on a fresh grant. */
  private renderInvestigation(executionId: string) {
    if (!this.canViewSessions) return nothing;
    return keyed(
      this.investigationRevision,
      html`<run-investigation
        .executionId=${executionId}
        .hideCost=${!this.showCost}
      ></run-investigation>`
    );
  }

  private renderWaitingLine(execution: FlowExecution) {
    if (
      execution.status === 'PENDING' &&
      execution.queued_reason === 'account_concurrency_cap'
    ) {
      return html`<div class="waiting-line" data-testid="waiting-line">
        <sl-icon name="hourglass-split"></sl-icon>
        <span
          >Queued because the account has reached its running execution
          limit.</span
        >
      </div>`;
    }
    if (
      execution.routing_reason === 'harness_signed_out' &&
      ['PENDING', 'QUEUED', 'INITIALIZING'].includes(execution.status)
    ) {
      return html`<div class="waiting-line" data-testid="waiting-line">
        <sl-icon name="hourglass-split"></sl-icon>
        <div class="waiting-text">
          <span>Waiting for a sign-in</span>
          <span class="waiting-question"
            >The agent this run needs is signed out on the runner. The run
            starts by itself after the sign-in.
            ${execution.agent_type === 'codex' ? html`<a href="/console/settings/subscriptions">Open subscriptions</a>` : ''}</span
          >
        </div>
      </div>`;
    }
    if (isWaitingForRunnerOwner(execution)) {
      return html`<div class="waiting-line" data-testid="waiting-line">
        <sl-icon name="hourglass-split"></sl-icon>
        <div class="waiting-text">
          <span>Waiting for runner owner</span>
          <span class="waiting-question"
            >The runner's owner asked to approve each flow before it runs on
            their machine. The run starts when they approve, and stops if the
            request times out.</span
          >
        </div>
      </div>`;
    }
    if (execution.status !== 'WAITING_FOR_HUMAN' || !execution.park) return '';
    const summary = parkWaitingSummary(execution.park);
    const question = execution.park.question;
    return html`<div class="waiting-line" data-testid="waiting-line">
      <sl-icon name="hourglass-split"></sl-icon>
      <div class="waiting-text">
        <span>${summary}</span>
        ${
          question
            ? html`<span class="waiting-question">${question}</span>`
            : ''
        }
      </div>
    </div>`;
  }

  /** Where to add the checks a blocked run was missing. */
  private renderCheckSetup(execution: FlowExecution) {
    if (!execution.flow_id || !blockedByMissingProfile(execution))
      return nothing;
    return html`<a
      data-testid="add-checks"
      href=${consoleHref(`/console/flows/${encodeURIComponent(execution.flow_id)}?tab=setup&verification=edit`)}
      >Add the repository’s checks</a
    >`;
  }

  private errorLineText(execution: FlowExecution): string {
    // Individual model requests can fail or be cancelled while the execution
    // continues successfully. Only a terminal execution failure owns this
    // banner; request diagnostics remain in the timeline.
    if (!isExecutionRequestFailureStatus(execution.status)) {
      return '';
    }
    // A run the server stopped because its pull request moved on did not
    // fail; the stop line says why, and the stored error_message is only
    // the orchestrator's generic "stopped by user request" (#1032).
    if (automaticStopReason(execution)) {
      return '';
    }
    const category = execution.failure_category || '';
    const limited = limitCauseLine(execution.stop_limit);
    if (limited) return limited;
    const message = execution.error_message;
    // npm ends with a pointer to a local debug file. Prefer its actual
    // diagnostic from this run's visible logs, never unrelated output.
    if (/npm (?:error|ERR!) A complete log of this run/i.test(message ?? '')) {
      for (let i = this.logs.length - 1; i >= 0; i--) {
        const { payload } = this.logs[i];
        const text =
          typeof payload === 'string'
            ? payload
            : (payload?.message ?? payload?.line ?? payload?.content);
        if (typeof text !== 'string') continue;
        const line = text.match(/^npm (?:error|ERR!) 404 Not Found\b.*/im);
        if (line) return firstErrorLine(line[0]);
      }
    }
    // The controller's timeout diagnosis includes the call and what to change.
    if (
      message &&
      ([
        'verification_failed',
        'verification_blocked',
        'model_config',
        'model_stream_idle',
      ].includes(category) ||
        // The refusal names the limit; an earlier failed call does not.
        execution.stop_limit ||
        // Nor does it explain a killed container.
        execution.failure_cause === 'out_of_memory' ||
        (category === 'model_transient' &&
          message.startsWith('Execution timed out after ')))
    ) {
      return liftLogfmtErrorField(firstErrorLine(message));
    }
    const failed = this.firstFailedGatewayEvent();
    if (failed) {
      const message = providerErrorMessage(
        (failed.payload.error_detail as string | null) ||
          (failed.payload.message as string | null)
      );
      const status = failed.payload.status_code;
      const provider =
        failed.payload.provider_name || failed.payload.gateway_provider || '';
      const parenthetical = [
        typeof status === 'number' ? `HTTP ${status}` : '',
        provider ? `from ${provider}` : '',
      ]
        .filter(Boolean)
        .join(' ');
      if (message) {
        return parenthetical ? `${message} (${parenthetical})` : message;
      }
    }
    return liftLogfmtErrorField(firstErrorLine(message));
  }

  private hasGatewayUsageEvents(): boolean {
    return this.gatewayEvents.some((event) =>
      this.gatewayEventHasUsageMetrics(event)
    );
  }

  private gatewayEventHasUsageMetrics(event: FlowGatewayEvent): boolean {
    return (
      typeof event.payload.total_tokens === 'number' ||
      typeof event.payload.estimated_cost === 'number'
    );
  }

  private applyGatewayMetricsFromEvents() {
    if (!this.showCost) return;
    const summary = this.gatewayEvents.reduce(
      (totals, event) => {
        totals.totalTokens += this.getGatewayMetricNumber(
          event.payload.total_tokens
        );
        totals.estimatedCost += this.getGatewayMetricNumber(
          event.payload.estimated_cost
        );
        // A zero cost on a token-bearing call is an unpriced model, not a
        // free call, so it must not mark the execution as priced.
        if (
          (typeof event.payload.estimated_cost === 'number' &&
            (event.payload.estimated_cost > 0 ||
              !this.getGatewayMetricNumber(event.payload.total_tokens))) ||
          (event.payload.budget as { pricing_available?: unknown } | null)
            ?.pricing_available === true
        ) {
          totals.hasPricing = true;
        }
        return totals;
      },
      { totalTokens: 0, estimatedCost: 0, hasPricing: false }
    );

    if (
      summary.totalTokens > 0 ||
      summary.estimatedCost > 0 ||
      summary.hasPricing
    ) {
      if (this.gatewayEventsTruncated) {
        // The newest calls only: a floor under the run's usage, never its
        // total. The detail row and /metrics count every call.
        this.totalTokens = Math.max(this.totalTokens, summary.totalTokens);
        this.budgetUsed = Math.max(this.budgetUsed, summary.estimatedCost);
        this.hasPricing = this.hasPricing || summary.hasPricing;
        this.applySettledServerCost();
        return;
      }
      this.totalTokens = summary.totalTokens;
      this.budgetUsed = summary.estimatedCost;
      this.hasPricing = summary.hasPricing || this.measuredZero;
    }
    this.applySettledServerCost();
  }

  private applySettledServerCost() {
    const settled = this.settledServerCost();
    if (settled === null) return;
    this.budgetUsed = settled;
    if (settled > 0 || this.measuredZero || this.execution?.cost_priced_at)
      this.hasPricing = true;
  }

  /**
   * The server's cost for a finished run: the same figure the executions
   * list and the chain total read. Summing the per-call event snapshots gave
   * a different number (issue #1275), so once the run is over the header
   * shows this one. Null while the run is live or the server has no figure.
   */
  private settledServerCost(): number | null {
    const execution = this.execution;
    if (!execution || RUNNING_STATUSES.has(execution.status)) return null;
    return typeof execution.estimated_cost === 'number'
      ? execution.estimated_cost
      : null;
  }

  private getGatewayMetricNumber(value: number | null | undefined): number {
    return typeof value === 'number' && !Number.isNaN(value) ? value : 0;
  }

  private hydrateMetricsFromExecution() {
    if (!this.execution) {
      return;
    }

    const executionToolCalls =
      typeof this.execution.tool_calls_count === 'number'
        ? this.execution.tool_calls_count
        : Array.isArray(this.execution.mcp_usage_logs)
          ? this.execution.mcp_usage_logs.length
          : 0;
    this.toolCalls = executionToolCalls;
    if (!this.showCost) return;

    // Only a complete set of events outranks the row. A truncated set is the
    // newest calls, so the row's totals, which count every call, still apply
    // and may only raise what the events already show.
    const truncated = this.gatewayEventsTruncated;
    if (truncated || !this.hasGatewayUsageEvents()) {
      if (typeof this.execution.total_tokens === 'number') {
        this.totalTokens = truncated
          ? Math.max(this.totalTokens, this.execution.total_tokens)
          : this.execution.total_tokens;
      }
      this.tokenUsage = this.pickRicherUsage(
        this.tokenUsage,
        this.execution.token_usage ?? null
      );
      if (typeof this.execution.estimated_cost === 'number') {
        this.budgetUsed = truncated
          ? Math.max(this.budgetUsed, this.execution.estimated_cost)
          : this.execution.estimated_cost;
        // Historical rows can have placeholder zeros. A priced gateway
        // record or explicit metrics coverage establishes a measured zero.
        if (
          this.execution.estimated_cost > 0 ||
          this.execution.cost_priced_at
        ) {
          this.hasPricing = true;
        }
      }
    }
    this.applySettledServerCost();
  }

  /**
   * Usage priced after the run ended moves the figure, so say when it was
   * last priced instead of letting it change silently (issue #1275).
   */
  private renderRepricedNote(execution: FlowExecution) {
    const pricedAt = execution.cost_priced_at;
    const endedAt = execution.end_time;
    if (!pricedAt || !endedAt) return nothing;
    const priced = parseUTCDate(pricedAt);
    if (Number.isNaN(priced.getTime())) return nothing;
    if (priced.getTime() <= parseUTCDate(endedAt).getTime()) return nothing;
    return html`<span class="strip-note" data-testid="strip-cost-priced-at"
      >priced ${priced.toLocaleString()}</span
    >`;
  }

  /** True when the run has a direction split worth showing in the strip. */
  private hasTokenSplit(): boolean {
    return (
      !!this.tokenUsage &&
      (inputTokensOf(this.tokenUsage) > 0 ||
        outputTokensOf(this.tokenUsage) > 0)
    );
  }

  /**
   * The per-execution ceilings the run is measured against, when the flow
   * configured any. Read straight off the flow's `agent_config.limits`, so the
   * strip can show "used / allowed" while the run is still going, not only
   * once the metrics endpoint has a final number.
   */
  private get executionLimits(): FlowExecutionLimits | null {
    const limits = this.flow?.agent_config?.limits;
    if (!limits) return null;
    if (
      limits.max_total_tokens === undefined &&
      limits.max_usd === undefined &&
      limits.max_turns === undefined
    ) {
      return null;
    }
    return limits;
  }

  /**
   * Keep whichever split actually states a direction.
   *
   * The metrics endpoint and the execution row can both carry a token usage
   * object, and either can be a bare total with no in/out breakdown. Prefer
   * the one that says something rather than the one that arrived last.
   */
  private pickRicherUsage(
    current: GatewayTokenUsage | null,
    candidate: GatewayTokenUsage | null | undefined
  ): GatewayTokenUsage | null {
    if (!candidate) return current;
    const informative = (usage: GatewayTokenUsage | null) =>
      !!usage && (inputTokensOf(usage) > 0 || outputTokensOf(usage) > 0);
    if (informative(current) && !informative(candidate)) return current;
    return candidate;
  }

  private hydrateToolActivityLogs() {
    if (!this.execution?.mcp_usage_logs?.length) {
      return;
    }
    if (this.execution.mcp_usage_logs.length > this.toolCalls) {
      this.toolCalls = this.execution.mcp_usage_logs.length;
    }
    const existingToolLogKeys = new Set(
      this.logs
        .filter((log) => log.type === 'mcp_call')
        .map((log) =>
          [
            log.timestamp,
            log.payload?.server_name ?? 'MCP',
            log.payload?.tool_name ?? '',
          ].join(':')
        )
    );
    const synthesizedLogs = this.execution.mcp_usage_logs
      .map((entry) => {
        const timestamp =
          typeof entry?.timestamp === 'string'
            ? entry.timestamp
            : this.execution?.start_time || new Date().toISOString();
        const toolName =
          typeof entry?.tool_name === 'string' ? entry.tool_name.trim() : '';
        const serverName =
          typeof entry?.server_name === 'string' && entry.server_name.trim()
            ? entry.server_name.trim()
            : 'MCP';
        if (!toolName) {
          return null;
        }
        const key = [timestamp, serverName, toolName].join(':');
        if (existingToolLogKeys.has(key)) {
          return null;
        }
        existingToolLogKeys.add(key);
        return {
          execution_id: this.executionId!,
          timestamp,
          type: 'mcp_call',
          payload: {
            ...entry,
            tool_name: toolName,
            server_name: serverName,
          },
        } satisfies FlowExecutionUpdate;
      })
      .filter((entry): entry is FlowExecutionUpdate => entry !== null);
    if (synthesizedLogs.length > 0) {
      this.logs = [...this.logs, ...synthesizedLogs].sort(
        (left, right) =>
          parseUTCDate(left.timestamp).getTime() -
          parseUTCDate(right.timestamp).getTime()
      );
    }
  }

  /**
   * What makes two gateway rows the same model call.
   *
   * The correlation id (or the upstream request id, or the request
   * fingerprint) identifies one call to a provider, so two rows carrying it
   * at the same second are one call recorded twice. Without any of those the
   * fallback is the second it happened plus everything the call measured:
   * two distinct calls that agree on model, status, tokens, cost and
   * duration inside the same second are not something a run does, unless
   * they are two audit rows with different `api_usage_id`s: the loop below
   * treats those as the two calls the gateway recorded.
   */
  private getGatewayCallIdentity(event: FlowGatewayEvent): string {
    const payload = event.payload || {};
    const second = (event.timestamp || '').slice(0, 19);
    const correlation =
      (typeof payload.correlation_id === 'string' && payload.correlation_id) ||
      (typeof payload.request_id === 'string' && payload.request_id) ||
      payload.upstream_request_id ||
      payload.request_fingerprint ||
      '';
    if (correlation) return `correlated:${correlation}:${second}`;
    return [
      'fingerprint',
      second,
      payload.model_alias ?? payload.requested_model ?? 'no-model',
      payload.status_code ?? 'no-status',
      payload.total_tokens ?? 'no-tokens',
      payload.estimated_cost ?? 'no-cost',
      payload.duration_ms ?? 'no-duration',
    ].join(':');
  }

  private getGatewayEventKey(event: FlowGatewayEvent): string {
    const apiUsageId = event.payload?.api_usage_id;
    if (typeof apiUsageId === 'string' && apiUsageId) {
      return apiUsageId;
    }
    return [
      event.execution_id,
      event.timestamp ?? 'no-timestamp',
      event.payload?.upstream_request_id ?? 'no-request-id',
      event.payload?.model_alias ??
        event.payload?.requested_model ??
        'no-model',
    ].join(':');
  }

  private getTotalToolCallCount(): number {
    const execution = this.execution;
    if (
      execution &&
      !RUNNING_STATUSES.has(execution.status) &&
      typeof execution.tool_calls_count === 'number'
    )
      return execution.tool_calls_count;
    const persistedCount = Array.isArray(this.execution?.mcp_usage_logs)
      ? this.execution.mcp_usage_logs.length
      : 0;
    return Math.max(
      this.toolCalls,
      persistedCount,
      this.getToolActivityEntries().length
    );
  }

  private normalizeToolName(value: unknown): string | null {
    if (typeof value !== 'string') {
      return null;
    }
    const normalized = value.trim();
    if (!normalized) {
      return null;
    }
    if (
      /^v\d+$/i.test(normalized) ||
      /^(mcp|tool|tools|http|https)$/i.test(normalized) ||
      normalized.startsWith('/') ||
      normalized.includes('://') ||
      normalized.split('/').length > 1
    ) {
      return null;
    }
    return normalized;
  }

  private extractToolNameFromText(value: unknown): string | null {
    if (typeof value !== 'string') {
      return null;
    }
    for (const pattern of [
      /called tool:\s*([a-zA-Z0-9._:-]+)/i,
      /tool:\s*([a-zA-Z0-9._:-]+)/i,
    ]) {
      const match = value.match(pattern);
      if (match && match[1]) {
        return match[1].trim();
      }
    }
    return null;
  }

  private normalizeToolActivityEntry(
    payload: any,
    timestamp: string,
    entryId?: string
  ): ToolActivityEntry | null {
    if (!payload || typeof payload !== 'object') {
      return null;
    }

    const explicitName =
      (typeof payload.tool_name === 'string' && payload.tool_name.trim()) ||
      (typeof payload.tool === 'string' && payload.tool.trim()) ||
      (typeof payload.name === 'string' && payload.name.trim());

    const toolName =
      explicitName ||
      this.extractToolNameFromText(payload.message) ||
      this.extractToolNameFromText(payload.result_summary) ||
      this.extractToolNameFromText(payload.error);

    if (!toolName) {
      return null;
    }

    const serverName =
      typeof payload.server_name === 'string' && payload.server_name.trim()
        ? payload.server_name.trim()
        : 'MCP';
    const detail =
      typeof payload.result_summary === 'string' &&
      payload.result_summary.trim()
        ? payload.result_summary.trim()
        : typeof payload.error === 'string' && payload.error.trim()
          ? payload.error.trim()
          : typeof payload.message === 'string' &&
              payload.message.trim() &&
              !payload.message.includes(toolName)
            ? payload.message.trim()
            : undefined;

    return {
      key: String(
        entryId ||
          payload.id ||
          payload.tool_call_id ||
          payload.call_id ||
          `legacy:${JSON.stringify([timestamp, serverName, toolName])}`
      ),
      timestamp,
      toolName,
      serverName,
      status: typeof payload.status === 'string' ? payload.status : undefined,
      detail,
      payload,
    };
  }

  private getToolActivityEntries(): ToolActivityEntry[] {
    const entries: ToolActivityEntry[] = [];

    const persistedLogs = Array.isArray(this.execution?.mcp_usage_logs)
      ? this.execution.mcp_usage_logs
      : [];
    for (const entry of persistedLogs) {
      const timestamp =
        typeof entry?.timestamp === 'string'
          ? entry.timestamp
          : this.execution?.start_time || new Date().toISOString();
      const normalized = this.normalizeToolActivityEntry(entry, timestamp);
      if (normalized) {
        entries.push(normalized);
      }
    }

    for (const log of this.liveToolActivityEvents) {
      if (log.type !== 'tool_call' && log.type !== 'mcp_call') {
        continue;
      }
      const normalized = this.normalizeToolActivityEntry(
        log.payload,
        log.timestamp,
        log.log_id
      );
      if (normalized) {
        entries.push(normalized);
      }
    }

    // Older tool logs have no id. Keep repeated calls distinct without
    // changing their keys on every render or when a later call is appended.
    const occurrences = new Map<string, number>();
    for (const entry of entries) {
      if (!entry.key.startsWith('legacy:')) continue;
      const occurrence = occurrences.get(entry.key) || 0;
      occurrences.set(entry.key, occurrence + 1);
      entry.key += `:${occurrence}`;
    }
    const seen = new Set<string>();
    return entries
      .sort(
        (left, right) =>
          parseUTCDate(right.timestamp).getTime() -
          parseUTCDate(left.timestamp).getTime()
      )
      .filter((entry) => {
        if (seen.has(entry.key)) {
          return false;
        }
        seen.add(entry.key);
        return true;
      });
  }

  private renderGatewayEvent(event: FlowGatewayEvent, hideBilling = false) {
    // A live call has no row id yet; its usage id survives the read-back.
    const key = this.getGatewayEventKey(event);
    return html`
      <preloop-gateway-event
        .event=${{ ...event }}
        .expanded=${this.expandedGatewayEvents.has(key)}
        hide-timestamp
        ?hide-billing=${hideBilling}
        @gateway-event-expand=${(e: CustomEvent) => {
          this.setEntryExpanded(
            this.expandedGatewayEvents,
            key,
            e.detail.expanded
          );
          if (e.detail.expanded && event.id) {
            this.handleGatewayEventExpand(event.id);
          }
        }}
      ></preloop-gateway-event>
    `;
  }

  /**
   * Tabs are deep-linkable (`?tab=logs`) and remembered per user, so a
   * reload lands where the operator was reading instead of always on the
   * Timeline.
   */
  private resolveInitialTab(): ExecutionTab {
    const fromUrl = new URLSearchParams(window.location.search).get('tab');
    if (isExecutionTab(fromUrl)) {
      return fromUrl;
    }
    try {
      const remembered = window.localStorage.getItem(TAB_STORAGE_KEY);
      if (isExecutionTab(remembered)) {
        return remembered;
      }
    } catch {
      // Private-mode storage failures must not keep the page from rendering.
    }
    return 'timeline';
  }

  private packStatus(): string {
    return this.evidenceStatus?.status || '';
  }

  private showReportTab(): boolean {
    return ['available', 'expired', 'failed'].includes(this.packStatus());
  }

  private evidenceRequest = 0;
  private evidenceRead?: EarlyEvidence;

  private async loadEvidenceStatus(executionId: string): Promise<void> {
    const request = ++this.evidenceRequest;
    const generation = this.executionGeneration;
    const run = this.execution;
    const current = () =>
      this.isConnected &&
      request === this.evidenceRequest &&
      generation === this.executionGeneration &&
      this.execution?.status === run?.status &&
      this.matchesRun({ execution_id: executionId, flow_id: run?.flow_id });
    const read = getEvidenceStatus(executionId, this.detailRead?.signal);
    this.evidenceRead = { id: executionId, read };
    try {
      const status = await read;
      if (!current()) return;
      if (sameEvidencePack(this.evidenceStatus, status)) return;
      this.evidenceStatus = status;
      if (!this.showReportTab() && this.activeTab === 'report') {
        this.activeTab = 'timeline';
      }
    } catch {
      if (current() && this.evidenceStatus !== null) {
        this.evidenceStatus = null;
      }
    }
  }

  private openReportTab(): void {
    if (!this.showReportTab()) return;
    this.activeTab = 'report';
    this.rememberTab('report');
  }

  /**
   * The error line shows only the first line, clamped to three. The whole
   * message (stack trace included) is in the Output tab, so this opens it
   * and brings it into view instead of leaving it behind a tooltip.
   */
  private showFullError = async (): Promise<void> => {
    this.activeTab = 'output';
    this.rememberTab('output');
    await this.updateComplete;
    const group = this.renderRoot.querySelector('sl-tab-group') as
      (HTMLElement & { show?: (panel: string) => void }) | null;
    group?.show?.('output');
    group?.scrollIntoView?.({ block: 'start', behavior: 'smooth' });
  };

  private rememberTab(tab: ExecutionTab) {
    try {
      window.localStorage.setItem(TAB_STORAGE_KEY, tab);
    } catch {
      // Ignore: remembering the tab is a convenience, not a requirement.
    }
    const url = new URL(window.location.href);
    if (url.searchParams.get('tab') !== tab) {
      url.searchParams.set('tab', tab);
      window.history.replaceState(
        window.history.state,
        '',
        `${url.pathname}${url.search}${url.hash}`
      );
    }
  }

  handleTabShow(e: CustomEvent) {
    const name = e.detail?.name;
    if (!isExecutionTab(name)) return;
    this.activeTab = name;
    this.rememberTab(name);
    if (name === 'transcript' && !this.transcriptRequested) {
      // The transcript reads its own bounded pages, once per execution.
      void this.loadTranscript();
      return;
    }
    if (this.isLoadingGatewayEvents) return;
    if (name === 'timeline' && !this.gatewayEventsLoaded) {
      this.loadGatewayEvents(true, true);
    }
  }

  private jumpToLatest() {
    this.timelineEndKey = undefined;
    this.timelineRowsShown = TIMELINE_ROWS_SHOWN;
    this.timelineFollow.resume();
  }

  /** Log lines that arrived while the reader held the log still. */
  private newLogLines(): number {
    return this.logFollow.newSince(
      this.getFilteredLogs(),
      executionLogIdentity
    );
  }

  private setEntryExpanded(
    entries: Set<string>,
    key: string,
    expanded: boolean
  ): void {
    if (expanded) entries.add(key);
    else entries.delete(key);
    this.requestUpdate();
  }

  private toggleLogGroup(logs: FlowExecutionUpdate[]) {
    const next = new Set(this.expandedLogGroups);
    const expanded = logs.some((log) => next.has(executionLogIdentity(log)));
    for (const log of logs) {
      const key = executionLogIdentity(log);
      if (expanded) next.delete(key);
      else next.add(key);
    }
    this.expandedLogGroups = next;
  }

  private handleLogSearchInput(event: Event) {
    this.logSearchQuery = (
      event.target as HTMLInputElement & { value: string }
    ).value;
  }

  private getFilteredLogs(): FlowExecutionUpdate[] {
    const query = this.logSearchQuery.trim().toLowerCase();
    if (!query) return this.logs;
    return this.logs.filter((log) =>
      this.getLogSearchText(log).includes(query)
    );
  }

  private getLogSearchText(log: FlowExecutionUpdate): string {
    const payload = log.payload;
    const text =
      typeof payload === 'string'
        ? payload
        : payload?.content ||
          payload?.message ||
          payload?.line ||
          JSON.stringify(payload || {});
    return `${log.type} ${log.timestamp} ${text}`.toLowerCase();
  }

  @state() private trail?: RunTrail;
  @state() private trailFailed = false;
  @state() private trailPending = false;
  private trailKey = '';
  private trailAbort?: AbortController;

  private clearTrail(): void {
    this.trailAbort?.abort();
    this.trail = undefined;
    this.trailKey = '';
    this.trailFailed = this.trailPending = false;
  }

  private async loadTrail(offset = 0, force = false): Promise<void> {
    const run = this.execution;
    if (!run || this.accessWithdrawn || run.id !== this.executionId) return;
    const key = [run.id, run.status, run.tool_calls_count].join(':');
    if (!force && !offset && this.trailKey === key) return;
    const previous = offset ? this.trail : undefined;
    if (!offset) this.clearTrail();
    this.trailKey = key;
    this.trailPending = true;
    const request = (this.trailAbort = new AbortController());
    try {
      const trail = await readTrail(run.id, offset, request.signal);
      if (request.signal.aborted || this.executionId !== trail.id) return;
      this.trail = previous
        ? {
            ...previous,
            links: [...previous.links, ...trail.links],
            next_offset: trail.next_offset,
          }
        : trail;
      this.trailFailed = false;
    } catch {
      if (!request.signal.aborted) {
        this.trail = undefined;
        this.trailFailed = true;
      }
    } finally {
      if (!request.signal.aborted) this.trailPending = false;
    }
  }

  private trailNotice() {
    if (this.trailFailed)
      return html`<div class="trail-notice" role="status">
        Run trail unavailable. Timeline events are still shown.
        <button type="button" @click=${() => this.loadTrail(0, true)}>
          Retry
        </button>
      </div>`;
    const trail = this.trail;
    if (!trail) return nothing;
    return html`<div class="trail-notice" role="status">
      ${trail.receipts_shortened ? 'First 50 receipts shown.' : nothing}
      ${this.canViewApprovals && trail.approvals.length ? 'Up to 5 linked calls from the 50 most recent eligible requests.' : nothing}
      ${
        trail.next_offset != null
          ? html`Showing the first ${trail.next_offset} starts.
              <button
                type="button"
                ?disabled=${this.trailPending}
                @click=${() => this.loadTrail(trail.next_offset!)}
              >
                Show more starts
              </button>`
          : nothing
      }
    </div>`;
  }

  /**
   * One chronological stream: gateway requests, tool calls, status changes
   * and the run's own log lines, oldest first. Consecutive log lines fold
   * into a single "N log lines" row so the events an operator is looking
   * for are not buried under container chatter.
   */
  private buildTimelineItems(): TimelineItem[] {
    const items: TimelineItem[] = [];
    const execution = this.execution;

    if (execution) {
      items.push({
        kind: 'status',
        key: 'status-start',
        timestamp: execution.start_time,
        statusLabel: 'Run started',
        statusDetail: this.trail ? this.triggerLabel(execution) : undefined,
        statusVariant: 'neutral',
      });
      if (execution.end_time && !this.isExecutionRunning()) {
        items.push({
          kind: 'status',
          key: 'status-end',
          timestamp: execution.end_time,
          statusLabel: executionStatusLabel(execution.status),
          statusVariant: executionStatusVariant(execution.status),
          statusDetail: firstErrorLine(
            automaticStopReason(execution) ||
              limitCauseLine(execution.stop_limit) ||
              execution.error_message
          ),
        });
      }
    }

    if (this.trail && this.trail.id === execution?.id) {
      items.push(...trailEvents(this.trail, this.canViewApprovals));
    }

    // identity -> the `api_usage_id`s already listed under it ('' for a row
    // that carries none, such as one read off the container stream).
    const seenGatewayCalls = new Map<string, Set<string>>();
    for (const event of this.gatewayEvents) {
      // The gateway-events endpoint returns every log row of the execution,
      // not only the model calls. The non-call rows are the same rows the
      // logs endpoint already gave us, so only model calls earn a card here.
      if (!isModelGatewayCall(event)) continue;
      // A model call that reached us twice, once from the container stream
      // and once from its audit row, is one call. Listing it twice made a
      // run look like it called the model four times when it called twice.
      const identity = this.getGatewayCallIdentity(event);
      const usageId =
        typeof event.payload?.api_usage_id === 'string'
          ? event.payload.api_usage_id
          : '';
      const listed = seenGatewayCalls.get(identity);
      if (listed) {
        // A run that fans out identical prompts inside one second produces
        // rows the fingerprint cannot tell apart. Two audit rows with
        // different usage ids are two calls the gateway recorded, so only
        // the correlated identity, or a row with no usage id of its own,
        // collapses into what is already there.
        const twoRecordedCalls =
          identity.startsWith('fingerprint:') &&
          usageId !== '' &&
          !listed.has(usageId) &&
          [...listed].some((seen) => seen !== '');
        if (!twoRecordedCalls) continue;
        listed.add(usageId);
      } else {
        seenGatewayCalls.set(identity, new Set([usageId]));
      }
      items.push({
        kind: 'gateway',
        key: `gateway-${this.getGatewayEventKey(event)}`,
        timestamp: event.timestamp || execution?.start_time || '',
        gatewayEvent: event,
      });
    }

    for (const entry of this.getToolActivityEntries()) {
      items.push({
        kind: 'tool',
        key: `tool-${entry.key}`,
        timestamp: entry.timestamp,
        tool: entry,
      });
    }

    this.logs.forEach((log) => {
      // Tool calls get their own row above; repeating them as log lines
      // would double every tool in the stream.
      if (log.type === 'tool_call' || log.type === 'mcp_call') return;
      if (
        log.type === 'delegation_refusal' ||
        (log.type === 'chain_trigger' && log.payload?.outcome === 'refused')
      ) {
        items.push({
          kind: 'status',
          key: `refusal-${executionLogIdentity(log)}`,
          timestamp: log.timestamp,
          statusLabel: 'Start refused',
          statusDetail:
            log.type === 'delegation_refusal' ? 'Agent called' : 'Flow trigger',
        });
        return;
      }
      items.push({
        kind: 'log',
        key: `log-${executionLogIdentity(log)}`,
        timestamp: log.timestamp,
        log,
      });
    });

    return items
      .map((item, index) => ({ item, index }))
      .sort((left, right) => {
        const delta =
          timelineTime(left.item.timestamp) -
          timelineTime(right.item.timestamp);
        return delta !== 0 ? delta : left.index - right.index;
      })
      .map((entry) => entry.item);
  }

  private getTimelineRows(): TimelineRow[] {
    const rows: TimelineRow[] = [];
    for (const item of this.buildTimelineItems()) {
      if (item.kind === 'log' && item.log) {
        const last = rows[rows.length - 1];
        if (last && last.kind === 'logs') {
          last.logs.push(item.log);
          continue;
        }
        rows.push({
          kind: 'logs',
          key: `logs-${item.key}`,
          timestamp: item.timestamp,
          logs: [item.log],
        });
        continue;
      }
      rows.push({
        kind: 'event',
        key: item.key,
        timestamp: item.timestamp,
        item,
      });
    }
    return rows;
  }

  private renderTimelineTime(timestamp: string) {
    if (!timestamp) return html`<span class="timeline-time">--:--:--</span>`;
    return html`<span
      class="timeline-time"
      title=${formatUTCDateTime(timestamp)}
      >${formatLocalTime(timestamp)}</span
    >`;
  }

  /**
   * Gateway rows whose billing line repeats the gateway row shown above them.
   *
   * Only the first row of a run of same-billed calls prints "Billed to"; the
   * rest would repeat it word for word (#1692).
   */
  private repeatedBillingKeys(rows: TimelineRow[]): Set<string> {
    const repeated = new Set<string>();
    let previous: string | null = null;
    for (const row of rows) {
      if (row.kind !== 'event') continue;
      const event =
        row.item.kind === 'gateway' ? row.item.gatewayEvent : undefined;
      if (!event) continue;
      const billing = billingAttribution(event.payload || {});
      // "Billing path not recorded" says nothing a reader can act on, and
      // printed under every call it doubled the timeline's height (#1692).
      if (billing === previous || billing === BILLING_NOT_RECORDED)
        repeated.add(row.key);
      previous = billing;
    }
    return repeated;
  }

  private renderTimelineRow(row: TimelineRow, hideBilling = false) {
    if (row.kind === 'logs') {
      const expanded = row.logs.some((log) =>
        this.expandedLogGroups.has(executionLogIdentity(log))
      );
      const count = row.logs.length;
      return html`
        <div class="timeline-row timeline-logs">
          ${this.renderTimelineTime(row.timestamp)}
          <div class="timeline-body">
            <button
              class="log-group-toggle"
              type="button"
              aria-expanded=${expanded ? 'true' : 'false'}
              @click=${() => this.toggleLogGroup(row.logs)}
            >
              <sl-icon
                name=${expanded ? 'chevron-down' : 'chevron-right'}
              ></sl-icon>
              ${count} log line${count === 1 ? '' : 's'}
            </button>
            ${disclose(
              expanded,
              () =>
                html`<div class="log-group-lines">
                  ${row.logs.map((log) => this.renderLogEntry(log))}
                </div>`
            )}
          </div>
        </div>
      `;
    }

    const item = row.item;
    if (item.kind === 'trail') {
      return html`<div class="timeline-row timeline-trail">
        ${this.renderTimelineTime(row.timestamp)}
        <div class="timeline-body">${item.body}</div>
      </div>`;
    }
    if (item.kind === 'gateway' && item.gatewayEvent) {
      return html`
        <div class="timeline-row timeline-gateway">
          ${this.renderTimelineTime(row.timestamp)}
          <div class="timeline-body">
            ${this.renderGatewayEvent(item.gatewayEvent, hideBilling)}
          </div>
        </div>
      `;
    }

    if (item.kind === 'tool' && item.tool) {
      const tool = item.tool;
      return html`
        <div
          class="timeline-row timeline-tool"
          tabindex="-1"
          data-tool-key=${tool.key}
        >
          ${this.renderTimelineTime(row.timestamp)}
          <div class="timeline-body">
            <sl-details
              class="timeline-details"
              .open=${this.expandedToolEntries.has(tool.key)}
              @sl-show=${(event: Event) => {
                if (event.target === event.currentTarget)
                  this.setEntryExpanded(
                    this.expandedToolEntries,
                    tool.key,
                    true
                  );
              }}
              @sl-hide=${(event: Event) => {
                if (event.target === event.currentTarget)
                  this.setEntryExpanded(
                    this.expandedToolEntries,
                    tool.key,
                    false
                  );
              }}
            >
              <div slot="summary" class="timeline-summary">
                <span class="timeline-title">${tool.toolName}</span>
                <span class="timeline-meta">${tool.serverName}</span>
                ${
                  tool.status
                    ? html`<sl-badge
                        class="chip"
                        pill
                        variant=${toolCallStatusVariant(tool.status)}
                        >${executionStatusLabel(tool.status)}</sl-badge
                      >`
                    : ''
                }
              </div>
              ${
                tool.detail
                  ? html`<div class="timeline-meta timeline-detail">
                      ${tool.detail}
                    </div>`
                  : ''
              }
              <json-tree .data=${tool.payload}></json-tree>
            </sl-details>
          </div>
        </div>
      `;
    }

    return html`
      <div class="timeline-row timeline-status">
        ${this.renderTimelineTime(row.timestamp)}
        <div class="timeline-body">
          <span class="timeline-title">${item.statusLabel}</span>
          ${
            item.statusDetail
              ? html`<span class="timeline-meta">${item.statusDetail}</span>`
              : ''
          }
        </div>
      </div>
    `;
  }

  private async revealFailure(key: string): Promise<void> {
    const rows = this.getTimelineRows();
    const index = rows.findIndex(
      (row) => row.kind === 'event' && row.item.tool?.key === key
    );
    if (index < 0) return;
    this.timelineRowsShown = TIMELINE_ROWS_SHOWN;
    const end = Math.max(
      TIMELINE_ROWS_SHOWN,
      index + Math.floor(TIMELINE_ROWS_SHOWN / 2)
    );
    this.timelineEndKey = end < rows.length ? rows[end - 1].key : undefined;
    this.timelineFollow.pause();
    this.expandedToolEntries.add(key);
    this.activeTab = 'timeline';
    this.rememberTab('timeline');
    this.requestUpdate();
    await this.updateComplete;
    this.renderRoot
      .querySelector<HTMLElement & { show(name: string): void }>(
        '.execution-tabs'
      )
      ?.show('timeline');
    const target = Array.from(
      this.renderRoot.querySelectorAll<HTMLElement>('[data-tool-key]')
    ).find((el) => el.dataset.toolKey === key);
    target?.focus({ preventScroll: true });
    target?.scrollIntoView({ block: 'center' });
  }

  private renderTimelinePanel(running: boolean) {
    const rows = this.getTimelineRows();
    // The newest entries, oldest first. A long run is hundreds of rows, and
    // drawing all of them made the page tens of thousands of pixels tall
    // before anyone scrolled (#1586).
    const anchor = this.timelineEndKey
      ? rows.findIndex((row) => row.key === this.timelineEndKey)
      : -1;
    const end = anchor < 0 ? rows.length : anchor + 1;
    // Paused, the first row shown stays the first: arrivals only add below.
    const arrived = this.timelineFollow.newSince(rows, (row) => row.key);
    const hiddenRows = Math.max(
      0,
      end - this.timelineRowsShown - (anchor < 0 ? arrived : 0)
    );
    const visibleRows = rows.slice(hiddenRows, end);
    const repeatedBilling = this.repeatedBillingKeys(visibleRows);
    // The case already has status rows while logs and model calls arrive.
    // Avoid moving a loading line down the page after each response.
    const timelineLoading =
      this.isLoadingLogs ||
      (this.isLoadingGatewayEvents && !this.gatewayEventsLoaded);
    return html`
      <div class="timeline-panel">
        ${this.trailNotice()}
        <div class="timeline-toolbar">
          <span class="timeline-count"
            >${rows.length} entr${rows.length === 1 ? 'y' : 'ies'}</span
          >
          ${
            running
              ? html`
                  <sl-button
                    size="small"
                    variant="text"
                    class="follow-pill"
                    data-testid="follow-live"
                    @click=${() =>
                      this.timelineFollow.following
                        ? this.timelineFollow.pause()
                        : this.jumpToLatest()}
                  >
                    <sl-icon
                      slot="prefix"
                      name=${this.timelineFollow.following ? 'pause-fill' : 'play-fill'}
                    ></sl-icon>
                    ${this.timelineFollow.following ? 'Following live' : 'Paused'}
                  </sl-button>
                `
              : ''
          }
        </div>
        <div
          class="timeline-stream ${running ? 'is-live' : ''}"
          data-testid="timeline-stream"
          aria-busy=${isNewConsole() ? String(timelineLoading) : nothing}
        >
          <div data-follow-content>
            ${
              hiddenRows > 0
                ? html`<div
                    class="load-previous"
                    data-testid="timeline-earlier-entries"
                  >
                    <sl-button
                      size="small"
                      variant="default"
                      @click=${() => {
                        this.timelineRowsShown += TIMELINE_ROWS_STEP;
                      }}
                    >
                      Show ${Math.min(hiddenRows, TIMELINE_ROWS_STEP)} earlier
                      entr${Math.min(hiddenRows, TIMELINE_ROWS_STEP) === 1 ? 'y' : 'ies'}
                    </sl-button>
                  </div>`
                : ''
            }
            ${
              this.gatewayEventsTruncated && hiddenRows === 0
                ? html`<div
                    class="load-previous timeline-truncated"
                    data-testid="timeline-truncated"
                  >
                    <span>
                      Showing the latest
                      ${this.gatewayEvents.filter(isModelGatewayCall).length}
                      model
                      calls${
                        this.gatewayEventsBounded
                          ? '.'
                          : ', the most one read returns. The summary totals still cover the whole run.'
                      }
                    </span>
                    ${
                      this.gatewayEventsBounded
                        ? html`<sl-button
                            size="small"
                            variant="default"
                            data-testid="load-earlier-calls"
                            ?loading=${this.isLoadingGatewayEvents}
                            @click=${() => void this.loadGatewayEvents(true)}
                          >
                            Load earlier model calls
                          </sl-button>`
                        : ''
                    }
                  </div>`
                : ''
            }
            ${
              rows.length === 0 && !timelineLoading
                ? html`<div class="panel-empty">
                    Nothing recorded for this run yet.
                  </div>`
                : repeat(
                    visibleRows,
                    (row) => row.key,
                    (row) =>
                      this.renderTimelineRow(row, repeatedBilling.has(row.key))
                  )
            }
            ${
              end < rows.length
                ? html`<div class="load-previous">
                    <sl-button
                      size="small"
                      data-testid="timeline-later"
                      @click=${() => {
                        const next = end + TIMELINE_ROWS_SHOWN;
                        this.timelineEndKey =
                          next < rows.length ? rows[next - 1].key : undefined;
                        this.timelineRowsShown = TIMELINE_ROWS_SHOWN;
                      }}
                      >Show later entries</sl-button
                    >
                    <sl-button size="small" @click=${this.jumpToLatest}
                      >Latest entries</sl-button
                    >
                  </div>`
                : nothing
            }
            ${
              timelineLoading && (!isNewConsole() || !visibleRows.length)
                ? html`<div
                    class="panel-loading"
                    data-testid="timeline-loading"
                  >
                    ${isNewConsole() ? html`<span aria-hidden="true" class="case-stroke"></span>` : html`<sl-spinner></sl-spinner>`}
                    Loading activity…
                  </div>`
                : ''
            }
          </div>
        </div>
        ${
          running && this.timelineFollow.away
            ? html`<sl-button
                class="jump-latest"
                data-testid="jump-latest"
                size="small"
                pill
                @click=${this.jumpToLatest}
                >${jumpToLatestLabel(arrived, 'entry')}</sl-button
              >`
            : ''
        }
      </div>
    `;
  }

  /**
   * The pre-check that decided this run (#2541): the decision, why, the rule
   * that decided and the matched items the agent was given. Nothing for a
   * run without a pre-check, which is almost every run.
   */
  private renderPrecheckPanel(execution: FlowExecution) {
    const document = execution.precheck;
    if (!document || typeof document !== 'object') return nothing;
    const skipped = (execution.status || '').toUpperCase() === 'SKIPPED';
    const count = Number(document.skip_count) || 0;
    const first = document.first_skipped_at;
    const last = document.last_skipped_at;
    return html`<section class="precheck-panel" data-precheck-panel>
      <h2 class="section-title">Pre-check</h2>
      ${
        skipped
          ? html`<p class="precheck-panel-lead">
              No agent started.
              ${
                count > 1 && first && last
                  ? html`Skipped ${count.toLocaleString()} times in a row, from
                      <span title=${formatLocalDateTime(first)}
                        >${formatRelativeTime(first)}</span
                      >
                      to
                      <span title=${formatLocalDateTime(last)}
                        >${formatRelativeTime(last)}</span
                      >.`
                  : nothing
              }
            </p>`
          : nothing
      }
      <flow-precheck-decision
        .document=${document}
        .summary=${skipped ? execution.model_output_summary || '' : ''}
      ></flow-precheck-decision>
    </section>`;
  }

  private incompleteReviewText(execution: FlowExecution): string | undefined {
    const result = execution.result;
    if (
      execution.status !== 'FAILED' ||
      execution.failure_category !== 'agent_reported_failure' ||
      (execution.platform_review?.status !== 'status_only' &&
        execution.platform_review?.review !== 'incomplete') ||
      execution.result_schema_validation?.valid !== true ||
      result?.verdict !== 'error' ||
      (result.success !== undefined && result.success !== false)
    )
      return undefined;
    // Match platform_review.render_review for custom result schemas.
    return [result.summary, result.review, result.overview].find(
      (value): value is string =>
        typeof value === 'string' && value.trim().length > 0
    );
  }

  private renderIncompleteReview(execution: FlowExecution) {
    const review = this.incompleteReviewText(execution);
    if (!review) return nothing;
    const { findings } = execution.result;
    const count = Array.isArray(findings) ? findings.length : 0;
    return html`
      <section class="output-section" data-testid="incomplete-review">
        <h2 class="section-title">Incomplete review</h2>
        <p>
          ${
            execution.platform_review?.review === 'incomplete'
              ? 'This review was posted on the pull request, marked as incomplete. It does not count as a review.'
              : 'Only the commit status was published. This review is incomplete.'
          }
          ${count ? `It contains ${count} provisional finding${count === 1 ? '' : 's'}.` : ''}
        </p>
        ${isNewConsole() ? agentText(review) : html`<pre class="output-summary">${review}</pre>`}
      </section>
    `;
  }

  /**
   * Limit the manual check to plausible saved reviews. Only a preview can
   * verify capture, revision, inspection and publication evidence.
   */
  private showSavedAnswerCheck(execution: FlowExecution): boolean {
    if (
      isNewConsole() ||
      !this.canCheckSavedAnswer ||
      execution.refinalization ||
      execution.stop_source ||
      execution.stop_reason ||
      !execution.result ||
      this.flow?.id !== execution.flow_id ||
      this.flow.git_clone_config?.publication_mode !== 'read_only'
    )
      return false;
    const category = execution.failure_category;
    const recoverable = [
      'model_transient',
      'result_selection_failed',
      'execution_error',
      'orchestration_error',
    ].includes(category ?? '');
    if (execution.status === 'FAILED') return recoverable;
    // Only an unselected native/file envelope can yield a different answer
    // for a run that already succeeded.
    const answers = execution.result._preloop_native_result_candidates_v1;
    return (
      execution.status === 'SUCCEEDED' &&
      (category == null || recoverable) &&
      !!(answers?.native || answers?.file)
    );
  }

  private renderOutputPanel(execution: FlowExecution) {
    const stopReason = automaticStopReason(execution);
    const hasAnything =
      stopReason ||
      execution.error_message ||
      execution.result ||
      execution.model_output_summary ||
      execution.platform_review ||
      (execution.actions_taken_summary || []).length > 0;

    if (!hasAnything) {
      return html`<div class="panel-empty">
        This run reported no result, summary or error.
      </div>`;
    }

    const termination = containerTerminationNotice(execution.result);

    return html`
      <div class="output-panel">
        ${
          /* Above the error text: when the runtime killed the container,
             that is the failure, and the agent's own last words are not. */
          termination
            ? html`
                <section
                  class="output-section"
                  data-testid="container-termination"
                >
                  <h2 class="section-title">Container exit</h2>
                  <p
                    class="termination-reason"
                    data-testid="termination-reason"
                  >
                    ${termination.reason}${
                      termination.exitCode !== null
                        ? ` (exit code ${termination.exitCode})`
                        : ''
                    }
                  </p>
                </section>
              `
            : ''
        }
        ${
          stopReason
            ? html`
                <section class="output-section" data-testid="stop-reason">
                  <h2 class="section-title">Why it stopped</h2>
                  <p>${stopReason}</p>
                </section>
              `
            : ''
        }
        ${
          execution.error_message &&
          !stopReason &&
          !isWaitingForRunnerOwner(execution)
            ? html`
                <section class="output-section">
                  <h2 class="section-title">Error</h2>
                  <pre class="error-block">${execution.error_message}</pre>
                </section>
              `
            : ''
        }
        ${
          execution.upstream_route?.upstream_hint
            ? html`<p class="upstream-hint" data-testid="upstream-hint">
                ${execution.upstream_route.upstream_hint.replace(
                  /:\s*https:\S+$/,
                  '.'
                )}
                <a
                  href=${STRUCTURED_RESULTS_DOCS_HREF}
                  target="_blank"
                  rel="noopener noreferrer"
                  >Structured results and upstream providers</a
                >
              </p>`
            : ''
        }
        ${this.renderIncompleteReview(execution)}
        ${renderResultSchemaErrors(execution.result_schema_validation)}
        ${
          this.showSavedAnswerCheck(execution)
            ? html`<execution-refinalize
                .executionId=${execution.id}
                @execution-refinalized=${() => void this.fetchExecution()}
              ></execution-refinalize>`
            : nothing
        }
        ${
          execution.platform_review
            ? html`<execution-platform-review
                .executionId=${execution.id}
                .record=${execution.platform_review}
                .finished=${!this.isExecutionRunning()}
                .canPublish=${this.canEditFlows}
                @platform-review-updated=${(e: CustomEvent) => {
                  if (
                    !this.execution ||
                    !this.canEditFlows ||
                    this.isExecutionRunning() ||
                    e.detail.execution_id !== execution.id ||
                    this.execution.platform_review !==
                      execution.platform_review ||
                    !this.matchesRun({
                      execution_id: execution.id,
                      flow_id: execution.flow_id,
                    })
                  )
                    return;
                  this.execution = {
                    ...this.execution,
                    platform_review: e.detail.record,
                  };
                }}
              ></execution-platform-review>`
            : ''
        }
        ${
          isNewConsole() && !this.incompleteReviewText(execution)
            ? this.renderReported(execution)
            : nothing
        }
        ${
          execution.result
            ? html`
                <section class="output-section">
                  <h2 class="section-title">Result</h2>
                  <json-tree .data=${execution.result}></json-tree>
                </section>
              `
            : ''
        }
        ${
          execution.model_output_summary && this.showRecorded(execution)
            ? html`
                <section class="output-section">
                  <h2 class="section-title">
                    ${isNewConsole() ? 'Output as recorded' : 'Summary'}
                    <sl-copy-button
                      value=${execution.model_output_summary}
                      copy-label="Copy summary"
                    ></sl-copy-button>
                  </h2>
                  <!-- Agents often report their whole stdout here, so it is
                       bounded and monospaced instead of running the page. -->
                  <pre class="output-summary" data-testid="output-summary">
${execution.model_output_summary}</pre>
                </section>
              `
            : ''
        }
        ${
          (execution.actions_taken_summary || []).length > 0
            ? html`
                <section class="output-section">
                  <h2 class="section-title">Actions taken</h2>
                  <json-tree
                    .data=${execution.actions_taken_summary}
                  ></json-tree>
                </section>
              `
            : ''
        }
      </div>
    `;
  }

  /** The report in readable form; the recorded output stays below it. */
  private renderReported(execution: FlowExecution) {
    const { text, events } = this.runAnswer(execution);
    const review = reviewReport(execution.result);
    if (!text && !events && !review) return nothing;
    return html`<section class="output-section" data-testid="reported">
      <h2 class="section-title">What it reported</h2>
      ${review ? renderReviewReport(review, executionSubjectUrl(execution)) : nothing}
      ${
        text
          ? agentText(text)
          : review
            ? nothing
            : html`<p>It recorded no final message.</p>`
      }
    </section>`;
  }

  /** Not twice: plain output that is already the report above is left out. */
  private showRecorded(execution: FlowExecution): boolean {
    if (!isNewConsole()) return true;
    const answer = this.runAnswer(execution);
    return (
      answer.text !== execution.model_output_summary?.trim() ||
      !!this.incompleteReviewText(execution)
    );
  }

  private renderTranscriptPanel(running: boolean) {
    return html`
      <div class="transcript-panel">
        ${this.renderTranscriptPageNote()}
        <session-chat-view
          .events=${this.transcriptEvents}
          .eventDetails=${this.eventDetails.byId}
          @session-event-detail-requested=${this.eventDetails.onRequest}
          .loading=${
            // Until the first page lands there is no conversation to build,
            // and claiming "nothing captured" in that gap would be a lie.
            this.transcriptLoading || !this.transcriptRequested
          }
          .hasMoreEvents=${this.transcriptNextCursor !== null}
          .loadingMoreEvents=${this.transcriptLoadingMore}
          @session-events-page-requested=${() => void this.loadTranscript(true)}
          .followLive=${running && this.timelineFollow.following}
          ?scrollable=${running}
          emptyText="No model conversation was captured for this run."
        ></session-chat-view>
      </div>
    `;
  }

  /** "Showing N of M" while older calls are left unread, and read errors. */
  private renderTranscriptPageNote() {
    if (this.transcriptError) {
      const older = this.transcriptFailedOlder;
      return html`<div class="transcript-page-note" role="alert">
        Failed to load the transcript: ${this.transcriptError}
        <sl-button
          size="small"
          variant="default"
          data-testid="transcript-retry"
          @click=${() => void this.loadTranscript(older)}
        >
          Retry
        </sl-button>
      </div>`;
    }
    const shown = this.transcriptEvents.length;
    const total = this.transcriptTotal;
    if (this.transcriptNextCursor === null || total === null || shown >= total)
      return nothing;
    return html`<div
      class="transcript-page-note"
      role="note"
      data-testid="transcript-page-note"
    >
      Showing the latest ${shown} of ${total} model calls.
    </div>`;
  }

  private renderLogsPanel(running: boolean) {
    const filtered = this.getFilteredLogs();
    const lastStart = Math.max(0, filtered.length - this.LOG_WINDOW_SIZE);
    const start = this.logFollow.following
      ? lastStart
      : Math.min(this.logWindowStart, lastStart);
    const visible = filtered.slice(start, start + this.LOG_WINDOW_SIZE);
    const query = this.logSearchQuery.trim();
    return html`
      <div class="logs-panel">
        <div class="logs-toolbar">
          <sl-input
            aria-label="Search execution logs"
            class="log-search"
            size="small"
            clearable
            placeholder="Search log lines"
            .value=${this.logSearchQuery}
            @sl-input=${this.handleLogSearchInput}
          >
            <sl-icon slot="prefix" name="search"></sl-icon>
          </sl-input>
          <div class="logs-toolbar-meta">
            <span class="timeline-count">
              ${
                query
                  ? `${filtered.length} of ${this.logs.length} lines`
                  : `${this.logs.length} line${this.logs.length === 1 ? '' : 's'}`
              }
            </span>
            ${
              this.logs.length > 0
                ? html`<sl-button
                    size="small"
                    variant="text"
                    @click=${() => void this.copyAllLogs()}
                  >
                    <sl-icon slot="prefix" name="clipboard"></sl-icon>
                    Copy logs
                  </sl-button>`
                : ''
            }
            ${
              running
                ? html`<sl-button
                    size="small"
                    variant="text"
                    data-testid="follow-logs"
                    @click=${() => {
                      this.logFollow.toggle();
                    }}
                  >
                    <sl-icon
                      slot="prefix"
                      name=${this.logFollow.following ? 'pause-fill' : 'play-fill'}
                    ></sl-icon>
                    ${this.logFollow.following ? 'Following live' : 'Paused'}
                  </sl-button>`
                : ''
            }
          </div>
        </div>
        ${
          filtered.length > this.LOG_WINDOW_SIZE
            ? html` <div class="logs-toolbar" aria-label="Log pages">
                <sl-button
                  size="small"
                  ?disabled=${start === 0}
                  @click=${() => {
                    this.logFollow.pause();
                    this.logWindowStart = Math.max(
                      0,
                      start - this.LOG_WINDOW_SIZE
                    );
                  }}
                >
                  Earlier lines
                </sl-button>
                <span
                  >Lines ${start + 1}–${start + visible.length} of
                  ${filtered.length}</span
                >
                <sl-button
                  size="small"
                  ?disabled=${start >= lastStart}
                  @click=${() => {
                    this.logFollow.pause();
                    this.logWindowStart = Math.min(
                      lastStart,
                      start + this.LOG_WINDOW_SIZE
                    );
                  }}
                >
                  Later lines
                </sl-button>
              </div>`
            : ''
        }
        <div
          class="log-container"
          tabindex="0"
          role="region"
          aria-label="Execution log"
        >
          <div data-follow-content>
            ${
              this.hasMoreLogs && !query
                ? html`
                    <div class="load-previous">
                      <sl-button
                        size="small"
                        variant="default"
                        ?loading=${this.isFetchingMoreLogs}
                        @click=${this.loadPreviousLogs}
                      >
                        Load previous logs
                      </sl-button>
                    </div>
                  `
                : ''
            }
            ${
              filtered.length === 0
                ? html`<div class="empty-logs">
                    <p>
                      ${
                        query
                          ? `No log line matches "${query}".`
                          : this.isLoadingLogs
                            ? 'Loading logs…'
                            : 'Waiting for logs…'
                      }
                    </p>
                  </div>`
                : visible.map((log) => this.renderLogEntry(log))
            }
          </div>
        </div>
        ${
          running && this.logFollow.away
            ? html`<sl-button
                class="jump-latest"
                data-testid="jump-latest-line"
                size="small"
                pill
                @click=${() => this.logFollow.resume()}
                >${jumpToLatestLabel(this.newLogLines(), 'line')}</sl-button
              >`
            : nothing
        }
      </div>
    `;
  }

  private renderInputPanel(execution: FlowExecution) {
    if (!execution.trigger_event_details && !execution.resolved_input_prompt) {
      return html`<div class="panel-empty">
        No trigger payload or resolved prompt was stored for this run.
      </div>`;
    }
    return html`
      <div class="input-panel">
        ${
          execution.trigger_event_details
            ? html`
                <section class="output-section">
                  <h2 class="section-title">Trigger event</h2>
                  <json-tree
                    .data=${execution.trigger_event_details}
                  ></json-tree>
                </section>
              `
            : ''
        }
        ${
          execution.resolved_input_prompt
            ? html`
                <section class="output-section">
                  <h2 class="section-title">
                    Resolved prompt
                    <sl-copy-button
                      value=${execution.resolved_input_prompt}
                    ></sl-copy-button>
                  </h2>
                  <pre class="prompt-block">
${execution.resolved_input_prompt}</pre>
                </section>
              `
            : ''
        }
      </div>
    `;
  }

  /**
   * Which model ran this execution.
   *
   * The API projects the answer from gateway usage, but a run whose usage
   * rows have aged out still has its gateway events on this page, so fall
   * back to counting those rather than showing a dash next to a page full
   * of model calls.
   */
  private getExecutionModelSource(
    execution: FlowExecution
  ): ExecutionModelSource {
    if (execution.model_alias || (execution.models_used || []).length > 0) {
      return execution;
    }

    const counts = new Map<string, ExecutionModelUsage>();
    for (const event of this.gatewayEvents) {
      const alias = event.payload?.model_alias;
      if (!alias) continue;
      const existing = counts.get(alias);
      if (existing) {
        existing.request_count = (existing.request_count || 0) + 1;
        continue;
      }
      counts.set(alias, {
        model_alias: alias,
        provider_name: event.payload?.provider_name || null,
        request_count: 1,
      });
    }

    const models = Array.from(counts.values()).sort(
      (left, right) => (right.request_count || 0) - (left.request_count || 0)
    );
    return {
      model_alias: models[0]?.model_alias || null,
      provider_name: models[0]?.provider_name || null,
      models_used: models,
    };
  }

  /**
   * Which OpenRouter upstream served the final answer, with every upstream
   * the run used and its request count in the title. Labelled "Providers"
   * when no request finished with stop, and hidden when the route recorded
   * no upstream.
   */
  /** The effort sent to the provider; hidden when none was sent. */
  private renderEffortSentStripItem(execution: FlowExecution) {
    const effort = executionEffortSent(execution.effective_requests);
    if (!effort) return '';
    return html`<div class="strip-item">
      <span class="strip-label">Effort sent</span>
      <span class="strip-value" data-testid="strip-effort">${effort}</span>
    </div>`;
  }

  private renderFallbackStripItem(execution: FlowExecution) {
    const fallback = execution.trigger_event_details?._model_routing?.fallback;
    if (!Array.isArray(fallback?.skipped) || !fallback.skipped.length) {
      return nothing;
    }
    return html`<div class="strip-item" data-testid="strip-fallback">
      <span class="strip-label">Answered by</span>
      <span class="strip-value">${fallback.answered?.model ?? 'None'}</span>
      <span class="strip-note"
        >Skipped
        ${fallback.skipped
          .map(
            (item: { model: string; reason: string }) =>
              `${item.model} (${item.reason})`
          )
          .join(', ')}</span
      >
    </div>`;
  }

  private renderUpstreamStripItem(execution: FlowExecution) {
    const providers = execution.upstream_route?.upstream_providers ?? [];
    if (providers.length === 0) {
      return '';
    }
    const finalAnswer =
      execution.upstream_route?.final_answer_upstream_provider ?? null;
    const title = providers
      .map(
        (entry) =>
          `${entry.provider}: ${entry.request_count} request${
            entry.request_count === 1 ? '' : 's'
          }`
      )
      .join(', ');
    // With no request ending in stop there is no final answer to attribute,
    // so the item names the providers instead of crediting the first one.
    return html`<div class="strip-item">
      <span class="strip-label"
        >${finalAnswer ? 'Served by' : 'Providers'}</span
      >
      <span
        class="strip-value"
        data-testid="strip-upstream"
        title=${finalAnswer ? `Final answer: ${finalAnswer}. ${title}` : title}
        >${finalAnswer ?? providers[0].provider}${
          providers.length > 1
            ? html`<span class="strip-note"
                >(+${providers.length - 1} more)</span
              >`
            : ''
        }</span
      >
    </div>`;
  }

  /**
   * CLI sessions the runner's usage hook linked to this host run. Hidden for
   * container runs and for host runs whose hook reported nothing.
   */
  private renderHostSessions() {
    const sessions = this.currentHostSessions()?.sessions ?? [];
    if (sessions.length === 0) {
      return '';
    }
    return html`<div class="host-sessions" data-testid="host-sessions">
      <span class="strip-label">Host CLI sessions</span>
      ${sessions.map((session) => {
        const id = session.conversation_id || 'unnamed session';
        const types = Object.entries(session.event_types)
          .map(([type, count]) => `${type} ${count}`)
          .join(', ');
        return html`<div
          class="host-session"
          data-testid="host-session"
          title=${types}
        >
          ${
            this.canViewSessions && session.runtime_session_id
              ? html`<a
                    class="strip-link"
                    href=${runtimeSessionPathRedirect(session.runtime_session_id)}
                    >${shortenIdentifier(id)}</a
                  >${this.sessionWindowLink(session.runtime_session_id, id)}`
              : shortenIdentifier(id)
          }
          <span class="strip-note"
            >${session.source || ''} · ${session.event_count.toLocaleString()}
            hook
            event${session.event_count === 1 ? '' : 's'}${
              session.models.length ? ` · ${session.models.join(', ')}` : ''
            }</span
          >
        </div>`;
      })}
    </div>`;
  }

  /**
   * One hairline row instead of five cards: what ran, how long, on which
   * model, what it cost and where to find the session. Values are the
   * loudest thing in the row; the labels stay in the meta register.
   */
  /** The short reference a person quotes, with the whole id to copy. */
  private renderExecutionStripItem(execution: FlowExecution): unknown {
    return html`<div class="strip-item">
      <span class="strip-label">Execution</span>
      <span class="strip-value">
        <code class="strip-code" title=${execution.id}
          >${shortenIdentifier(execution.id)}</code
        >
        <sl-copy-button value=${execution.id} copy-label="Copy execution id"
          ><sl-icon
            slot="copy-icon"
            name="copy"
            label="Copy execution id"
          ></sl-icon
        ></sl-copy-button>
      </span>
    </div>`;
  }

  /**
   * What this run was asked for and how it was routed, above its timeline.
   * The closed details below then leave the two facts out.
   */
  private renderRunReference(execution: FlowExecution): unknown {
    return html`<div class="run-reference" data-testid="run-reference">
      ${this.renderEffortSentStripItem(execution)}
      ${this.renderExecutionStripItem(execution)}
      <execution-routing-receipt
        .executionId=${execution.id}
      ></execution-routing-receipt>
    </div>`;
  }

  private renderSummaryStrip(execution: FlowExecution, above = false) {
    const toolEntries = this.getToolActivityEntries();
    const failures = toolEntries.filter(
      (entry) =>
        entry.status === 'error' ||
        entry.status === 'failed' ||
        entry.status === 'refused'
    );
    const firstFailure = failures[failures.length - 1];
    const toolCount = this.getTotalToolCallCount();
    const sessionReference = execution.agent_session_reference;

    // Host CLI runs bill the runner user's own subscription. The server sets
    // gateway_metered=false on those completions; there is no gateway spend
    // to estimate, so say so instead of printing a dash or $0.
    const hostMetering = hostExecMetering(execution.result);
    const partial = execution.cost_is_partial || this.metricsPartial;
    const costText = hostMetering
      ? html`<sl-badge
          variant="neutral"
          pill
          data-testid="strip-not-metered"
          title=${hostMetering.title}
          >${hostExecCostLabel(
            execution.result,
            this.currentHostSessions()?.premium_requests
          )}</sl-badge
        >`
      : this.hasPricing
        ? this.budgetUsed === 0 &&
          !partial &&
          (execution.cost_priced_at || this.measuredZero)
          ? '$0.00'
          : formatEstimatedCost(this.budgetUsed) + (partial ? ' (partial)' : '')
        : this.totalTokens > 0
          ? 'Not priced'
          : '-';

    const limits = this.executionLimits;
    const tokenLimit = limits?.max_total_tokens;
    const usdLimit = limits?.max_usd;
    const tokenCeiling =
      tokenLimit !== undefined
        ? html`<span class="strip-note">
            / ${formatTokenCount(tokenLimit)}</span
          >`
        : '';
    const costCeiling =
      usdLimit !== undefined
        ? html`<span class="strip-note">
            / ${formatEstimatedCost(usdLimit)}</span
          >`
        : '';

    const verdict = execution.result?.verdict;
    const pull = execution.pull_request;
    const assessment = verdictChip(pull?.purpose_verdict);
    const findingsLabel = findingsSummaryLabel(
      execution.result?.findings_summary
    );
    return html`
      <div class="summary-strip" data-testid="summary-strip">
        ${
          pull
            ? html`<div class="strip-item" data-testid="strip-pull-request">
                <span class="strip-label">Pull request</span>
                <span class="strip-value">
                  ${isSafeSubjectUrl(pull.url) ? html`<a href=${pull.url} target="_blank" rel="noopener noreferrer">Open PR<sl-icon name="box-arrow-up-right" label="Opens in a new tab"></sl-icon></a>` : 'PR'}
                  <sl-badge
                    class="chip"
                    pill
                    variant=${pull.state === 'merged' ? 'success' : 'neutral'}
                    data-testid="pr-state"
                    >${pull.state ?? 'State unknown'}</sl-badge
                  >
                  <sl-badge
                    class="chip"
                    pill
                    variant=${assessment.variant}
                    title=${assessment.title}
                    data-testid="pr-verdict"
                    >${assessment.label}</sl-badge
                  >
                </span>
              </div>`
            : nothing
        }
        ${
          verdict || findingsLabel
            ? html`<div class="strip-item" data-testid="strip-verdict">
                <span class="strip-label">Verdict</span>
                <span class="strip-value">
                  ${
                    verdict
                      ? html`<sl-badge pill variant="neutral"
                          >${verdict}</sl-badge
                        >`
                      : ''
                  }
                  ${
                    findingsLabel
                      ? html`<button
                          type="button"
                          class="strip-link"
                          data-testid="strip-findings"
                          @click=${() => this.openReportTab()}
                        >
                          ${findingsLabel}
                        </button>`
                      : ''
                  }
                </span>
              </div>`
            : ''
        }
        <div class="strip-item">
          <span class="strip-label">Started</span>
          <span
            class="strip-value"
            data-testid="strip-started"
            title=${formatUTCDateTime(execution.start_time)}
            >${formatRelativeTime(execution.start_time, this.durationNow)}</span
          >
        </div>
        <div class="strip-item">
          <span class="strip-label">Duration</span>
          <span class="strip-value" data-testid="strip-duration"
            >${this.renderDurationText()}</span
          >
        </div>
        <div class="strip-item">
          <span class="strip-label">Ran on</span>
          <span class="strip-value" data-testid="strip-runner"
            >${renderExecutionRunner(execution.runner)}</span
          >
        </div>
        ${
          /* Only failed runs carry a category, and only from servers that
             derive it. The strip stays the same shape without it. */
          execution.failure_category
            ? html`<div class="strip-item">
                <span class="strip-label">Failure</span>
                <span class="strip-value" data-testid="strip-failure-category"
                  >${renderFailureCategoryChip(runCause(execution), {
                    retryDoubtful: this.hasClientErrorGatewayEvent(),
                  })}</span
                >
              </div>`
            : ''
        }
        <div class="strip-item">
          <span class="strip-label">Model</span>
          <span class="strip-value" data-testid="strip-model"
            >${renderExecutionModel(this.getExecutionModelSource(execution))}</span
          >
        </div>
        ${above ? '' : this.renderEffortSentStripItem(execution)}
        ${this.renderFallbackStripItem(execution)}
        ${this.renderUpstreamStripItem(execution)}
        ${
          this.showCost
            ? html`<div class="strip-item">
                  <span class="strip-label">Tokens</span>
                  <!-- Compact at console scale: "1.4M" is the figure to compare,
               and the exact count stays in the title. When the run has an
               attributable split, state input and output separately and say
               how much of the input the cache served. -->
                  <span
                    class="strip-value"
                    data-testid="strip-tokens"
                    title=${
                      this.hasTokenSplit()
                        ? tokenFiguresTitle(this.tokenUsage)
                        : this.totalTokens > 0
                          ? `${this.totalTokens.toLocaleString()} tokens`
                          : 'No token usage recorded for this run'
                    }
                    >${
                      this.hasTokenSplit()
                        ? html`<token-figures
                            expanded
                            data-testid="strip-token-figures"
                            .usage=${this.tokenUsage}
                          ></token-figures>`
                        : this.totalTokens > 0
                          ? formatTokenCount(this.totalTokens)
                          : // The same absence the token figures component prints,
                            // drawn the same way on the same page.
                            '-'
                    }${tokenCeiling}</span
                  >
                </div>
                <div class="strip-item">
                  <span class="strip-label">$ est.</span>
                  <span
                    class="strip-value"
                    data-testid="strip-cost"
                    title=${
                      'Estimated model cost from usage records. Hosted credit spend can differ because it uses the hosted tariff and includes charged retries.' +
                      (execution.cost_priced_at
                        ? ` Priced at ${parseUTCDate(execution.cost_priced_at).toLocaleString()}`
                        : '')
                    }
                    >${costText}${costCeiling}${this.renderRepricedNote(
                      execution
                    )}</span
                  >
                </div>`
            : nothing
        }
        <div class="strip-item">
          <span class="strip-label">Tool calls</span>
          <span class="strip-value" data-testid="strip-tools">
            ${toolCount.toLocaleString()}${
              firstFailure
                ? html`<button
                    type="button"
                    class="strip-link failure-link"
                    @click=${() => this.revealFailure(firstFailure.key)}
                  >
                    First failed tool · ${firstFailure.toolName}
                    (${failures.length} failed)
                  </button>`
                : ''
            }
          </span>
        </div>
        <div class="strip-item">
          <span class="strip-label">Agent</span>
          <span
            class="strip-value"
            data-testid="strip-agent"
            title=${execution.agent_type || ''}
            >${execution.agent_type ? flowRuntimeLabel(execution.agent_type) : '-'}</span
          >
        </div>
        <div class="strip-item">
          <span class="strip-label">Session</span>
          <span class="strip-value">
            ${
              sessionReference
                ? html`<span title=${sessionReference}
                    >${shortenIdentifier(sessionReference)}</span
                  >`
                : '-'
            }
          </span>
        </div>
        ${above ? '' : this.renderExecutionStripItem(execution)}
      </div>
    `;
  }

  /**
   * Review/CI repair label: not a delegation child. Link the publishing
   * execution and state the chain total when the server rolled one up.
   */
  private renderResumeLine(
    execution: FlowExecution,
    options: { asDescriptionSlot?: boolean } = {}
  ) {
    const resumeOf = execution.resume_of;
    const totals = this.showCost ? execution.resume_totals : null;
    if (!resumeOf && !totals) return '';
    const chain = totals
      ? html`${
          Number.isFinite(totals.total_tokens)
            ? html` · ${formatTokenCount(totals.total_tokens)}`
            : nothing
        }${
          this.showCost
            ? html` · ${formatEstimatedCost(totals.estimated_cost)}`
            : nothing
        }`
      : nothing;
    const href = resumeOf
      ? router.urlForPath(consoleHref(`/console/flows/executions/${resumeOf}`))
      : '';
    const body = resumeOf
      ? html`Continuation of original execution
          <a href=${href} data-testid="resume-of-link"
            >${resumeOf.slice(0, 8)}</a
          >${chain}`
      : html`Chain total${chain}`;
    return html`<div
      class="resume-line"
      data-testid="resume-line"
      slot=${options.asDescriptionSlot ? 'description' : nothing}
    >
      ${body}
    </div>`;
  }

  private renderContinuationNavigation(execution: FlowExecution) {
    const navigation = execution.continuation_navigation;
    if (!navigation) return nothing;
    const followUps = navigation.follow_ups || [];
    const externalLink = (url: string | null | undefined, label: string) =>
      url && /^https?:\/\//i.test(url)
        ? html`<sl-button
            size="small"
            variant="text"
            href=${url}
            target="_blank"
            rel="noopener noreferrer"
            >${label}<sl-icon slot="suffix" name="box-arrow-up-right"></sl-icon
          ></sl-button>`
        : nothing;
    if (!followUps.length && !navigation.issue_url && !navigation.pr_url)
      return nothing;
    return html`<section
      class="continuation-navigation ${followUps.length ? 'has-follow-ups' : ''}"
      data-testid="continuation-navigation"
      aria-label="Issue and pull request follow-up"
    >
      <div>
        ${externalLink(navigation.issue_url, 'Issue')}
        ${externalLink(navigation.pr_url, 'Pull request')}
      </div>
      ${
        followUps.length
          ? html`<sl-details
              summary="Follow-up executions (${followUps.length})"
            >
              <ul>
                ${followUps.map(
                  (followUp, index) =>
                    html`<li>
                      ${
                        followUp.id === execution.id
                          ? html`<strong
                              >Continuation ${index + 1} (this
                              execution)</strong
                            >`
                          : html`<a
                              href=${router.urlForPath(
                                consoleHref(
                                  `/console/flows/executions/${followUp.id}`
                                )
                              )}
                              >Continuation ${index + 1}</a
                            >`
                      }
                      · ${executionStatusLabel(followUp.status)} ·
                      ${formatUTCDateTime(followUp.start_time)}
                    </li>`
                )}
              </ul>
              ${
                navigation.follow_ups_truncated
                  ? html`<p>
                      Showing the first 100 continuations.
                      <a
                        href=${consoleHref(`/console/flows/executions?flow_id=${encodeURIComponent(execution.flow_id)}`)}
                        >View all executions for this flow</a
                      >.
                    </p>`
                  : nothing
              }
            </sl-details>`
          : nothing
      }
    </section>`;
  }

  /** What a run that ends in a pull request delivered, not a review. */
  private publishedResult(execution: FlowExecution): TemplateResult | null {
    const { published_prs: listed, pr_url: bound } = execution.result ?? {};
    const value = (Array.isArray(listed) && listed[0]?.url) || bound;
    let url: URL;
    try {
      url = new URL(value);
    } catch {
      return null;
    }
    if (!['http:', 'https:'].includes(url.protocol)) return null;
    const [, kind, number] =
      /\/(pull|pulls|pull-requests|pullrequest|merge_requests)\/(\d+)/.exec(
        url.pathname
      ) ?? [];
    const label =
      kind === 'merge_requests'
        ? `merge request !${number}`
        : `pull request${number ? ` #${number}` : ''}`;
    return html`Published
      <a href=${url.href} target="_blank" rel="noopener noreferrer">${label}</a
      >.`;
  }

  private renderPublishedPrs(execution: FlowExecution) {
    const raw = execution.result?.published_prs;
    if (!Array.isArray(raw) || raw.length === 0) return nothing;
    const seen = new Set<string>();
    const publications = raw.filter(
      (
        item
      ): item is {
        url: string;
        branch?: string;
        provider?: string;
        repository?: string;
      } => {
        if (!item || typeof item.url !== 'string') return false;
        try {
          if (!['http:', 'https:'].includes(new URL(item.url).protocol))
            return false;
        } catch {
          return false;
        }
        const key = item.url.replace(/\/$/, '');
        if (seen.has(key)) return false;
        seen.add(key);
        return true;
      }
    );
    if (!publications.length) return nothing;
    return html`<section
      class="published-prs"
      data-testid="published-prs"
      aria-label="Published pull requests"
    >
      <strong>Published pull requests</strong>
      <ul>
        ${publications.map((item) => {
          const url = new URL(item.url);
          const path = url.pathname.replace(/^\//, '');
          const separator = [
            '/-/merge_requests/',
            '/merge_requests/',
            '/pull/',
            '/pull-requests/',
          ].find((part) => path.includes(part));
          const repository =
            item.repository || (separator ? path.split(separator, 1)[0] : path);
          return html`<li>
            <a href=${item.url} target="_blank" rel="noopener noreferrer"
              >${repository || url.host} ·
              ${item.provider === 'gitlab' ? 'MR' : 'PR'}</a
            >
            ${item.branch ? html`<code>${item.branch}</code>` : nothing}
          </li>`;
        })}
      </ul>
      ${
        execution.result?.published_prs_truncated
          ? html`<p>
              Additional published pull requests were omitted from this list.
            </p>`
          : nothing
      }
    </section>`;
  }

  /**
   * The run's actions, from the one registry the executions list reads
   * (`src/actions/flow-execution-actions.ts`). The page used to spell out its
   * own Cancel and Retry with its own copy of the retry predicate, and its
   * own labels ("Retry" against the list's "Retry run").
   *
   * `resource-actions` folds what does not fit into its own overflow menu, so
   * the phone-only duplicates of View flow and Open session are gone; the
   * kebab beside it carries the two copy commands, which are about the page
   * rather than about the run.
   */
  private renderHeaderActions(
    execution: FlowExecution,
    runCase: { canRetry: boolean; canStop: boolean } | null = null
  ) {
    const sessionReference = execution.agent_session_reference;
    return html`
      <div slot="main-column" class="header-actions">
        <resource-actions
          .actions=${actionsFor('flow-execution', execution, {
            includeViewFlow: true,
            canExecute: this.retryAllowed(),
            missingFlow: this.flow?.id !== execution.flow_id,
            readOnlyReview:
              this.flow?.git_clone_config?.publication_mode === 'read_only',
            busy:
              this.isRetrying || this.recovery !== 'idle' || this.repairOpen,
            onCancel: () => {
              if (this.execution === execution) void this.stopExecution();
            },
            onRetry: () => {
              if (this.execution === execution) void this.retryExecution();
            },
          }).filter(
            (action) =>
              (action.id !== 'open-session' || this.canViewSessions) &&
              // The case reads execute rights from the server: a person who
              // may only read the run is not offered Run again.
              (action.id !== 'cancel' || !runCase || runCase.canStop) &&
              (action.id !== 'retry' ||
                (this.recovery !== 'unverified' &&
                  !this.renewedRun?.sent &&
                  !this.flow?.retired_at &&
                  (!isManualRepair(execution) ||
                    this.flow?.is_enabled !== false) &&
                  (!runCase || runCase.canRetry)))
          )}
        ></resource-actions>
        ${
          // The run case renders recovery itself, with its own guard.
          !runCase &&
          this.recovery !== 'unverified' &&
          this.canRecoverReview(execution)
            ? this.renderRecoveryButton(execution)
            : nothing
        }
        <sl-dropdown hoist>
          <sl-icon-button
            slot="trigger"
            name="three-dots-vertical"
            label="More actions"
          ></sl-icon-button>
          <sl-menu>
            <sl-menu-item
              @click=${() =>
                this.copyToClipboard(execution.id, 'Execution id copied')}
            >
              Copy execution id
            </sl-menu-item>
            <sl-menu-item
              ?disabled=${!sessionReference}
              @click=${() =>
                sessionReference &&
                this.copyToClipboard(sessionReference, 'Session id copied')}
            >
              Copy session id
            </sl-menu-item>
          </sl-menu>
        </sl-dropdown>
      </div>
    `;
  }

  private async copyToClipboard(value: string, message: string) {
    try {
      await navigator.clipboard.writeText(value);
      this.dispatchEvent(
        new CustomEvent('show-toast', {
          bubbles: true,
          composed: true,
          detail: { message },
        })
      );
    } catch (error) {
      console.error('Failed to copy to clipboard:', error);
    }
  }

  /** Open in window beside a linked session, in the new console only. */
  private sessionWindowLink(id: string, name: string) {
    const frame = currentConsoleSession();
    if (!frame?.enabled) return nothing;
    return html` <a
      class="strip-link"
      data-session-window
      href=${sessionHref(id, null, true)}
      aria-label=${'Open session ' + shortenIdentifier(name) + ' in window'}
      title="Open in window"
      @click=${(event: MouseEvent) =>
        openSessionWindow(event, frame.cache.scope.account, id)}
      ><sl-icon name="window-plus" aria-hidden="true"></sl-icon
    ></a>`;
  }

  private codeTimeline(execution: FlowExecution) {
    const revision = execution.trigger_event_details?._code_flow_revision;
    if (!Number.isSafeInteger(revision) || revision <= 0) return nothing;
    return html`<sl-button
      size="small"
      slot="main-column"
      href=${'/console/code-executions/' + encodeURIComponent(execution.id)}
      >Review Code Mode calls</sl-button
    >`;
  }

  render() {
    if (
      isNewConsole() &&
      (!this.executionId ||
        this.isLoading ||
        this.loadingError ||
        !this.execution ||
        (!this.runCaseError &&
          this.runCase?.id.toLowerCase() !== this.execution.id.toLowerCase()))
    ) {
      const missing =
        !this.isLoading &&
        !!this.executionId &&
        (!this.execution || !!this.loadingError);
      const hidden =
        missing &&
        !this.execution &&
        /not found|403|404|access/i.test(this.loadingError || 'not found');
      return html`<work-case
        kind="run"
        crumb="Runs"
        crumbHref=${consoleHref('/console/runs')}
        ?loading=${!missing}
        noAccess=${hidden ? 'This run or its related calls are outside your access.' : ''}
        error=${missing && !hidden ? this.loadingError || 'Could not load run evidence.' : ''}
        .retry=${() => void this.fetchExecution()}
      ></work-case>`;
    }
    // Waiting for router to set executionId
    if (!this.executionId) {
      return html`
        <view-header
          headerText=${isNewConsole() ? 'Run' : 'Flow execution'}
          width="wide"
        ></view-header>
        <div class="page-loading">
          <sl-spinner style="font-size: 3rem;"></sl-spinner>
          <p>Loading…</p>
        </div>
      `;
    }

    if (this.isLoading) {
      return html`
        <view-header
          headerText=${isNewConsole() ? 'Run' : 'Flow execution'}
          width="wide"
        ></view-header>
        <div class="page-loading">
          <sl-spinner style="font-size: 3rem;"></sl-spinner>
          <p>Loading execution details…</p>
        </div>
      `;
    }

    if (this.loadingError || !this.execution) {
      return html`
        <view-header
          headerText=${isNewConsole() ? 'Run' : 'Flow execution'}
          width="wide"
        >
          <div slot="top" class="back-row">
            <sl-button
              variant="text"
              size="small"
              href=${consoleHref('/console/flows/executions')}
            >
              <sl-icon slot="prefix" name="arrow-left"></sl-icon> All executions
            </sl-button>
          </div>
        </view-header>
        <div class="column-layout wide">
          <div class="main-column">
            <sl-alert variant="danger" open>
              <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
              <strong>Could not load this execution</strong><br />
              ${this.loadingError || 'Execution not found'}
            </sl-alert>
          </div>
        </div>
      `;
    }

    const execution = this.execution;
    const running = this.isExecutionRunning();
    const statusVariant = executionStatusVariant(execution.status);
    const errorLine = this.errorLineText(execution);
    const stopLine = automaticStopReason(execution);
    if (isNewConsole())
      return this.renderRunCase(execution, running, errorLine, stopLine);

    return html`
      <view-header
        headerText=${this.flow?.name || execution.flow_name || (isNewConsole() ? 'Run' : 'Flow execution')}
        width="wide"
      >
        <div slot="top" class="back-row">
          <sl-button
            variant="text"
            size="small"
            href=${consoleHref('/console/flows/executions')}
          >
            <sl-icon slot="prefix" name="arrow-left"></sl-icon> All executions
          </sl-button>
        </div>
        <div slot="title-prefix" class="status-pill">
          ${
            execution.resume_of
              ? html`<sl-badge class="chip" variant="neutral" pill
                  >Continuation</sl-badge
                >`
              : nothing
          }
          ${running ? html`<span class="status-dot"></span>` : ''}
          <sl-badge
            class="chip ${statusVariant === 'danger' ? 'solid' : ''}"
            pill
            variant=${statusVariant}
            >${executionStatusLabel(execution.status)}</sl-badge
          >
        </div>
        <!-- The title is the flow name, which every run of it shares. What
             this particular run was about goes directly under it, linked to
             the pull request or issue it came from. -->
        ${
          !isSubjectFallback(execution)
            ? html`<div slot="description" class="execution-subject-line">
                ${renderExecutionSubject(execution)}
                ${this.renderResumeLine(execution)}
              </div>`
            : this.renderResumeLine(execution, { asDescriptionSlot: true })
        }
        ${
          this.missingTrigger(execution) ||
          this.trail?.links.some((link) => link.direction === 'parent')
            ? html`<div slot="description">
                ${startedBy(this.trail)}
                ${this.missingTrigger(execution) ? 'Trigger unavailable' : nothing}
              </div>`
            : nothing
        }
        ${this.codeTimeline(execution)}
        ${execution.trigger_event_details?._conversation_id ? html`<sl-button slot="main-column" href=${`/console/flow-conversations/${execution.trigger_event_details._conversation_id}/talk`}>Open conversation</sl-button>` : nothing}
        ${this.renderHeaderActions(execution)}
      </view-header>
      <div class="column-layout wide">
        <div class="main-column">
          ${this.renderRecoveryNotice()} ${this.renderSummaryStrip(execution)}
          <!-- Why the run is waiting, failed or stopped comes first: it is
               the first question a reader of this page has. -->
          ${this.renderWaitingLine(execution)}
          <!-- #1692: the error (or stop) line and the issue/PR links share
               one row, so the timeline starts within the first screenful. -->
          <div class="status-row">
            ${
              errorLine
                ? html`<div class="error-block-line">
                    <div
                      class="error-line"
                      role="alert"
                      data-testid="error-line"
                      title=${execution.error_message || ''}
                    >
                      <sl-icon name="exclamation-triangle"></sl-icon>
                      <span class="error-text">${errorLine}</span>
                    </div>
                    ${
                      execution.error_message
                        ? html`<sl-button
                            variant="text"
                            size="small"
                            class="show-full-error"
                            data-testid="show-full-error"
                            @click=${this.showFullError}
                            >${this.incompleteReviewText(execution) ? 'Read incomplete review' : 'Show full error'}</sl-button
                          >`
                        : nothing
                    }
                    ${this.renderCheckSetup(execution)}
                  </div>`
                : ''
            }
            ${
              stopLine
                ? html`<div
                    class="stop-line"
                    role="status"
                    data-testid="stop-line"
                  >
                    <sl-icon name="stop-circle"></sl-icon>
                    <span>${stopLine}</span>
                  </div>`
                : ''
            }
            ${this.renderContinuationNavigation(execution)}
            <!-- #1692: the PR follow-up action rides the status row instead
                 of taking its own block above the tabs. -->
            <preloop-execution-continuation
              .execution=${execution}
            ></preloop-execution-continuation>
          </div>
          <execution-routing-receipt
            .executionId=${execution.id}
          ></execution-routing-receipt>
          ${this.renderInvestigation(execution.id)}
          ${this.renderPublishedPrs(execution)} ${this.renderHostSessions()}
          <!-- What this run delegated, and what that cost. Renders nothing
               for the overwhelming majority of runs, which delegate
               nothing. -->
          <preloop-execution-tree
            .compact=${!!this.trail}
            .flowId=${execution.flow_id}
            .usageRevision=${this.usageRevision}
            .measuredZeroTokens=${this.measuredZero ? this.totalTokens : undefined}
            .hideCost=${!this.showCost}
            execution-id=${execution.id}
            @execution-cost-withheld=${this.onTreeRestriction}
          ></preloop-execution-tree>
          ${this.renderOperatorNotes(execution)}
          ${
            execution.refinalization
              ? html`<execution-refinalize
                  .executionId=${execution.id}
                  .mark=${execution.refinalization}
                ></execution-refinalize>`
              : nothing
          }
          ${this.renderPrecheckPanel(execution)}
          <sl-tab-group
            no-scroll-controls
            class="execution-tabs"
            @sl-tab-show=${this.handleTabShow}
          >
            <sl-tab
              slot="nav"
              panel="timeline"
              ?active=${this.activeTab === 'timeline'}
              >Timeline</sl-tab
            >
            <sl-tab
              slot="nav"
              panel="output"
              ?active=${this.activeTab === 'output'}
              >Output</sl-tab
            >
            ${
              this.showReportTab()
                ? html`<sl-tab
                    slot="nav"
                    panel="report"
                    data-testid="report-tab"
                    ?active=${this.activeTab === 'report'}
                    >Report</sl-tab
                  >`
                : ''
            }
            <sl-tab
              slot="nav"
              panel="transcript"
              ?active=${this.activeTab === 'transcript'}
              >Transcript</sl-tab
            >
            <sl-tab slot="nav" panel="logs" ?active=${this.activeTab === 'logs'}
              >Logs</sl-tab
            >
            <sl-tab
              slot="nav"
              panel="input"
              ?active=${this.activeTab === 'input'}
              >Input</sl-tab
            >

            <sl-tab-panel
              name="timeline"
              ?active=${this.activeTab === 'timeline'}
              >${this.renderTimelinePanel(running)}</sl-tab-panel
            >
            <sl-tab-panel name="output" ?active=${this.activeTab === 'output'}
              >${this.renderOutputPanel(execution)}</sl-tab-panel
            >
            ${
              this.showReportTab()
                ? html`<sl-tab-panel
                    name="report"
                    ?active=${this.activeTab === 'report'}
                  >
                    <execution-report-panel
                      execution-id=${execution.id}
                      .result=${execution.result || null}
                      .evidence=${this.evidenceStatus}
                      .subjectUrl=${executionSubjectUrl(execution)}
                    ></execution-report-panel>
                  </sl-tab-panel>`
                : ''
            }
            <sl-tab-panel
              name="transcript"
              ?active=${this.activeTab === 'transcript'}
              >${this.renderTranscriptPanel(running)}</sl-tab-panel
            >
            <sl-tab-panel name="logs" ?active=${this.activeTab === 'logs'}
              >${this.renderLogsPanel(running)}</sl-tab-panel
            >
            <sl-tab-panel name="input" ?active=${this.activeTab === 'input'}
              >${this.renderInputPanel(execution)}</sl-tab-panel
            >
          </sl-tab-group>
          <!-- Compliance records matter for audits, not for reading a run,
               so they sit after the tabs. -->
          <execution-records-card
            class="records-after-tabs"
            execution-id=${execution.id}
            run-status=${execution.status || ''}
          ></execution-records-card>
        </div>
      </div>
    `;
  }

  /** New console: read the run case beside the run; reuse a cached answer. */
  private loadRunCase(force = false): void {
    const execution = this.execution;
    if (
      !isNewConsole() ||
      !execution ||
      execution.id.toLowerCase() !== this.executionId?.toLowerCase()
    )
      return;
    const key = `${execution.id}:${execution.status}:${execution.tool_calls_count ?? 0}:${isManualRepair(execution)}`;
    if (!force && key === this.runCaseKey) return;
    if (this.runCaseKey && key !== this.runCaseKey) {
      invalidateCase('run');
      this.runCase = null;
      this.repairOpen = false;
    }
    this.pullCost = undefined;
    this.runCaseKey = key;
    this.runCaseLoading = true;
    this.runCaseError = false;
    this.runCaseAbort?.abort();
    const controller = (this.runCaseAbort = new AbortController());
    const id = this.executionId;
    let read: ReturnType<typeof readRunCase>;
    try {
      read = readRunCase(id, controller.signal);
    } catch {
      this.runCaseLoading = false;
      this.runCaseError = true;
      return;
    }
    const current = () =>
      !controller.signal.aborted &&
      this.isConnected &&
      this.executionId === id &&
      this.execution?.id === execution.id &&
      this.execution.flow_id === execution.flow_id &&
      this.execution.status === execution.status;
    const matches = (value: RunCase) =>
      value.id.toLowerCase() === id.toLowerCase() &&
      value.flow_id === execution.flow_id &&
      value.status === execution.status;
    if (!force && read.hit && matches(read.hit.value))
      this.runCase = read.hit.value;
    read.refresh.then(
      async (value) => {
        if (!current()) return;
        this.runCaseLoading = false;
        if (!matches(value)) {
          this.runCase = null;
          this.runCaseError = true;
          invalidateCase('run');
          return;
        }
        if (value.cost === null && this.canViewCost && this.execution)
          this.withholdUsage();
        this.runCase = value;
        if (value.cost) void this.loadPull(id, controller.signal);
        this.runCaseError = false;
        const url = new URL(location.href);
        if (url.searchParams.get('step') !== 'repair') return;
        // The case and flow load independently. A tracker callback needs
        // both the fresh case decision and the flow's publication mode.
        await this.flowRead;
        if (
          current() &&
          location.href === url.href &&
          this.runCase === value &&
          this.execution &&
          this.canGuideRepair(this.execution)
        ) {
          const tracker = url.searchParams.get('trackerId');
          const project = url.searchParams.get('project');
          const original = execution.trigger_event_details;
          this.trackerReturn =
            tracker &&
            (tracker !== original?.tracker_id ||
              (project && project !== original?.project_id))
              ? 'The returned tracker or repository differs. Recheck uses only the original destination.'
              : tracker
                ? 'Tracker updated. Recheck before retrying.'
                : 'No tracker change confirmed. Recheck before retrying.';
          this.repairOpen = true;
          for (const field of ['step', 'trackerId', 'project'])
            url.searchParams.delete(field);
          history.replaceState(history.state, '', url);
        }
      },
      (error: unknown) => {
        if (!current()) return;
        this.runCaseLoading = false;
        this.runCaseError = true;
        if (
          error instanceof CaseReadError &&
          [401, 403, 404].includes(error.status)
        ) {
          this.runCase = null;
          this.withdrawAccess();
        } else if (this.runCase) {
          // A failed refresh must not restore an old decision on Retry.
          this.runCase = {
            ...this.runCase,
            evidence: [],
            links: this.runCase.links.filter(
              (link) => link.kind !== 'approval'
            ),
          };
        }
        invalidateCase('run');
      }
    );
  }

  private timelineHasEvents(): boolean {
    return (
      this.logs.length > 0 ||
      this.gatewayEvents.length > 0 ||
      this.isLoadingLogs
    );
  }

  private selectCaseTab(name: string): void {
    this.handleTabShow(new CustomEvent('case-tab', { detail: { name } }));
  }

  private runCaseChip(status: string): { label: string; tone: ChipTone } {
    const variant = executionStatusVariant(status);
    const tone: ChipTone =
      variant === 'danger'
        ? 'bad'
        : variant === 'success'
          ? 'ok'
          : variant === 'warning'
            ? 'warn'
            : '';
    return { label: executionStatusLabel(status), tone };
  }

  /** Both the case link and the decision must belong to this read. */
  private runApprovals(data: RunCase | null): LinkedApproval[] {
    if (!this.canViewApprovals || this.runCaseError || !data?.evidence)
      return [];
    return data.evidence.flatMap((item) => {
      const link = data.links.find(
        (candidate) =>
          candidate.kind === 'approval' &&
          candidate.id === item.approval_id &&
          candidate.href ===
            '/console/approvals/' + encodeURIComponent(item.approval_id)
      );
      return link ? [{ ...item, link }] : [];
    });
  }

  /** Keep a call's decision, enforcement and actual result independent. */
  private approvalSteps(items: LinkedApproval[]): CaseStep[] {
    if (!items.length) return [];
    const rules: Record<string, string> = {
      matched: 'Access rule matched. Approval required.',
      default: 'The default required approval.',
      hook: 'The permission hook requested approval.',
      error: 'Rule evaluation failed. Approval requested.',
    };
    const enforcement = {
      allowed: 'Hook allowed the call',
      denied: 'Hook denied the call',
      timed_out: 'Permission check timed out',
      held: 'Call held for approval',
    };
    const outcomes = {
      succeeded: 'Call succeeded',
      failed: 'Call failed',
      refused: 'Call refused',
      cancelled: 'Call cancelled',
    };
    const ruled = items.filter((item) => rules[item.rule]);
    const steps: CaseStep[] = [
      {
        id: 'rules',
        label: 'Rules evaluated',
        body: html`${ruled.map(
          (item) =>
            html`<div class="run-check">
              <b>${item.tool_name}</b> · ${rules[item.rule]}
              <div class="meta">
                ${[
                  formatLocalTime(item.called_at),
                  item.source === 'decision'
                    ? 'Decision snapshot'
                    : item.source === 'request'
                      ? 'Request snapshot'
                      : null,
                  ruled.length === 1 ? 'Recent linked calls only' : null,
                ]
                  .filter(Boolean)
                  .join(' · ')}
              </div>
            </div>`
        )}
        ${ruled.length > 1 ? html`<div class="meta">Recent linked calls only</div>` : nothing}`,
      },
      {
        id: 'approval',
        label: 'Approval',
        body: html`${repeat(
          items,
          (item) => item.approval_id,
          (item) =>
            html`<div class="run-check">
              <a
                href=${consoleHref(item.link.href)}
                aria-label=${item.link.label + ' · ' + formatLocalTime(item.called_at)}
                >${item.tool_name}</a
              >
              · ${approvalResult(item)}
              <div class="meta">
                ${[
                  items.length > 1 ? formatLocalTime(item.called_at) : null,
                  item.outcome
                    ? outcomes[item.outcome]
                    : 'Call outcome unavailable',
                  item.enforcement
                    ? enforcement[item.enforcement]
                    : 'Enforcement unavailable',
                ]
                  .filter(Boolean)
                  .join(' · ')}
              </div>
            </div>`
        )}`,
      },
    ];
    // A step with nothing on record says nothing, so it is left out.
    return steps.filter((step) => step.id !== 'rules' || ruled.length);
  }

  /**
   * Only the detail projection identifies a visible publishing run. Its
   * combined usage already includes this run, independently of retries.
   */
  private caseContinuation(
    execution: FlowExecution,
    data: RunCase | null
  ): TemplateResult | typeof nothing {
    const origin = execution.resume_of;
    const publisher = execution.continuation_navigation?.original_execution_id;
    if (origin != null) {
      if (
        typeof origin !== 'string' ||
        !isUuid(origin) ||
        origin !== origin.trim() ||
        origin.toLowerCase() === execution.id.toLowerCase() ||
        (publisher != null && publisher !== origin)
      )
        return nothing;
    } else if (publisher !== execution.id) return nothing;

    const totals = this.showCost && data?.cost ? execution.resume_totals : null;
    if (!origin && !totals) return nothing;
    // The aggregate has no measured-zero flag and can include unmetered runs.
    const tokens = totals?.total_tokens;
    const price = totals?.estimated_cost;
    const partial = execution.cost_is_partial || data?.cost?.partial;
    return html`${
      origin
        ? html`<div class="run-check">
            Continuation of
            <a
              data-testid="resume-of-link"
              href=${router.urlForPath(consoleHref(`/console/flows/executions/${origin}`))}
              >original run ${origin.slice(0, 8)}</a
            >
          </div>`
        : nothing
    }${
      totals
        ? html`<div class="meta">
            Combined usage ·
            ${
              tokens != null && Number.isSafeInteger(tokens) && tokens > 0
                ? `${formatTokenCount(tokens)} tokens`
                : 'Tokens unavailable'
            }
            ·
            ${
              price != null && Number.isFinite(price) && price > 0
                ? `est. ${formatEstimatedCost(price)}${partial ? ' (partial)' : ''}`
                : 'Cost unavailable'
            }
          </div>`
        : nothing
    }`;
  }

  private triggerLabel(execution: FlowExecution): string {
    if (this.missingTrigger(execution)) return 'Trigger unavailable';
    const details = execution.trigger_event_details;
    const source = details?.source;
    const type = details?.type;
    const subject = isSubjectFallback(execution)
      ? ''
      : executionSubjectText(execution).slice(0, 200);
    if (this.trail?.links.some((link) => link.direction === 'parent'))
      return subject;
    const known = new Map([
      ['github', 'GitHub'],
      ['gitlab', 'GitLab'],
      ['bitbucket', 'Bitbucket'],
      ['manual', 'Manual run'],
      ['schedule', 'Scheduled'],
      ['webhook', 'Webhook'],
    ]);
    const event =
      typeof type === 'string' && /^[a-zA-Z_.-]{1,60}$/.test(type)
        ? type.replace(/[._]/g, ' ')
        : '';
    return [known.get(source), subject || event].filter(Boolean).join(' · ');
  }

  private missingTrigger(execution: FlowExecution): boolean {
    return (
      isSubjectFallback(execution) &&
      (!execution.trigger_event_details?.source ||
        ['flow_execution', 'flow_delegation'].includes(
          execution.trigger_event_details.source
        )) &&
      !execution.trigger_event_details?.triggered_by &&
      !this.trail?.links.some((link) => link.direction === 'parent')
    );
  }

  private runCaseSteps(
    execution: FlowExecution,
    data: RunCase | null,
    approvals: LinkedApproval[],
    errorLine: string,
    stopLine: string | null
  ): CaseStep[] {
    const flowName = this.flow?.name || execution.flow_name || 'This flow';
    const stroke = html`<span class="case-stroke"></span>`;
    const retried = data?.attempts.find((item) => item.relation === 'retried');
    const parent = startedBy(this.trail);
    const triggered = html`${
      this.missingTrigger(execution)
        ? html`<span class="meta">Trigger unavailable</span>`
        : parent !== nothing && isSubjectFallback(execution)
          ? nothing
          : renderExecutionSubject(execution)
    }${parent}${this.caseContinuation(execution, data)}${
      retried &&
      !this.trail?.links.some(
        (link) => link.id === retried.id && link.direction === 'parent'
      )
        ? html`<div class="meta">
            Run again from
            <a href=${consoleHref(retried.href)}>an earlier attempt</a>.
          </div>`
        : nothing
    }`;
    const flowStep = html`<a href=${consoleHref(executionFlowUrl(execution))}
        >${flowName}</a
      >${
        execution.runner && execution.runner.kind !== 'unknown'
          ? html` · ${renderExecutionRunner(execution.runner)}`
          : nothing
      }`;
    const cost = this.showCost ? data?.cost : null;
    const tools = cost?.tool_calls ?? execution.tool_calls_count;
    const callFacts = [
      cost?.input_tokens != null
        ? `${formatTokenCount(cost.input_tokens)} tokens in`
        : null,
      cost?.output_tokens != null
        ? `${formatTokenCount(cost.output_tokens)} out`
        : null,
      tools ? `${tools} tool call${tools === 1 ? '' : 's'}` : null,
      cost?.api_requests
        ? `${cost.api_requests} model request${cost.api_requests === 1 ? '' : 's'}`
        : null,
    ].filter(Boolean);
    const noCalls =
      !!cost && !cost.api_requests && !tools && !cost.total_tokens;
    const calls = noCalls
      ? html`<span class="meta">No model or tool calls were recorded.</span>`
      : html`<b
            >${renderExecutionModel(this.getExecutionModelSource(execution))}</b
          >${callFacts.length ? html`<div class="meta">${callFacts.join(' · ')}</div>` : nothing}
          <sl-button
            variant="text"
            size="small"
            class="inspect"
            @click=${() => this.selectCaseTab('transcript')}
            >Inspect model reply</sl-button
          >`;
    const published = data?.publication_verified ? data.publications : [];
    const result =
      errorLine ||
      stopLine ||
      (published.length
        ? `The tracker confirmed ${published.length === 1 ? 'the review' : `${published.length} reviews`} on #${published[0]!.pull_request}.`
        : execution.status === 'SUCCEEDED'
          ? (this.publishedResult(execution) ??
            'Finished. Review delivery unconfirmed.')
          : this.isExecutionRunning()
            ? 'Still running.'
            : execution.status === 'FAILED'
              ? 'Cause unknown. Inspect the call.'
              : 'No result was reported.');
    const costText =
      !data || !cost
        ? stroke
        : !cost.metered
          ? 'Cost not metered.'
          : html`Est. ${casePrice(cost)} for this
              attempt${
                cost.partial
                  ? html` <span class="meta"
                      >(partial: ${cost.unpriced_requests} requests
                      unpriced)</span
                    >`
                  : nothing
              }
              · ${flowName}${data.owner ? ` · ${data.owner}` : ''} ·
              <a href=${consoleHref(cost.spend_href)}>Open Spend</a>`;
    return [
      { id: 'triggered', label: 'Triggered by', body: triggered },
      { id: 'flow', label: 'Flow', body: flowStep },
      ...this.approvalSteps(approvals),
      {
        id: 'calls',
        label: 'Calls',
        body: html`${calls}${this.renderInvestigation(execution.id)}`,
      },
      {
        id: 'result',
        label: 'Result',
        body: html`${result}
        ${this.renderCheckSetup(execution)}${this.renderRunOutcome(execution, errorLine)}`,
        tone: errorLine ? 'bad' : published.length ? 'ok' : undefined,
      },
      ...(this.showCost && (!data || cost)
        ? [
            {
              id: 'cost',
              label: 'Cost',
              body: html`${costText}${data ? this.pullLines() : nothing}`,
            },
          ]
        : []),
    ];
  }

  /** Hand only the selected object IDs and a local return address to consent. */
  private trackerRepairHref(execution: FlowExecution): string {
    const target = consoleHref('/console/trackers');
    const tracker = execution.trigger_event_details?.tracker_id;
    const project = execution.trigger_event_details?.project_id;
    if (!this.canEditTrackers || typeof tracker !== 'string' || !tracker)
      return target;
    const back = new URL(
      '/console/runs/' + encodeURIComponent(execution.id),
      location.origin
    );
    back.searchParams.set('step', 'repair');
    back.searchParams.set('tab', this.activeTab);
    const params = new URLSearchParams({ dialog: 'connect', edit: tracker });
    if (typeof project === 'string' && project) {
      params.set('project', project);
      back.searchParams.set('project', project);
    }
    params.set('returnTo', back.pathname + back.search + location.hash);
    return target + '?' + params;
  }

  /**
   * Guided Fix and run again (#3260). Reconnect, rule and prompt paths keep
   * their owning dialogs; the repair previews, saves and starts one linked
   * attempt by request id.
   */
  private renderRepairDialog(execution: FlowExecution, errorLine: string) {
    if (
      isManualRepair(execution) ||
      this.runCase?.retry_kind === 'manual_repair'
    )
      return nothing;
    return html`<run-repair
      .executionId=${execution.id}
      .flowId=${execution.flow_id}
      .errorLine=${errorLine}
      .failureCategory=${execution.failure_category ?? this.runCase?.failure_category ?? ''}
      .limit=${execution.stop_limit ?? null}
      .canEditFlows=${this.canEditFlows}
      .canEditRules=${this.canEditRules}
      .canViewCost=${this.showCost}
      .canEditTrackers=${this.canEditTrackers}
      .signinHref=${this.trackerRepairHref(execution)}
      .trackerReturn=${this.trackerReturn}
      .ruleHref=${consoleHref('/console/rules')}
      .flowEditHref=${consoleHref(`${executionFlowUrl(execution)}?edit=true`)}
      ?open=${this.repairOpen && this.canGuideRepair(execution)}
      @repair-close=${() => {
        this.repairOpen = false;
        this.trackerReturn = '';
      }}
      @repair-inspect=${() => {
        this.repairOpen = false;
        this.selectCaseTab('timeline');
      }}
      @repair-applied=${() => invalidateCase('run')}
    ></run-repair>`;
  }

  /** What the closed part holds, so nobody opens it to find out. */
  private runDetailsLabel(): string {
    const hosts = this.currentHostSessions()?.sessions.length ?? 0;
    return (
      'Run details: ' +
      [
        'usage',
        hosts ? `${hosts} host session${hosts === 1 ? '' : 's'}` : '',
        'records',
      ]
        .filter(Boolean)
        .join(', ')
    );
  }

  /** The run's own words for what it produced, whatever its result shape. */
  private runAnswer(execution: FlowExecution): RunOutput {
    const result = execution.result;
    // A review's closing output is the model thinking aloud. Its verdict is
    // in the result; the output stays under "Output as recorded".
    const review = !!reviewReport(result);
    return readRunOutput(
      [
        result?.summary,
        result?.review,
        result?.overview,
        review ? null : execution.model_output_summary,
      ].find(
        (value): value is string =>
          typeof value === 'string' && value.trim().length > 0
      )
    );
  }

  /**
   * The rest of the Result step: the error beyond its first line, what was
   * published and what the run reported. It says nothing twice when the
   * error is that one line. Styled inline: the step is drawn by the case.
   */
  private renderRunOutcome(execution: FlowExecution, errorLine: string) {
    const message =
      automaticStopReason(execution) ||
      isWaitingForRunnerOwner(execution) ||
      // The step names the limit; the refusal's own words stay under Output.
      limitCauseLine(execution.stop_limit)
        ? ''
        : (execution.error_message ?? '').trim();
    // The step already opens with the error's first line.
    const [first, ...rest] = message.split('\n');
    const error =
      plainFailure(first.trim()) === errorLine.trim()
        ? rest.join('\n').replace(/^\n+/, '').trimEnd()
        : message;
    // The error of a memory kill already says how the container ended.
    const termination =
      execution.failure_cause === 'out_of_memory'
        ? null
        : containerTerminationNotice(execution.result);
    const answer = this.runAnswer(execution);
    const review = reviewReport(execution.result);
    const box = (id: string, text: string) =>
      html`<pre
        data-testid=${id}
        tabindex="0"
        style="margin:var(--sl-spacing-x-small) 0 0;padding:var(--sl-spacing-small);max-height:240px;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;font-family:var(--sl-font-mono);font-size:var(--console-text-meta);line-height:1.5;border-radius:var(--sl-border-radius-medium);background:var(--sl-color-neutral-100)"
      >
${text}</pre>`;
    return html`${
        termination
          ? html`<div>
              ${termination.reason}${
                termination.exitCode !== null
                  ? ` (exit code ${termination.exitCode})`
                  : ''
              }
            </div>`
          : nothing
      }
      ${error ? box('run-error', error) : nothing}
      <div style="margin-top:var(--sl-spacing-small)">
        ${this.renderPublishedPrs(execution)}
      </div>
      ${
        answer.text || answer.events || review
          ? html`<div style="margin-top:var(--sl-spacing-small)">
                ${answer.text || review ? 'What it reported' : 'It recorded no final message.'}
                <sl-button
                  variant="text"
                  size="small"
                  class="inspect"
                  @click=${() => this.selectCaseTab('output')}
                  >Open output</sl-button
                >
              </div>
              ${
                answer.text || review
                  ? html`<div
                      data-testid="run-answer"
                      tabindex="0"
                      role="region"
                      aria-label="What it reported"
                      style="margin-top:var(--sl-spacing-x-small);padding:var(--sl-spacing-small);max-height:360px;overflow:auto;border-radius:var(--sl-border-radius-medium);background:var(--sl-color-neutral-100)"
                    >
                      ${
                        review
                          ? renderReviewReport(
                              review,
                              executionSubjectUrl(execution)
                            )
                          : nothing
                      }
                      ${answer.text ? agentText(answer.text) : nothing}
                    </div>`
                  : nothing
              }`
          : nothing
      }`;
  }

  private renderRunCase(
    execution: FlowExecution,
    running: boolean,
    errorLine: string,
    stopLine: string | null
  ) {
    const data = this.matchesCase(execution) ? this.runCase : null;
    const flowName = this.flow?.name || execution.flow_name || 'This flow';
    const chip = this.runCaseChip(execution.status);
    const verified = !!data?.publication_verified && !!data.publications.length;
    const cost = this.showCost ? data?.cost : null;
    const facts = [
      execution.start_time ? formatRelativeTime(execution.start_time) : '',
      this.renderDurationText(),
      !cost
        ? ''
        : !cost.metered
          ? 'cost not metered'
          : `est. ${casePrice(cost)}${cost.partial ? ' (partial)' : ''}`,
    ].filter((fact) => fact && fact !== '-');
    const tabs: CaseTab[] = [
      { id: 'timeline', label: 'Timeline' },
      { id: 'output', label: 'Output' },
      ...(this.showReportTab() ? [{ id: 'report', label: 'Report' }] : []),
      { id: 'transcript', label: 'Transcript' },
      { id: 'logs', label: 'Logs' },
      { id: 'input', label: 'Input' },
    ];
    const subjectUrl = executionSubjectUrl(execution);
    const failed = ['FAILED', 'ERROR', 'TIMEOUT', 'TIMED_OUT'].includes(
      execution.status
    );
    // The server says whether this person may execute; the shared predicate
    // says whether this run may be retried at all (read-only reviews may not).
    const checkingAccess =
      this.recovery === 'unverified' || this.renewedRun?.sent;
    const canRetry = !checkingAccess && this.canRetryCase(execution);
    const manual = isManualRepair(execution);
    const recoverable = !checkingAccess && this.canRecoverReview(execution);
    const copyLink = () =>
      this.copyToClipboard(
        location.origin + consoleHref(`/console/runs/${execution.id}`),
        'Link copied'
      );
    const unavailable =
      failed && !checkingAccess && !canRetry && this.flow && this.retryAllowed()
        ? this.flow.retired_at
          ? 'This flow is retired.'
          : retryUnavailableReason(
              execution,
              this.flow.git_clone_config?.publication_mode === 'read_only'
            )
        : undefined;
    const showRetry =
      failed && canRetry && !(execution.status === 'ERROR' && recoverable);
    const suggestion = suggestedRepair(
      execution.failure_category ?? data?.failure_category,
      execution.stop_limit
    );
    const fixFirst =
      suggestion === 'signin'
        ? this.canEditTrackers
        : suggestion === 'rule'
          ? this.canEditRules
          : (suggestion === 'limit' || suggestion === 'prompt') &&
            this.canEditFlows;
    const retryButton = (fix: boolean) =>
      html`<sl-button
        slot="actions"
        size="small"
        data-testid=${fix ? 'fix-run' : 'retry-run'}
        variant=${manual || fix === fixFirst ? 'primary' : 'default'}
        ?disabled=${this.isRetrying || this.recovery !== 'idle' || this.repairOpen}
        @pointerdown=${pressConsoleLink}
        @click=${() => {
          if (
            this.execution !== execution ||
            this.runCase !== data ||
            this.isRetrying ||
            this.recovery !== 'idle' ||
            !this.canRetryCase(execution)
          )
            return;
          if (!fix) void this.retryExecution();
          else if (this.canGuideRepair(execution)) this.repairOpen = true;
        }}
        >${manual ? 'Retry run' : fix ? 'Fix and run again' : 'Run again'}</sl-button
      >`;
    const primary =
      running && data?.can_stop
        ? html`<sl-button
            slot="actions"
            size="small"
            variant="primary"
            @click=${() => {
              if (this.execution === execution && this.runCase === data)
                void this.stopExecution();
            }}
            >Stop</sl-button
          >`
        : showRetry
          ? manual
            ? retryButton(false)
            : html`${retryButton(fixFirst)}${retryButton(!fixFirst)}`
          : recoverable
            ? this.renderRecoveryButton(execution, true)
            : verified && subjectUrl && isSafeSubjectUrl(subjectUrl)
              ? html`<sl-button
                  slot="actions"
                  size="small"
                  variant="primary"
                  href=${subjectUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  >Open review</sl-button
                >`
              : !running
                ? html`<sl-button
                    slot="actions"
                    size="small"
                    variant="primary"
                    @click=${() => this.selectCaseTab('output')}
                    >Open output</sl-button
                  >`
                : html`<sl-button slot="actions" size="small" @click=${copyLink}
                    >Copy link</sl-button
                  >`;
    const approvals = this.runApprovals(data);
    const pull =
      data?.cost &&
      this.showCost &&
      this.canSeeProjects &&
      typeof this.pullCost === 'object'
        ? this.pullCost
        : null;
    const links = [
      ...(pull && /^https?:\/\//i.test(pull.url)
        ? [
            {
              kind: 'pull_request',
              label: pull.repository + ' #' + pull.number,
              id: pull.key,
              href: pull.url,
            },
          ]
        : []),
      ...(data?.links ?? []).filter(
        (link) =>
          link.kind !== 'approval' && (this.showCost || link.kind !== 'spend')
      ),
      ...approvals.map((item) => item.link),
    ];
    const panel = (() => {
      switch (this.activeTab) {
        case 'output':
          return this.renderOutputPanel(execution);
        case 'report':
          return html`<execution-report-panel
            execution-id=${execution.id}
            .result=${execution.result || null}
            .evidence=${this.evidenceStatus}
            .subjectUrl=${executionSubjectUrl(execution)}
          ></execution-report-panel>`;
        case 'transcript':
          return this.renderTranscriptPanel(running);
        case 'logs':
          return this.renderLogsPanel(running);
        case 'input':
          return this.renderInputPanel(execution);
        default:
          return html`${this.renderRunReference(execution)}
            ${this.renderWaitingLine(execution)}
            <preloop-execution-tree
              .compact=${!!this.trail}
              .flowId=${execution.flow_id}
              .usageRevision=${this.usageRevision}
              .measuredZeroTokens=${this.measuredZero ? this.totalTokens : undefined}
              .hideCost=${!this.showCost}
              @execution-cost-withheld=${this.onTreeRestriction}
              execution-id=${execution.id}
            ></preloop-execution-tree>
            ${this.renderOperatorNotes(execution)}
            ${this.renderTimelinePanel(running)}
            <details class="case-run-details">
              <summary>${this.runDetailsLabel()}</summary>
              ${this.renderSummaryStrip(execution, true)}
              ${this.renderContinuationNavigation(execution)}
              <preloop-execution-continuation
                .execution=${execution}
              ></preloop-execution-continuation>
              ${this.renderHostSessions()}
              ${
                ['FAILED', 'SUCCEEDED'].includes(execution.status) ||
                execution.refinalization
                  ? html`<execution-refinalize
                      .executionId=${execution.id}
                      .mark=${execution.refinalization ?? null}
                      @execution-refinalized=${() => void this.fetchExecution()}
                    ></execution-refinalize>`
                  : nothing
              }
              ${this.renderPrecheckPanel(execution)}
              <execution-records-card
                execution-id=${execution.id}
                run-status=${execution.status || ''}
                .early=${this.evidenceRead}
              ></execution-records-card>
            </details>`;
      }
    })();
    const activeTab = tabs.some((tab) => tab.id === this.activeTab)
      ? this.activeTab
      : 'timeline';
    return html`${this.renderRecoveryNotice()}
      <work-case
        kind="run"
        crumb="Runs"
        crumbHref=${consoleHref('/console/runs')}
        heading=${executionCaseSentence(execution, flowName, { verified })}
        chip=${chip.label}
        chipTone=${chip.tone}
        .facts=${facts}
        cause=${(failed && errorLine) || stopLine || ''}
        .steps=${this.runCaseSteps(execution, data, approvals, errorLine, stopLine)}
        .links=${links}
        .record=${data?.record}
        ?recordFailed=${this.runCaseError}
        .tabs=${tabs}
        tab=${activeTab}
        ?loading=${!data && this.runCaseLoading}
        error=${this.runCaseError ? 'Case details could not load.' : ''}
        empty=${
          running && !this.timelineHasEvents()
            ? 'This run has not reported its first event.'
            : ''
        }
        .retry=${() => this.loadRunCase(true)}
        @case-tab=${(event: CustomEvent<{ tab: string }>) =>
          this.selectCaseTab(event.detail.tab)}
      >
        ${primary}
        ${unavailable ? html`<p role="status">${unavailable}</p>` : nothing}
        <div class="case-tab-panel">${panel}</div>
        <div slot="side" class="case-side">
          ${
            data && data.attempts.length > 1
              ? html`<div class="case-attempts" data-testid="case-attempts">
                  <div class="eyebrow">Attempts</div>
                  ${data.attempts.map(
                    (attempt) =>
                      html`<a
                        class="case-attempt"
                        href=${consoleHref(attempt.href)}
                        aria-current=${attempt.relation === 'this' ? 'page' : 'false'}
                      >
                        ${attempt.relation === 'this' ? 'This attempt' : attempt.relation === 'retried' ? 'Earlier attempt' : 'Later attempt'}
                        · ${executionStatusLabel(attempt.status)}
                        ${this.showCost && attempt.estimated_cost != null ? html`· ${formatEstimatedCost(attempt.estimated_cost)}` : nothing}
                      </a>`
                  )}
                </div>`
              : nothing
          }
          <div class="case-side-buttons">
            ${
              failed
                ? html`<sl-button
                    size="small"
                    href=${consoleHref('/console/runs?status=failed')}
                    >View failures</sl-button
                  >`
                : nothing
            }
            ${recoverable && showRetry ? this.renderRecoveryButton(execution, false) : nothing}
            ${this.codeTimeline(execution)}
            <sl-button size="small" @click=${copyLink}>Copy link</sl-button>
            ${
              execution.trigger_event_details?._conversation_id
                ? html`<sl-button
                    size="small"
                    data-testid="open-conversation"
                    href=${`/console/flow-conversations/${execution.trigger_event_details._conversation_id}/talk`}
                    >Open conversation</sl-button
                  >`
                : nothing
            }
          </div>
          <!-- Stop is the primary action in the header, never here too. -->
          <div class="case-more">
            ${this.renderHeaderActions(execution, { canRetry: canRetry && !manual, canStop: false })}
          </div>
        </div>
      </work-case>
      ${this.renderRepairDialog(execution, errorLine)}`;
  }

  renderLogEntry(log: FlowExecutionUpdate) {
    const time = formatLocalTime(log.timestamp);

    // For model output (summary), show as a highlighted section
    if (log.type === 'model_output') {
      return html`
        <div class="log-entry log-metadata" style="border-left-color: #b5cea8;">
          <span class="log-timestamp">${time}</span>
          <span class="log-type log-type-success">[Summary]</span>
          <div class="log-content" style="margin-top: 8px;">
            <pre
              style="white-space: pre-wrap; word-wrap: break-word; margin: 0; color: #b5cea8;"
            >
${log.payload.content}</pre>
          </div>
        </div>
      `;
    }

    // For log lines, show timestamp + content
    if (log.type === 'agent_log_line') {
      const content =
        log.payload.line || log.payload.message || log.payload.content || '';
      const stream = log.payload.stream || 'stdout';
      const streamClass = stream === 'stderr' ? 'log-stderr' : '';

      // Check for Kubernetes status messages (pod initializing, etc.)
      // These are JSON objects with "kind":"Status" - display a friendly message instead
      if (content.startsWith('{"kind":"Status"')) {
        try {
          const statusObj = JSON.parse(content);
          // Show a friendly message for pod initialization
          if (
            statusObj.reason === 'BadRequest' &&
            statusObj.message?.includes('PodInitializing')
          ) {
            return html`
              <div
                class="log-entry log-metadata"
                style="border-left-color: #dcdcaa;"
              >
                <span class="log-timestamp">${time}</span>
                <span class="log-type log-type-warning">[Initializing]</span>
                <span>Container is starting up, please wait...</span>
              </div>
            `;
          }
          // For other status messages, show a condensed version
          if (statusObj.message) {
            return html`
              <div
                class="log-entry log-metadata"
                style="border-left-color: #858585;"
              >
                <span class="log-timestamp">${time}</span>
                <span class="log-type">[K8s Status]</span>
                <span>${statusObj.message}</span>
              </div>
            `;
          }
        } catch {
          // Not valid JSON, fall through to regular display
        }
      }

      return html`
        <div class="log-entry ${streamClass}">
          <span class="log-timestamp">${time}</span>
          <span class="log-content"
            >${unsafeHTML(
              DOMPurify.sanitize(ansiConverter.ansi_to_html(content))
            )}</span
          >
        </div>
      `;
    }

    // For metadata/status updates, show with different styling
    const typeClass = this.getLogTypeClass(log.type);
    const message = this.formatMetadataMessage(log);

    return html`
      <div class="log-entry log-metadata">
        <span class="log-timestamp">${time}</span>
        <span class="log-type ${typeClass}"
          >[${this.formatLogType(log.type)}]</span
        >
        <span>${message}</span>
      </div>
    `;
  }

  formatLogType(type: string): string {
    // Convert snake_case to Title Case
    return type
      .split('_')
      .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
      .join(' ');
  }

  formatMetadataMessage(log: FlowExecutionUpdate): string {
    log = visibleEvent(log, this.showCost);
    if (typeof log.payload === 'string') {
      return log.payload;
    }

    switch (log.type) {
      case 'status_update':
        return `Status: ${log.payload.status}${
          log.payload.error_message ? `: ${log.payload.error_message}` : ''
        }`;
      case 'connected':
        return log.payload.message || 'Connected to execution stream';
      case 'agent_started':
        return 'Agent session started';
      case 'agent_stopped':
        return 'Agent session stopped';
      case 'tool_call':
      case 'mcp_call':
        return `Called tool: ${
          this.normalizeToolActivityEntry(log.payload, log.timestamp)
            ?.toolName || 'structured MCP call'
        }`;
      case 'budget_update':
        return typeof log.payload.budget_used === 'number'
          ? `Budget used: ${formatUsd(log.payload.budget_used)}`
          : 'Budget updated';
      default:
        return log.payload.message || JSON.stringify(log.payload);
    }
  }

  getLogTypeClass(type: string): string {
    if (type.includes('error') || type.includes('fail')) {
      return 'log-type-error';
    }
    if (type.includes('success') || type.includes('complete')) {
      return 'log-type-success';
    }
    if (type.includes('warning') || type.includes('warn')) {
      return 'log-type-warning';
    }
    return '';
  }

  async stopExecution() {
    const executionId = this.executionId;
    const execution = this.execution;
    if (
      !executionId ||
      !execution ||
      !this.matchesRun({ execution_id: executionId }) ||
      (isNewConsole() &&
        (!this.matchesCase(execution) || !this.runCase?.can_stop))
    )
      return;
    const generation = this.executionGeneration;
    const current = () =>
      this.isConnected &&
      this.matchesRun({
        execution_id: executionId,
        flow_id: execution.flow_id,
      }) &&
      this.executionId === executionId &&
      this.executionGeneration === generation;

    try {
      // Send stop command to backend (which stops the container directly)
      await sendCommandToExecution(executionId, 'stop');
      if (!current() || this.execution?.status !== execution.status) return;

      // Say so at once. The command has already written STOPPED, and a run
      // stopped while it was still queued has no runtime to publish a status
      // update, so the page would otherwise read PENDING until a reload.
      if (this.execution) {
        this.execution = { ...this.execution, status: 'STOPPED' };
      }

      // Wait a moment for the container to stop
      await new Promise((resolve) => setTimeout(resolve, 500));

      // Refresh execution details to get updated status
      if (!current()) return;
      const usage = this.usageRevision;
      const row = await getFlowExecution(executionId, this.detailRead?.signal);
      if (
        !current() ||
        usage !== this.usageRevision ||
        row.id?.toLowerCase() !== executionId.toLowerCase() ||
        row.flow_id !== execution.flow_id ||
        RUNNING_STATUSES.has(row.status)
      )
        return;
      this.acceptDetail(row);

      // Fetch final logs from the stopped container
      try {
        const logsResponse = await getFlowExecutionLogs(executionId, {
          signal: this.detailRead?.signal,
          tail: INITIAL_LOGS_TAIL,
          excludeModelCalls: true,
        });
        if (!current()) return;
        if (logsResponse.logs && Array.isArray(logsResponse.logs)) {
          this.logs = this.visibleLogs(logsResponse.logs, usage);
          this.hasMoreLogs = !!logsResponse.has_more;
        }
      } catch (error) {
        if (!current() || this.readRefused(error)) return;
        console.error('Failed to fetch logs after stop:', error);
      }

      this.stopBufferFlush();

      // Force UI update
      this.requestUpdate();
    } catch (error) {
      if (!current()) return;
      console.error('Failed to stop execution:', error);
      const detail =
        error instanceof Error && error.message
          ? error.message
          : 'Failed to stop the run.';
      showToast(detail, 'danger');
    }
  }

  /** The retry predicate lives with the actions; this is the page's view of it. */
  canRetry(): boolean {
    if (
      !this.execution ||
      this.renewedRun?.sent ||
      !this.retryAllowed() ||
      this.flow?.id !== this.execution.flow_id ||
      this.flow.retired_at ||
      (isManualRepair(this.execution) && this.flow.is_enabled === false)
    )
      return false;
    return canRetryExecution(
      this.execution,
      this.flow?.git_clone_config?.publication_mode === 'read_only'
    );
  }

  /**
   * Native App review recovery: a fresh review of the original pull request
   * candidate, not a retry. The server computes eligibility (server pool, a
   * failed, ERROR or TIMEOUT App review that is not itself a recovery) and
   * refuses anything else; the page only offers it to people who may edit
   * flows.
   */
  private canRecoverReview(execution: FlowExecution): boolean {
    const revision = execution.paused_project_revision;
    return (
      !this.renewedRun?.sent &&
      execution.native_review_recoverable === true &&
      (revision == null ||
        (this.isPrimaryOwner &&
          Number.isSafeInteger(revision) &&
          revision > 0)) &&
      this.canEditFlows &&
      this.recoveryAllowed() &&
      ['FAILED', 'ERROR', 'TIMEOUT', 'TIMED_OUT'].includes(execution.status)
    );
  }

  /** Seam for tests: leaves the page for the recovered run. */
  protected openRecoveredRun(id: string): void {
    const path = isNewConsole()
      ? `/console/runs/${encodeURIComponent(id)}`
      : `/console/flows/executions/${encodeURIComponent(id)}`;
    window.location.href = consoleHref(path);
  }

  private renderRecoveryButton(row: FlowExecution, primary?: boolean) {
    const classic = primary === undefined;
    const busy = this.recovery !== 'idle';
    return html`<sl-button
      slot=${primary ? 'actions' : nothing}
      size="small"
      variant=${primary ? 'primary' : 'default'}
      data-testid="recover-review"
      ?loading=${busy && (classic || this.recovery !== 'confirming')}
      ?disabled=${busy || this.isRetrying || this.repairOpen}
      @click=${(event: Event) =>
        void this.recoverAppReview(row, event.currentTarget as HTMLElement)}
      >${classic ? 'Recover GitHub App review' : 'Recover review'}</sl-button
    >`;
  }

  private renderRecoveryNotice() {
    const inCase = isNewConsole();
    if (this.renewedRun?.sent && this.canEditFlows && this.recoveryAllowed()) {
      return html`<sl-alert class="recovery-notice" variant="warning" open>
        The recovery request was sent. Check
        <a
          href=${consoleHref(inCase ? '/console/runs' : '/console/flows/executions')}
          >${inCase ? 'Runs' : 'All executions'}</a
        >
        for the result.
      </sl-alert>`;
    }
    const review = this.review;
    if (!review?.outcome || this.recovery !== 'unverified') return nothing;
    return html`<sl-alert class="recovery-notice" variant="warning" open>
      <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
      <strong>We couldn’t verify access.</strong><br />
      The recovery request was sent. Check access to see the result without
      starting another review.
      <div class="recovery-options">
        <sl-button
          size="small"
          data-check-recovery
          @click=${() => void this.openReviewResult(review)}
          >${'childId' in review.outcome ? 'Open recovered run' : 'Check access'}</sl-button
        >
        <sl-button
          size="small"
          variant="text"
          href=${consoleHref(inCase ? '/console/runs' : '/console/flows/executions')}
          >${inCase ? 'All runs' : 'All executions'}</sl-button
        >
      </div>
    </sl-alert>`;
  }

  private async renewReviewAccess(review: ReviewAttempt): Promise<void> {
    if (!review.current() || currentUserProfile()) return;
    try {
      await getUserProfile();
    } catch (error) {
      // A newer accepted profile takes precedence over a superseded failure.
      if (review.current() && !currentUserProfile()) this.readRefused(error);
    }
  }

  /** Only the current visit can consume a result, never by submitting again. */
  private async openReviewResult(review: ReviewAttempt): Promise<void> {
    if (
      this.review !== review ||
      !review.outcome ||
      this.recovery === 'checking'
    )
      return;
    if (!review.current()) {
      this.dismissReview();
      return;
    }
    if (!this.isLoading) {
      this.recovery = 'checking';
      await this.renewReviewAccess(review);
      if (this.review !== review) return;
      if (!review.current()) {
        this.dismissReview();
        return;
      }
      // A failed check needs an explicit click even if a refresh started
      // during renewal. Give that click a new owner so old buttons stay inert.
      if (!currentUserProfile()) {
        this.review = { ...review };
        this.recovery = 'unverified';
        return;
      }
    }
    if (this.isLoading) {
      this.recovery = 'waiting';
      return;
    }

    const { outcome, trigger } = review;
    this.dismissReview();
    if ('childId' in outcome) {
      this.openRecoveredRun(outcome.childId);
    } else if ('refusal' in outcome) {
      if (outcome.status === 403) this.canEditFlows = false;
      showToast(outcome.refusal, 'danger');
      // Eligibility may have changed on the server. Show what holds now.
      void this.fetchExecution();
      trigger.focus();
    } else {
      showToast(
        `Could not confirm the recovery result. Check ${isNewConsole() ? 'Runs' : 'All executions'} before starting another review.`,
        'danger'
      );
    }
  }

  private async recoverAppReview(
    row: FlowExecution,
    trigger: HTMLElement
  ): Promise<void> {
    if (
      this.execution !== row ||
      !row.id ||
      !row.flow_id ||
      this.isLoading ||
      this.recovery !== 'idle' ||
      this.isRetrying ||
      this.repairOpen
    )
      return;
    const { id, flow_id, status } = row;
    const revision = row.paused_project_revision ?? null;
    const generation = this.executionGeneration;
    const inCase = isNewConsole();
    const controller = new AbortController();
    const { signal } = controller;
    const current = () =>
      !signal.aborted &&
      this.isConnected &&
      !this.loadingError &&
      inCase === isNewConsole() &&
      generation === this.executionGeneration &&
      this.matchesRun({ execution_id: id, flow_id }) &&
      (!this.flow || this.flow.id === flow_id) &&
      this.execution?.status === status &&
      (this.execution.paused_project_revision ?? null) === revision &&
      this.canRecoverReview(this.execution);
    if (!current()) return;
    const review: ReviewAttempt = { controller, current, trigger };
    this.review = review;
    this.recovery = 'confirming';
    try {
      const confirmed = await confirmDialog({
        title: 'Recover GitHub App review',
        message: 'Start a fresh review of the original pull request candidate?',
        detail:
          revision != null
            ? `Automatic reviews are paused for this project. Authorize one review and publication under flow revision ${revision} for the unchanged head and base. Automatic triggers and CI access stay unchanged.`
            : 'This is not a retry of this run. Preloop first checks that the pull request is still open, its head and base are unchanged, and the original admission still applies; if any of that changed, nothing runs. This run stays as it is.',
        confirmLabel:
          revision != null ? 'Authorize one review' : 'Recover review',
        cancelLabel: 'Cancel',
        variant: 'primary',
        consoleForm: isNewConsole(),
        returnFocusOnCancel: trigger,
        signal,
      });
      if (!confirmed || !current()) return;
      await this.renewReviewAccess(review);
      if (!current()) return;
      const ready = () => {
        const profile = currentUserProfile();
        return (
          current() &&
          !this.isLoading &&
          !!profile &&
          (revision == null || profile.is_account_owner === true)
        );
      };
      if (!ready()) {
        showToast(
          this.isLoading
            ? 'The run is refreshing. No request was sent. Try again when it finishes.'
            : 'We couldn’t verify access. No request was sent. Try again.',
          'warning'
        );
        return;
      }
      this.recovery = 'sending';
      let outcome: ReviewOutcome = { unknown: true };
      try {
        const result = await recoverNativeReview(id, signal, ready, revision);
        if (
          typeof result?.id === 'string' &&
          /^[\w-]+$/.test(result.id) &&
          result.id.toLowerCase() !== id.toLowerCase() &&
          result.flow_id === flow_id
        ) {
          outcome = { childId: result.id };
        }
      } catch (error) {
        // Only a server refusal establishes that no new run was returned.
        // A transport or decoding error leaves the outcome unknown.
        if (
          error instanceof Error &&
          'status' in error &&
          typeof error.status === 'number'
        ) {
          outcome = {
            refusal:
              error.message.trim() || 'The review could not be recovered.',
            status: error.status,
          };
        }
      }
      if (!current()) return;
      review.outcome = outcome;
      await this.openReviewResult(review);
    } finally {
      if (this.review === review && !review.outcome) this.dismissReview();
    }
  }

  private matchesCase(run: FlowExecution): boolean {
    return (
      this.runCase?.id.toLowerCase() === run.id.toLowerCase() &&
      this.runCase.flow_id === run.flow_id &&
      this.runCase.status === run.status
    );
  }

  private canRetryCase(run: FlowExecution): boolean {
    const data = this.runCase;
    if (
      !data?.can_retry ||
      this.runCaseError ||
      !this.matchesCase(run) ||
      !this.canRetry()
    )
      return false;
    return isManualRepair(run)
      ? data.retry_kind === 'manual_repair'
      : !data.retry_kind || data.retry_kind === 'ordinary';
  }

  private canGuideRepair(run: FlowExecution): boolean {
    return this.canRetryCase(run) && !isManualRepair(run);
  }

  async retryExecution(): Promise<void> {
    const run = this.execution;
    const flow = this.flow;
    const signal = this.detailRead?.signal ?? this.access?.signal;
    if (
      !run ||
      !flow ||
      !signal ||
      this.isRetrying ||
      this.repairOpen ||
      this.recovery !== 'idle'
    )
      return;
    const generation = this.executionGeneration;
    const allowed = this.retryAllowed;
    const scope = this.scope;
    const data = this.runCase;
    const inCase = isNewConsole();
    this.isRetrying = true;
    try {
      await retryDisplayedRun(run, flow, {
        signal,
        current: () =>
          this.isConnected &&
          !this.access?.signal.aborted &&
          this.scope === scope &&
          !scope?.disposed &&
          generation === this.executionGeneration &&
          allowed() &&
          this.execution === run &&
          this.flow === flow &&
          this.matchesRun({ execution_id: run.id, flow_id: run.flow_id }) &&
          !this.repairOpen &&
          this.recovery === 'idle' &&
          inCase === isNewConsole() &&
          (inCase
            ? data === this.runCase && this.canRetryCase(run)
            : this.canRetry()),
        readOnly: () => flow.git_clone_config?.publication_mode === 'read_only',
        submitted: () => invalidateCase('run'),
        open: (id) => {
          window.location.href = consoleHref(`/console/flows/executions/${id}`);
        },
        fail: (message) =>
          this.dispatchEvent(
            new CustomEvent('show-toast', {
              bubbles: true,
              composed: true,
              detail: { message, variant: 'danger' },
            })
          ),
      });
    } finally {
      if (generation === this.executionGeneration) this.isRetrying = false;
    }
  }

  /** Kept for callers outside the render path; the shared helper decides. */
  getStatusVariant(status: string) {
    return executionStatusVariant(status);
  }
}

/**
 * Visible cost cell for a host-exec run: the seat usage the CLI reported,
 * or a plain "not metered" note when it reported none.
 */
export function hostExecCostLabel(
  result: Record<string, unknown> | null | undefined,
  fallbackPremium?: number | null
): string {
  const reported = result?.premium_requests;
  const premium =
    typeof reported === 'number' && Number.isFinite(reported) && reported >= 0
      ? reported
      : typeof fallbackPremium === 'number' &&
          Number.isFinite(fallbackPremium) &&
          fallbackPremium >= 0
        ? fallbackPremium
        : null;
  if (premium === null) {
    return 'Not gateway metered';
  }
  return `${premium} premium request${premium === 1 ? '' : 's'}, not metered by the gateway`;
}

/**
 * Metering note for a host-exec run that bypassed the model gateway.
 *
 * Only the server-set marker on a Cursor or Copilot host completion counts;
 * container runs never show it.
 */
export function hostExecMetering(
  result: Record<string, unknown> | null | undefined
): { title: string } | null {
  if (!result || result.gateway_metered !== false) {
    return null;
  }
  const harness = result.harness;
  if (harness !== 'cursor_cli' && harness !== 'copilot_cli') {
    return null;
  }
  const subscription =
    harness === 'copilot_cli'
      ? "the runner user's GitHub Copilot seat"
      : "the runner user's Cursor plan";
  const premium = result.premium_requests;
  const spend =
    typeof premium === 'number' && Number.isFinite(premium) && premium >= 0
      ? ` Copilot reported ${premium} premium request${premium === 1 ? '' : 's'}.`
      : '';
  return {
    title: `Model spend for this run is billed to ${subscription}, not the Preloop gateway.${spend}`,
  };
}
