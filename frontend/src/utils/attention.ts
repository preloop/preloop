import { visibleLine } from './visible-text';
import {
  SESSION_SUMMARIES_HREF,
  type SessionSummarySetting,
} from '../session-summary-api';
import type { ArgumentChange, ArgumentEdit } from '../types';
import { callLabel } from '../utils/tool-label';
import type { PriceGap } from '../price-gap-api';
import type { PolicyProposal } from '../policy-proposals-api';
import type { FleetFinding } from '../device-fleet-api';
import type { PreparedExtensionAttentionItem } from './attention-extension';
import type { DeliveryReportAttention } from '../delivery-reports-api';
import type { MCPFinding } from '../mcp-findings-api';
import type { BudgetPolicy } from '../api';
import type {
  AccountGatewayUsageSummaryResponse,
  ApprovalAgentSummary,
  ApprovalApiKeySummary,
  ApprovalFlowExecutionSummary,
  ApprovalSessionSummary,
  GatewayUsageByModel,
  GatewayUsageSearchResultItem,
  ManagedAgentSummary,
  RuntimeSessionSummary,
} from '../types';
// Type only: the attention rules never render, they just carry the shape the
// attribution line reads.
import type { AttributionSource } from '../components/attribution-line';
import type { SpendOutlierFinding } from '../spend-outliers-api';
import {
  spendOutlierItems,
  type AttentionSpendEvidence,
} from './attention-spend';
import {
  formatDurationBetween,
  formatRelativeTime,
  parseUTCDate,
} from './date';
import {
  failureCategoryBreakdown,
  failureCategoryLabel,
  plainFailure,
  runCause,
} from './failure-category';
import { isAbandoned, NO_LONGER_WAITING } from './approvals';
import { sessionBelongsToAgent } from './agent-display';
import { isCliOnboardableAgentKind } from './agent-kinds';
import { shellQuote } from './shell';
import { governorHeldLine, type GovernorPolicy } from './flow-governor';
import {
  classifierUnavailableItems,
  policyBlockItems,
  policyNoticeItems,
  type AttentionClassifierStatus,
  type AttentionPolicyBlock,
  type AttentionPolicyNotice,
  type AttentionPolicyNoticeEvidence,
} from './attention-policy';

/**
 * Everything the console considers "needs attention", derived from data the
 * Overview already fetches. Pure so both the Overview side card and the
 * Attention page can render the same list without a second source of truth.
 */
export type AttentionKind =
  | 'approval'
  | 'delivery_report'
  | 'agent'
  | 'flow'
  | 'model'
  | 'budget'
  | 'spend'
  | 'pricing'
  | 'mcp'
  | 'policy'
  | 'extension';

/**
 * `low` is for things that are worth naming once and are usually fine: a model
 * priced at $0 is either a promotion or a mistake, and only its owner knows
 * which. Low items sort last and stay off the Overview strip while anything
 * louder is open.
 */
export type AttentionSeverity = 'critical' | 'warning' | 'low';

export interface AttentionItemAction {
  label: string;
  href?: string;
  event?: 'configure-limits';
}

/** One failed run behind a flow item's count. */
export interface AttentionFailedRun {
  id: string;
  startedAt: string | null;
  durationText: string;
  errorMessage: string;
  /** What the run was about. Without it, a flow that failed six times shows
      six rows that differ only by a timestamp. */
  subject?: string | null;
  subjectUrl?: string | null;
  /**
   * Which layer broke, as the server categorised it (#361). Absent on servers
   * that do not derive it, in which case the evidence table drops the column
   * rather than showing a row of blanks.
   */
  failureCategory?: string | null;
}

/** One gateway failure behind a model item's count. */
export interface AttentionModelFailure {
  at: string | null;
  statusCode: number | null;
  excerpt: string;
  sessionId: string | null;
}

/** One model the price catalog cannot price. */
export interface AttentionUnpricedModel {
  gap?: PriceGap;
  unpriced?: number;
  alias: string;
  provider: string;
  requests: number;
  tokens: number;
  lastRequestAt: string | null;
  aiModelId: string | null;
  /** Item that stores this model's own $0 answer, named by the server. */
  zeroPriceItemId?: string | null;
  zeroPricedLastAt?: string | null;
}

/** One sentence about an agent, with the thing to do about it. */
export interface AttentionAgentReason {
  text: string;
  /** Shown as a copyable command line when present. */
  command?: string;
  action?: { label: string; href: string };
  /**
   * When set, the row offers a danger-outline Remove for this agent. Used for
   * kinds the CLI cannot onboard, where "remove it if it is gone" is the
   * instruction rather than a command to run.
   */
  removeAgent?: { id: string; name: string };
}

/** The numbers behind a budget item. */
export interface AttentionBudgetDetail {
  spendUsd: number;
  softLimitUsd: number;
  hardLimitUsd: number;
  period: string;
}

/**
 * What the row shows when it is expanded: which runs failed, which models are
 * unpriced, what the gateway said. A count with no "which" is what made the
 * inbox unactionable.
 */
export interface AttentionEvidence {
  fleetFinding?: FleetFinding;
  deliveryReport?: DeliveryReportAttention;
  mcpFinding?: MCPFinding;
  failedRuns?: AttentionFailedRun[];
  /** "Failed to start agent Job: (409) Conflict" plus how many runs said it. */
  mostCommonError?: { message: string; count: number; total: number };
  flowId?: string | null;
  agentReasons?: AttentionAgentReason[];
  modelFailures?: AttentionModelFailure[];
  unpricedModels?: AttentionUnpricedModel[];
  /** Models that do have a price, and that price is zero. */
  zeroPricedModels?: AttentionUnpricedModel[];
  /** True for the "no provider price list is loaded at all" shape. */
  catalogMissing?: boolean;
  unpricedRequests?: number;
  budget?: AttentionBudgetDetail;
  /** The numbers behind a spend outlier card (#960). */
  spendOutlier?: AttentionSpendEvidence;
  /** Notify rule hits behind a policy item (#959). */
  policyNotice?: AttentionPolicyNoticeEvidence;
}

export interface AttentionItem {
  /** Stable across refetches: `${kind}:${entityId}`. */
  id: string;
  kind: AttentionKind;
  severity: AttentionSeverity;
  title: string;
  detail: string;
  href: string;
  /** ISO timestamp used for ordering and relative time; null when unknown. */
  at: string | null;
  action?: AttentionItemAction;
  /**
   * Why this item is showing, in a form a dismissal can be compared against.
   * A new failed run, a new unpriced model or a new validation result changes
   * the fingerprint, which brings a dismissed item back.
   */
  fingerprint: string;
  /** Approvals are never dismissable: somebody is waiting on an answer. */
  dismissable: boolean;
  /**
   * When set, the row offers this single button instead of the Dismiss menu.
   * Used where there is really only one answer ("Expected"), so acknowledging
   * costs one click instead of a menu.
   */
  quickDismiss?: { label: string; reason: 'expected' | 'snoozed' | 'fixed' };
  /**
   * When true, an unexpired snooze on this item id hides the item even after
   * its fingerprint changed. Spend outliers set it: their fingerprint moves
   * to a new day every day the problem persists, and a snooze is a promise
   * of quiet until a date, not until tomorrow.
   */
  snoozeHidesNewFingerprints?: boolean;
  evidence?: AttentionEvidence;
  /**
   * Set on approval rows so the page can decide there instead of sending the
   * operator to the detail page, and so a deadline can be shown and sorted on.
   */
  approval?: AttentionApprovalRef;
  /** A separate review protocol, never a tool-call approval. */
  policyProposal?: PolicyProposal;
}

/** What an attention row needs to approve or deny an approval in place. */
export interface AttentionApprovalRef {
  requireReason?: boolean;
  id: string;
  toolName: string;
  requester: string;
  /** ISO deadline, or null when the request never expires. */
  expiresAt: string | null;
  /** Questions need an answer, not an Approve button. */
  isQuestion: boolean;
  /** What an approver changed. Read on the detail page before approving. */
  changes?: ArgumentChange[];
  history?: ArgumentEdit[];
  /**
   * Agent, key, session and run, for the attribution line under the row.
   * Deciding from the inbox means deciding without opening the request, so
   * the row has to say who is asking as precisely as the detail page does.
   */
  attribution?: AttributionSource;
  /** Set on human items ("Needs you"); absent on approvals and legacy rows. */
  humanItem?: HumanItemRef;
}

export type HumanItemKind = 'decide' | 'act' | 'provide';

/** What a "Needs you" row shows and answers with, read from the API row. */
export interface HumanItemRef {
  kind: HumanItemKind;
  question: string;
  options: string[];
  allowFreeText: boolean;
  /** `now` only while the asking agent is still at its terminal. */
  effectiveUrgency: string | null;
  dueAt: string | null;
  repoKey: string | null;
  blocks: string | null;
  source: string | null;
  defaultOption: string | null;
  continuationMode: string;
  /** Written by the asking agent, never by a person. */
  brief: string | null;
}

/** The shape of a stored dismissal the rules need; the API type is assignable. */
export interface AttentionDismissalRecord {
  item_id: string;
  fingerprint: string;
  reason: string;
  snooze_until?: string | null;
  dismissed_by_username?: string | null;
  created_at?: string;
}

/** An item plus the dismissal that is currently hiding it. */
export interface DismissedAttentionItem {
  item: AttentionItem;
  dismissal: AttentionDismissalRecord;
}

export interface AttentionResult {
  /** What the strip, the hero count and the page all show. */
  items: AttentionItem[];
  /** Hidden by a dismissal that still matches; listed at the foot of the page. */
  dismissed: DismissedAttentionItem[];
  /** The "Needs you" lanes, from the same items. */
  needsYou: NeedsYouSection;
}

/**
 * Structural shapes rather than the full API types: the attention rules only
 * read a handful of fields, and tests stay readable when a fixture is five
 * lines instead of forty. The real API types are assignable to these.
 */
export interface AttentionApproval {
  require_reason?: boolean;
  id: string;
  arguments_version?: number;
  argument_changes?: ArgumentChange[];
  argument_history?: ArgumentEdit[];
  /** The signed-in user's own vote, when they cast one. With several
      approvers a Deny or a dismissed question can be one vote of many, so
      the request stays pending for the others but no longer waits on this
      user. */
  my_decision?: 'approved' | 'declined' | null;
  tool_name?: string | null;
  summary?: string | null;
  status?: string;
  requested_at: string;
  expires_at?: string | null;
  managed_agent_name?: string | null;
  flow_name?: string | null;
  is_question?: boolean;
  question?: string | null;
  /** Attribution, when the server resolved it. All optional; see
      components/attribution-line.ts for how a partial one renders. */
  agent?: ApprovalAgentSummary | null;
  api_key?: ApprovalApiKeySummary | null;
  session?: ApprovalSessionSummary | null;
  flow_execution?: ApprovalFlowExecutionSummary | null;
  managed_agent_id?: string | null;
  api_key_id?: string | null;
  runtime_session_id?: string | null;
  execution_id?: string | null;
  tool_args?: Record<string, unknown> | null;
  /** Human item columns; null on approvals and legacy questions. */
  item_kind?: string | null;
  urgency?: string | null;
  effective_urgency?: string | null;
  due_at?: string | null;
  repo_key?: string | null;
  last_polled_at?: string | null;
  answered_via?: string | null;
  /** Name of the person who answered; null for defaults and terminals. */
  answered_by?: string | null;
  picked_up_at?: string | null;
  defaulted_at?: string | null;
  timeout_decision?: string | null;
  held_at?: string | null;
  /** The answer was not collected in time; the row can be dismissed. */
  delivery_stale?: boolean | null;
  resolved_at?: string | null;
  approver_comment?: string | null;
  /** `caller_stopped_at` says the waiting caller is gone. */
  rule_context?: Record<string, unknown> | null;
  /** Set once the CLI bridge showed the question in a dialog. */
  dialog_shown?: boolean | null;
}

export interface AttentionFlowExecution {
  id: string;
  flow_id?: string | null;
  flow_name?: string | null;
  status: string;
  /** The executions API returns `start_time`; `started_at` is accepted too. */
  start_time?: string | null;
  started_at?: string | null;
  end_time?: string | null;
  /** Already returned by the API; the console never showed it until wave 3. */
  error_message?: string | null;
  /** Also already returned; shown in the evidence table since wave 4. */
  trigger_subject?: string | null;
  trigger_subject_url?: string | null;
  /** One of the closed failure vocabulary (#361), on failed runs only. */
  failure_category?: string | null;
  failure_cause?: string | null;
}

export interface AttentionInputs {
  policyProposals?: PolicyProposal[];
  deliveryReports?: DeliveryReportAttention[];
  approvals?: AttentionApproval[];
  agents?: ManagedAgentSummary[];
  sessions?: RuntimeSessionSummary[];
  executions?: AttentionFlowExecution[];
  gatewayFailures?: GatewayUsageSearchResultItem[];
  budgetPolicies?: BudgetPolicy[];
  usageSummary?: AccountGatewayUsageSummaryResponse | null;
  /**
   * Account price overrides. An override is a price, including one of $0,
   * so a model that has one is priced whatever its spend adds up to.
   */
  priceOverrides?: AttentionPriceOverride[];
  /** Personal notices never change the account dismissal fingerprint. */
  priceAdvice?: { gaps: ReadonlyMap<string, PriceGap>; limited: boolean };
  /** Open spend outlier findings (#960), evaluated on the server. */
  spendOutliers?: SpendOutlierFinding[];
  /** Notify rule hits of the last seven days, one row per rule. */
  policyNotices?: AttentionPolicyNotice[];
  /** Classifiers with requests blocked as unavailable in the last hour. */
  classifierStatus?: AttentionClassifierStatus[];
  /** Classifier and sensitive-data blocks of the last seven days. */
  policyBlocks?: AttentionPolicyBlock[];
  mcpFindings?: MCPFinding[];
  /**
   * Resolved requests, for the "Answered, not picked up" lane. Only human
   * items with a non-waiting continuation are read from it.
   */
  answeredItems?: AttentionApproval[];
  /** A report permalink can open its resolved evidence without adding alerts. */
  focusedItemId?: string;
  extensionItems?: PreparedExtensionAttentionItem[];
  /** The account's summary setting. Null for people who may not change it. */
  sessionSummaries?: SessionSummarySetting | null;
  /**
   * The account flow governor (#2542): whether it is on, its active holds
   * and after how many hours one is raised here. Null when it could not be
   * read. A switched-off governor raises nothing, whatever it reports.
   */
  flowGovernor?: Pick<
    GovernorPolicy,
    'enabled' | 'escalate_after_hours' | 'active_holds'
  > | null;
  /**
   * Active dismissals. `undefined` (an older backend without the endpoint)
   * hides nothing and is not an error.
   */
  dismissals?: AttentionDismissalRecord[];
  now?: Date;
}

export const ATTENTION_KIND_META: Record<
  AttentionKind,
  { label: string; plural: string; icon: string; sectionHref: string }
> = {
  delivery_report: {
    label: 'Delivery report',
    plural: 'Delivery report needs you',
    icon: 'exclamation-triangle',
    sectionHref: '/console/delivery-reports',
  },
  approval: {
    label: 'Approval',
    plural: 'Approvals',
    icon: 'shield-check',
    sectionHref: '/console/approvals',
  },
  agent: {
    label: 'Agent',
    plural: 'Agents',
    icon: 'robot',
    sectionHref: '/console/agents',
  },
  flow: {
    label: 'Flow',
    plural: 'Flows',
    icon: 'diagram-3',
    sectionHref: '/console/flows/executions',
  },
  model: {
    label: 'Model',
    plural: 'Models',
    icon: 'cpu',
    sectionHref: '/console/ai-models',
  },
  budget: {
    label: 'Budget',
    plural: 'Budgets',
    icon: 'wallet2',
    sectionHref: '/console/cost/spend',
  },
  spend: {
    label: 'Spend outlier',
    plural: 'Spend outliers',
    icon: 'graph-up-arrow',
    sectionHref: '/console/cost/spend',
  },
  pricing: {
    label: 'Pricing',
    plural: 'Pricing',
    icon: 'tags',
    sectionHref: '/console/cost/spend',
  },
  mcp: {
    label: 'MCP route',
    plural: 'MCP routes',
    icon: 'hdd-network',
    sectionHref: '/console/tools',
  },
  extension: {
    label: 'Extension',
    plural: 'Extensions',
    icon: 'puzzle',
    sectionHref: '/console/attention',
  },
  policy: {
    label: 'Rule notice',
    plural: 'Rule notices',
    icon: 'bell',
    sectionHref: '/console/policies',
  },
};

/** Section order on the Attention page and in the grouped map. */
export const ATTENTION_KIND_ORDER: AttentionKind[] = [
  'approval',
  'delivery_report',
  'agent',
  'flow',
  'model',
  'budget',
  'spend',
  'pricing',
  'policy',
  'mcp',
  'extension',
];

/** The Cost page reads `panel` and scrolls its pricing card into view. */
const PRICING_HREF = '/console/cost/spend?panel=pricing';

const SEVEN_DAYS_MS = 7 * 24 * 60 * 60 * 1000;
const FOURTEEN_DAYS_MS = 14 * 24 * 60 * 60 * 1000;

function formatUsd(value: number | null | undefined): string {
  return `$${Number(value || 0).toFixed(2)}`;
}

function timestampOf(value: string | null | undefined): number {
  if (!value) return 0;
  const parsed = parseUTCDate(value).getTime();
  return Number.isNaN(parsed) ? 0 : parsed;
}

function joinReasons(reasons: string[]): string {
  return reasons.filter(Boolean).join(' · ');
}

function approvalItems(
  approvals: AttentionApproval[],
  now: Date
): AttentionItem[] {
  return approvals
    .filter(
      (approval) =>
        (!approval.status || approval.status === 'pending') &&
        // Already answered by this user: the rest is up to other approvers.
        !approval.my_decision
    )
    .map((approval) => {
      const subject = visibleLine(
        approval.summary || callLabel(approval) || 'Approval request'
      );
      const title = approval.is_question ? `Question: ${subject}` : subject;
      // The server-resolved name first: `managed_agent_name` is denormalized
      // and empty on rows whose agent was only ever known by its id.
      const requester =
        approval.agent?.name ||
        approval.managed_agent_name ||
        approval.flow_execution?.flow_name ||
        approval.flow_name ||
        '';
      // "pending 7w", never a bare date: an approval that has been waiting
      // seven weeks reads as urgent, "7/13/2026" reads as a log line.
      const elapsed = approval.requested_at
        ? formatRelativeTime(approval.requested_at, now, {
            maxRelativeDays: Infinity,
            withSuffix: false,
          })
        : '';
      const waiting = !elapsed
        ? ''
        : elapsed === 'just now'
          ? 'just requested'
          : `pending ${elapsed}`;
      const humanItem = humanItemRef(approval);
      const stopped = isAbandoned(approval);
      const detail = joinReasons([
        requester,
        stopped ? NO_LONGER_WAITING : '',
        waiting,
      ]);
      return {
        id: `approval:${approval.id}`,
        kind: 'approval' as const,
        title: humanItem ? humanItem.question : title,
        // Approvals keep their red dot; a human item is amber: it needs a
        // person, it is not a failure.
        severity:
          humanItem || stopped ? ('warning' as const) : ('critical' as const),
        detail,
        href: `/console/approval/${approval.id}`,
        at: approval.requested_at || null,
        fingerprint: `requested:${approval.requested_at || ''}`,
        // Somebody is waiting for an answer: an approval can be decided, not
        // silenced.
        dismissable: false,
        approval: {
          id: approval.id,
          ...(approval.require_reason && { requireReason: true }),
          toolName: callLabel(approval) || subject,
          requester,
          // The window bounds nothing once the agent has gone.
          expiresAt: stopped ? null : approval.expires_at || null,
          isQuestion: approval.is_question === true,
          ...(approval.argument_changes?.length && {
            changes: approval.argument_changes,
            history: approval.argument_history,
          }),
          attribution: {
            agent: approval.agent,
            api_key: approval.api_key,
            session: approval.session,
            flow_execution: approval.flow_execution,
            managed_agent_id: approval.managed_agent_id,
            managed_agent_name: approval.managed_agent_name,
            api_key_id: approval.api_key_id,
            runtime_session_id: approval.runtime_session_id,
            execution_id: approval.execution_id,
            tool_args: approval.tool_args,
          },
          ...(humanItem ? { humanItem } : {}),
        },
      };
    });
}

function stringOrNull(value: unknown): string | null {
  return typeof value === 'string' && value.trim() !== '' ? value : null;
}

function recordOf(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

/**
 * The human-item part of an API row, or undefined for an approval or a
 * question filed without a kind. Those rows render exactly as before.
 */
export function humanItemRef(
  approval: AttentionApproval
): HumanItemRef | undefined {
  const kind = approval.item_kind;
  if (kind !== 'decide' && kind !== 'act' && kind !== 'provide') {
    return undefined;
  }
  const args = recordOf(approval.tool_args);
  const continuation = recordOf(args.continuation);
  const options = Array.isArray(args.options)
    ? args.options.filter(
        (option): option is string => typeof option === 'string'
      )
    : [];
  return {
    kind,
    question:
      stringOrNull(args.question) ||
      approval.question ||
      approval.summary ||
      callLabel(approval) ||
      'Question',
    options,
    allowFreeText: args.allow_free_text !== false,
    effectiveUrgency: approval.effective_urgency || null,
    dueAt: approval.due_at || null,
    repoKey: approval.repo_key || null,
    blocks: stringOrNull(args.blocks),
    source: stringOrNull(args.source),
    defaultOption: stringOrNull(args.default_option),
    continuationMode: stringOrNull(continuation.mode) || 'waiting',
    brief: stringOrNull(continuation.brief),
  };
}

export type NeedsYouLaneKey = 'waiting' | 'decisions' | 'todo' | 'answered';

/** Rows drawn per lane; the rest are a count. */
export const NEEDS_YOU_LANE_LIMIT = 5;

export const NEEDS_YOU_LANE_TITLES: Record<NeedsYouLaneKey, string> = {
  waiting: 'Waiting now',
  decisions: 'Decisions',
  todo: 'To do',
  answered: 'Answered, not picked up',
};

/** An answered human item the asking agent has not collected yet. */
export interface NeedsYouAnsweredRow {
  id: string;
  /** Dismissal fingerprint: a new answer brings the row back. */
  fingerprint: string;
  question: string;
  answer: string;
  /** "answered in terminal, unverified", "default applied …", or a name. */
  provenance: string;
  brief: string | null;
  blocks: string | null;
  repoKey: string | null;
  resolvedAt: string | null;
  /** The API flagged the delivery as stale; the row can be dismissed. */
  stale: boolean;
}

export interface NeedsYouLane<T> {
  key: NeedsYouLaneKey;
  title: string;
  /** At most NEEDS_YOU_LANE_LIMIT rows. */
  rows: T[];
  total: number;
  /** Rows not drawn: `total - rows.length`. */
  more: number;
}

export interface NeedsYouSection {
  /** Non-empty open lanes in order: waiting, decisions, to do. */
  open: NeedsYouLane<AttentionItem>[];
  /** The answered lane, or null when it is empty. */
  answered: NeedsYouLane<NeedsYouAnsweredRow> | null;
  /** Items a person has something to do with (the open lanes). */
  count: number;
}

/** Which open lane an attention item belongs to; null for non-approvals. */
export function needsYouLaneOf(item: AttentionItem): NeedsYouLaneKey | null {
  if (item.policyProposal) return 'decisions';
  if (item.kind !== 'approval' || !item.approval) return null;
  const human = item.approval.humanItem;
  if (!human || human.effectiveUrgency === 'now') return 'waiting';
  return human.kind === 'decide' ? 'decisions' : 'todo';
}

/** Earliest due date first, undated last, then items that block something. */
function compareByDueThenBlocks(
  left: AttentionItem,
  right: AttentionItem
): number {
  const l = left.approval?.humanItem;
  const r = right.approval?.humanItem;
  const lDue = l?.dueAt ? timestampOf(l.dueAt) : null;
  const rDue = r?.dueAt ? timestampOf(r.dueAt) : null;
  if (lDue !== rDue) {
    if (lDue === null) return 1;
    if (rDue === null) return -1;
    return lDue - rDue;
  }
  const lBlocks = l?.blocks || '';
  const rBlocks = r?.blocks || '';
  if (!lBlocks !== !rBlocks) return lBlocks ? -1 : 1;
  return lBlocks.localeCompare(rBlocks);
}

/** Dismissal id of an answered row; never collides with `approval:<id>`. */
export function answeredItemId(approvalId: string): string {
  return `answered:${approvalId}`;
}

function answeredItemFingerprint(approval: AttentionApproval): string {
  return `resolved:${approval.resolved_at || ''}`;
}

/** Who or what answered, in the words the row shows. */
export function answerProvenance(approval: AttentionApproval): string {
  // defaulted_at stays set when a person overrules the default, so only
  // answered_via says whether the default is still the answer.
  if (approval.answered_via === 'default') {
    const at = approval.defaulted_at || approval.resolved_at;
    // The date only: the row is about which answer, not when to the second.
    const said = 'no answer, default applied';
    return at ? `${said} ${at.slice(0, 10)}` : said;
  }
  if (approval.answered_via === 'terminal') {
    return 'answered in terminal, unverified';
  }
  if (approval.answered_by) return approval.answered_by;
  return approval.answered_via
    ? `answered in ${approval.answered_via}`
    : 'answered';
}

/**
 * Whether the backend delivers this answer to a later session, mirroring
 * `answer_is_owed` in the backend: a `resume` item, every default applied at
 * a due date and every correction to a default, and a `waiting` item whose caller is gone or
 * that the CLI bridge showed in a dialog. A `record` item is only recorded.
 */
export function answerIsOwed(
  approval: AttentionApproval,
  human: HumanItemRef
): boolean {
  if (approval.status !== 'approved' && approval.status !== 'declined') {
    return false;
  }
  // A default at the end of the call's window was read by its caller.
  if (
    approval.defaulted_at &&
    !(
      approval.answered_via === 'default' &&
      approval.timeout_decision === 'approve'
    )
  )
    return true;
  if (human.continuationMode === 'resume') return true;
  if (human.continuationMode !== 'waiting') return false;
  const ruleContext = recordOf(approval.rule_context);
  return (
    Boolean(ruleContext.caller_stopped_at) ||
    (approval.dialog_shown !== null && approval.dialog_shown !== undefined)
  );
}

function answerText(approval: AttentionApproval): string {
  if (approval.approver_comment) return approval.approver_comment;
  const structured = (approval as { structured_answer?: unknown })
    .structured_answer;
  if (structured) return JSON.stringify(structured);
  return approval.status === 'declined' ? 'Skipped' : '';
}

function lane<T>(key: NeedsYouLaneKey, all: T[]): NeedsYouLane<T> {
  const rows = all.slice(0, NEEDS_YOU_LANE_LIMIT);
  return {
    key,
    title: NEEDS_YOU_LANE_TITLES[key],
    rows,
    total: all.length,
    more: all.length - rows.length,
  };
}

/**
 * The "Needs you" lanes. The open lanes are cut from the same attention items
 * the Overview strip counts, so the two cannot disagree. Answered items are
 * shown but not counted: nobody has anything left to do with them.
 */
export function deriveNeedsYou(
  items: AttentionItem[],
  answeredItems: AttentionApproval[],
  dismissals: AttentionDismissalRecord[] = [],
  now: Date = new Date()
): NeedsYouSection {
  const dismissedIds = new Map(
    dismissals.map((dismissal) => [dismissal.item_id, dismissal])
  );
  const byLane: Record<'waiting' | 'decisions' | 'todo', AttentionItem[]> = {
    waiting: [],
    decisions: [],
    todo: [],
  };
  for (const item of items) {
    const key = needsYouLaneOf(item);
    if (key && key !== 'answered') byLane[key].push(item);
  }
  // Waiting keeps the expiry order sortAttentionItems already gave it.
  byLane.decisions.sort(compareByDueThenBlocks);
  byLane.todo.sort(compareByDueThenBlocks);
  const open = (['waiting', 'decisions', 'todo'] as const)
    .filter((key) => byLane[key].length > 0)
    .map((key) => lane(key, byLane[key]));

  const answered: NeedsYouAnsweredRow[] = [];
  for (const approval of answeredItems) {
    const human = humanItemRef(approval);
    if (!human || approval.picked_up_at) continue;
    if (!answerIsOwed(approval, human)) continue;
    const id = answeredItemId(approval.id);
    const fingerprint = answeredItemFingerprint(approval);
    const dismissal = dismissedIds.get(id);
    if (dismissal && dismissalHidesFingerprint(dismissal, fingerprint, now)) {
      continue;
    }
    answered.push({
      id: approval.id,
      fingerprint,
      question: human.question,
      answer: answerText(approval),
      provenance: answerProvenance(approval),
      brief: human.brief,
      blocks: human.blocks,
      repoKey: human.repoKey,
      resolvedAt: approval.resolved_at || null,
      stale: approval.delivery_stale === true,
    });
  }
  answered.sort(
    (left, right) =>
      timestampOf(right.resolvedAt) - timestampOf(left.resolvedAt)
  );

  return {
    open,
    answered: answered.length > 0 ? lane('answered', answered) : null,
    count: open.reduce((sum, entry) => sum + entry.total, 0),
  };
}

function latestSessionForAgent(
  agent: ManagedAgentSummary,
  sessions: RuntimeSessionSummary[]
): RuntimeSessionSummary | undefined {
  return sessions
    .filter((session) => sessionBelongsToAgent(session, agent))
    .sort(
      (left, right) =>
        timestampOf(right.last_activity_at || right.started_at) -
        timestampOf(left.last_activity_at || left.started_at)
    )[0];
}

function agentItems(
  agents: ManagedAgentSummary[],
  sessions: RuntimeSessionSummary[],
  now: Date
): AttentionItem[] {
  const items: AttentionItem[] = [];
  for (const agent of agents) {
    if (
      agent.lifecycle_state === 'suspended' ||
      agent.lifecycle_state === 'decommissioned'
    ) {
      continue;
    }
    const reasons: string[] = [];
    const evidence: AttentionAgentReason[] = [];
    const agentHref = `/console/agents/${agent.id}`;
    if (agent.live_validation_status === 'failed') {
      reasons.push('Live check failed');
      const checkedAt = agent.last_validated_at
        ? formatRelativeTime(agent.last_validated_at, now)
        : 'unknown';
      evidence.push({
        text: `Last check ${checkedAt}: the agent's credentials did not pass a live call through the gateway.`,
        action: { label: 'Open agent', href: agentHref },
      });
    }
    // Only `incomplete` is a problem. `mcp_proxy_only` and `gateway_only` are
    // configurations someone chose, and an agent that has not run for weeks
    // is not a fault: neither ever reaches this list.
    if (agent.onboarding_state === 'incomplete') {
      reasons.push('Not connected');
      // `agent_kind` is what the product is; older rows only carry the
      // transport they connected with, which is the same token for every kind
      // the CLI onboards.
      if (
        isCliOnboardableAgentKind(agent.agent_kind || agent.session_source_type)
      ) {
        evidence.push({
          text: 'Onboarding never completed. Onboard it on the machine it runs on, or remove it.',
          command: `preloop agents onboard ${shellQuote(
            agent.display_name || agent.id
          )}`,
          action: { label: 'Open agent', href: agentHref },
        });
      } else {
        // A custom or SDK-integrated agent is not something the CLI can find
        // on a machine, so the onboarding command would fail. What its owner
        // can do is start it, remove it, or say it is expected.
        evidence.push({
          text: 'Custom agents are started by you. Start it where it runs, remove it if it is gone, or dismiss this if it is expected.',
          action: { label: 'Open agent', href: agentHref },
          removeAgent: { id: agent.id, name: agent.display_name || agent.id },
        });
      }
    }
    const latestSession = latestSessionForAgent(agent, sessions);
    const failedRequests = latestSession?.failed_requests || 0;
    if (failedRequests > 0) {
      reasons.push(
        `${failedRequests} failed request${
          failedRequests === 1 ? '' : 's'
        } in last session`
      );
      const total = latestSession?.total_requests || failedRequests;
      const startedAt = latestSession?.started_at
        ? formatRelativeTime(latestSession.started_at, now)
        : 'recently';
      evidence.push({
        text: `${failedRequests} of ${total} requests failed in the session started ${startedAt}.`,
        action: latestSession
          ? {
              label: 'Open session',
              href: `/console/runtime-sessions?sessionId=${latestSession.id}`,
            }
          : undefined,
      });
    }
    if (reasons.length === 0) {
      continue;
    }
    items.push({
      id: `agent:${agent.id}`,
      kind: 'agent',
      severity: 'warning',
      title: agent.display_name || agent.id,
      detail: joinReasons(reasons),
      href: agentHref,
      at:
        latestSession?.last_activity_at ||
        latestSession?.started_at ||
        agent.last_seen_at ||
        null,
      // A new validation result, an onboarding that finally completed, or a
      // fresh batch of failed requests changes this and brings a dismissed
      // agent back.
      fingerprint: `${agent.onboarding_state}|${
        agent.live_validation_status
      }|${agent.last_validated_at || ''}|${
        latestSession?.id ?? 'none'
      }:${failedRequests}`,
      dismissable: true,
      evidence: { agentReasons: evidence },
    });
  }
  return items;
}

/**
 * One item per governor hold that has lasted longer than the policy's
 * `escalate_after_hours` (#2542). The fingerprint is the hold's start, so a
 * dismissal lasts for this hold only: when the flow is released the item
 * goes, and the next hold raises a new one. No escalation hours, no items.
 */
function governorHoldItems(
  governor: AttentionInputs['flowGovernor'],
  now: Date
): AttentionItem[] {
  if (!governor?.enabled) return [];
  const hours = governor.escalate_after_hours;
  if (hours === null || hours === undefined || !(hours > 0)) return [];
  const cutoff = now.getTime() - hours * 60 * 60 * 1000;
  return (governor?.active_holds || [])
    .filter(
      (hold) =>
        Boolean(hold.flow_id && hold.held_since) &&
        timestampOf(hold.held_since) <= cutoff
    )
    .map((hold) => ({
      id: `governor-hold:${hold.flow_id}`,
      kind: 'flow' as const,
      severity: 'warning' as const,
      title: hold.flow_name || 'Unnamed flow',
      detail: joinReasons([
        governorHeldLine({
          governor: hold.governor || { held_by: hold.held_by },
          since: hold.held_since,
        }),
        `held for ${formatRelativeTime(hold.held_since as string, now, {
          maxRelativeDays: Infinity,
          withSuffix: false,
        })}`,
      ]),
      href: `/console/flows/${encodeURIComponent(hold.flow_id)}`,
      at: hold.held_since as string,
      fingerprint: hold.held_since as string,
      dismissable: true,
      evidence: { flowId: hold.flow_id },
    }));
}

/**
 * One item per flow, not per run: a flow that fails on every trigger produced
 * seven identical rows and pushed everything else off the page. The count and
 * the age of the oldest failure carry the same information in one row.
 */
function flowItems(
  executions: AttentionFlowExecution[],
  now: Date
): AttentionItem[] {
  const cutoff = now.getTime() - SEVEN_DAYS_MS;
  const recentFailures = executions
    .filter((execution) => execution.status === 'FAILED')
    .filter((execution) => {
      const startedAt = execution.start_time || execution.started_at;
      return Boolean(startedAt) && timestampOf(startedAt) >= cutoff;
    });

  const groups = new Map<
    string,
    { flowId: string | null; name: string; runs: AttentionFlowExecution[] }
  >();
  for (const execution of recentFailures) {
    const name = execution.flow_name || 'Unnamed flow';
    const key = execution.flow_id || `name:${name}`;
    const group = groups.get(key) || {
      flowId: execution.flow_id || null,
      name,
      runs: [] as AttentionFlowExecution[],
    };
    group.runs.push(execution);
    groups.set(key, group);
  }

  return Array.from(groups.entries()).map(([key, group]) => {
    const runs = [...group.runs].sort(
      (left, right) =>
        timestampOf(right.start_time || right.started_at) -
        timestampOf(left.start_time || left.started_at)
    );
    const latest = runs[0];
    const oldest = runs[runs.length - 1];
    const latestStart = (latest.start_time || latest.started_at) as string;
    const oldestStart = (oldest.start_time || oldest.started_at) as string;
    const duration = formatDurationBetween(latestStart, latest.end_time, now);

    const span = formatRelativeTime(oldestStart, now, {
      maxRelativeDays: Infinity,
      withSuffix: false,
    });
    // What the count is made of: "5 failed: 3 model transient, 2 no
    // confirmation" is a different morning than "5 failed: 5 runner conflict".
    // Empty on servers that do not categorise, and the sentence falls back to
    // the count it had before.
    const breakdown = failureCategoryBreakdown(runs.map(runCause));
    const singleCategory = failureCategoryLabel(runCause(latest));
    const detail =
      runs.length === 1
        ? joinReasons([
            singleCategory ? `Failed: ${singleCategory}` : 'Failed',
            formatRelativeTime(latestStart, now),
            duration,
          ])
        : joinReasons([
            breakdown
              ? `${runs.length} failed: ${breakdown}`
              : `${runs.length} failed runs in ${
                  span === 'just now' ? '1m' : span
                }`,
            `latest ${formatRelativeTime(latestStart, now)}`,
            duration,
          ]);

    // A single failure opens the run itself; a group opens the failed runs of
    // that flow, which is what the count is about.
    const href =
      runs.length === 1 || !group.flowId
        ? `/console/flows/executions/${latest.id}`
        : `/console/flows/executions?flow_id=${encodeURIComponent(
            group.flowId
          )}&status=FAILED`;

    const failedRuns: AttentionFailedRun[] = runs.map((run) => {
      const startedAt = run.start_time || run.started_at || null;
      return {
        id: run.id,
        startedAt,
        durationText: startedAt
          ? formatDurationBetween(startedAt, run.end_time, now)
          : '',
        errorMessage: (run.error_message || '').trim(),
        subject: run.trigger_subject || null,
        subjectUrl: run.trigger_subject_url || null,
        failureCategory: runCause(run),
      };
    });

    return {
      id: `flow:${key}`,
      kind: 'flow' as const,
      severity: 'warning' as const,
      title: group.name,
      detail,
      href,
      at: latestStart,
      // The newest failed run: one more failure un-dismisses the flow.
      fingerprint: `run:${latest.id}`,
      dismissable: true,
      evidence: {
        failedRuns,
        mostCommonError: mostCommonError(failedRuns),
        flowId: group.flowId,
      },
    };
  });
}

/**
 * "Failed to start agent Job: (409) Conflict (5 of 5)": when every run died the
 * same way there is one thing to fix, and saying so saves reading five rows.
 */
function mostCommonError(
  runs: AttentionFailedRun[]
): { message: string; count: number; total: number } | undefined {
  const counts = new Map<string, number>();
  for (const run of runs) {
    const message = errorHeadline(run.errorMessage);
    if (!message) continue;
    counts.set(message, (counts.get(message) || 0) + 1);
  }
  if (counts.size === 0) {
    return undefined;
  }
  const [message, count] = Array.from(counts.entries()).sort(
    (left, right) => right[1] - left[1]
  )[0];
  return { message, count, total: runs.length };
}

/** Errors arrive with stack traces attached; the row shows the first line. */
export function firstLine(text: string | null | undefined): string {
  return (text || '').split('\n')[0].trim();
}

/**
 * Log plumbing at the head of a line: `timestamp=2026-09-03T19:32:45.726Z`
 * and `level=error`, quoted or bare. Runners hand the executor a logfmt line,
 * so the error a run recorded often starts with the two fields that say the
 * least: the timestamp is already in the Started column and the level is
 * always "error" on a failed run.
 */
const LOG_PREFIX_TOKEN =
  /^(?:timestamp|time|ts|level|lvl|severity)=(?:"[^"]*"|'[^']*'|\S*)\s*/i;

/** Strip the leading logfmt plumbing from one line. */
export function stripLogPrefix(text: string | null | undefined): string {
  let rest = (text || '').trim();
  let previous = '';
  while (rest && rest !== previous) {
    previous = rest;
    rest = rest.replace(LOG_PREFIX_TOKEN, '').trim();
  }
  return rest;
}

/** Prefer terminal verification/errors, then meaningful text, over startup notices. */
export function errorHeadline(text: string | null | undefined): string {
  const lines = (text || '').split('\n').map(stripLogPrefix).filter(Boolean);
  const terminal =
    lines.find((line) => /^Verification (?:failed|blocked):/i.test(line)) ||
    lines.find((line) => /^(?:ERROR:|FATAL:)/i.test(line));
  if (terminal) return terminal;
  const useful = lines.find(
    (line) => !/^(?:[A-Z][A-Z0-9_]*=|Wrote git recovery artifacts\b)/.test(line)
  );
  if (useful) return plainFailure(useful);
  return firstLine(text);
}

/**
 * How gateway failures are grouped into one item: by the alias the failing
 * call carried, falling back to the provider.
 *
 * Exported because the Models page and the model detail page have to arrive
 * at the same item id from a usage summary rather than from a list of
 * failures. Two spellings of this rule would mean a dismissal made on one
 * page is invisible on the others, which is the bug this exists to prevent.
 */
export function modelAttentionKey(
  modelAlias: string | null | undefined,
  providerName: string | null | undefined
): string {
  return modelAlias || providerName || 'Unknown model';
}

/** The attention item id for one model's gateway failures. */
export function modelAttentionItemId(
  modelAlias: string | null | undefined,
  providerName: string | null | undefined
): string {
  return `model:${modelAttentionKey(modelAlias, providerName)}`;
}

/**
 * Why a model item is showing: its newest failure. One more failure after a
 * dismissal changes this and brings the item back.
 */
export function modelAttentionFingerprint(
  lastFailureAt: string | null | undefined
): string {
  return `last:${lastFailureAt || ''}`;
}

/**
 * The attention item id for one model's unpriced requests, keyed by the same
 * alias as the failure item so the Models page, the detail page and the inbox
 * all write and read the same row.
 */
export function unpricedModelAttentionItemId(
  modelAlias: string | null | undefined,
  providerName: string | null | undefined
): string {
  return `model-unpriced:${modelAttentionKey(modelAlias, providerName)}`;
}

/**
 * Why an unpriced-model item is showing: the model itself, and nothing about
 * when it last ran. Stable on purpose, and the opposite of the failure
 * fingerprint. "This model is unpriced by design" stays true when one more
 * unpriced request arrives, so a new request must not resurface the marker;
 * only a price (which stops the item being derived) or Restore ends it.
 */
export function unpricedModelAttentionFingerprint(
  modelAlias: string | null | undefined,
  providerName: string | null | undefined
): string {
  return `unpriced:${modelAttentionKey(modelAlias, providerName)}`;
}

/** What clears an unpriced model for good, said the same way on every surface. */
export const UNPRICED_MODEL_FIX_HINT =
  'Set a price on the model, then "Apply to past usage" on its detail page ' +
  'to reprice the requests already recorded; without that they keep counting ' +
  'until they age out of the 30 day window.';

/**
 * Has somebody declared this model's unpriced requests expected (or snoozed
 * the question), and does that declaration still hold?
 *
 * Exported so the Models page and the model detail page decide it the same
 * way the inbox does, from the same stored row.
 */
export function unpricedModelIsMarked(
  dismissals: readonly AttentionDismissalRecord[] | null | undefined,
  modelAlias: string | null | undefined,
  providerName: string | null | undefined,
  now: Date
): boolean {
  const itemId = unpricedModelAttentionItemId(modelAlias, providerName);
  const dismissal = (dismissals || []).find(
    (candidate) => candidate.item_id === itemId
  );
  if (!dismissal) {
    return false;
  }
  return dismissalHidesFingerprint(
    dismissal,
    unpricedModelAttentionFingerprint(modelAlias, providerName),
    now
  );
}

/** One item while failures keep session summaries off, as in the Inbox. */
function summaryItems(
  setting: SessionSummarySetting | null | undefined
): AttentionItem[] {
  if (!setting?.can_edit || setting.enabled || !setting.auto_disabled)
    return [];
  const reason = setting.off_reason ?? '';
  return [
    {
      id: 'session_summaries:off',
      kind: 'model',
      severity: 'warning',
      title: 'Session summaries turned themselves off',
      detail: reason.charAt(0).toUpperCase() + reason.slice(1),
      href: SESSION_SUMMARIES_HREF,
      at: setting.off_since,
      // Another switch-off after a dismissal shows the item again.
      // The same text as the Inbox row, so one dismissal covers both.
      fingerprint: `off:${timestampOf(setting.off_since)}`,
      dismissable: true,
    },
  ];
}

function modelItems(
  failures: GatewayUsageSearchResultItem[],
  now: Date
): AttentionItem[] {
  const groups = new Map<
    string,
    {
      count: number;
      lastAt: string | null;
      modelId: string | null;
      failures: GatewayUsageSearchResultItem[];
    }
  >();
  for (const failure of failures) {
    if (failure.outcome === 'success') {
      continue;
    }
    const key = modelAttentionKey(failure.model_alias, failure.provider_name);
    const existing = groups.get(key) || {
      count: 0,
      lastAt: null as string | null,
      modelId: null as string | null,
      failures: [] as GatewayUsageSearchResultItem[],
    };
    existing.count += 1;
    existing.failures.push(failure);
    if (timestampOf(failure.timestamp) > timestampOf(existing.lastAt)) {
      existing.lastAt = failure.timestamp;
    }
    const modelId = (failure as { ai_model_id?: string | null }).ai_model_id;
    if (!existing.modelId && modelId) {
      existing.modelId = modelId;
    }
    groups.set(key, existing);
  }

  return Array.from(groups.entries()).map(([key, group]) => ({
    id: modelAttentionItemId(key, null),
    kind: 'model' as const,
    severity: 'warning' as const,
    title: key,
    detail: joinReasons([
      `${group.count} failed request${group.count === 1 ? '' : 's'}`,
      group.lastAt ? `last ${formatRelativeTime(group.lastAt, now)}` : '',
    ]),
    href: group.modelId
      ? `/console/ai-models/${group.modelId}`
      : '/console/ai-models',
    at: group.lastAt,
    // The newest failure: another one after a dismissal shows the model again.
    fingerprint: modelAttentionFingerprint(group.lastAt),
    dismissable: true,
    evidence: {
      modelFailures: [...group.failures]
        .sort(
          (left, right) =>
            timestampOf(right.timestamp) - timestampOf(left.timestamp)
        )
        .slice(0, 5)
        .map((failure) => ({
          at: failure.timestamp || null,
          statusCode: failure.status_code ?? null,
          excerpt: firstLine(failure.excerpt),
          sessionId: failure.runtime_session_id || null,
        })),
    },
  }));
}

function budgetScopeName(policy: BudgetPolicy): string {
  if (policy.subject_type === 'global' || policy.subject_type === 'account') {
    return 'Global';
  }
  if (policy.subject_type === 'ai_model') {
    return policy.model_alias || 'Model';
  }
  if (policy.subject_type === 'managed_agent') {
    return 'Agent';
  }
  return policy.subject_type.replace(/_/g, ' ');
}

function budgetItems(policies: BudgetPolicy[]): AttentionItem[] {
  const items: AttentionItem[] = [];
  for (const policy of policies) {
    const spend = policy.current_spend_usd;
    if (typeof spend !== 'number') {
      continue;
    }
    const hardLimit = policy.hard_limit_usd || 0;
    const softLimit = policy.soft_limit_usd || 0;
    let severity: AttentionSeverity | null = null;
    let detail = '';
    if (hardLimit > 0 && spend >= hardLimit) {
      severity = 'critical';
      detail = `Hard limit reached (${formatUsd(spend)} / ${formatUsd(
        hardLimit
      )})`;
    } else if (softLimit > 0 && spend >= softLimit) {
      severity = 'warning';
      detail = `Soft limit exceeded (${formatUsd(spend)} / ${formatUsd(
        softLimit
      )})`;
    }
    if (!severity) {
      continue;
    }
    items.push({
      id: `budget:${policy.id}`,
      kind: 'budget',
      severity,
      title: `${budgetScopeName(policy)} · ${policy.period}`,
      detail,
      href: '/console/attention#budgets',
      at: policy.period_end || null,
      action: { label: 'Configure limits', event: 'configure-limits' },
      // The next period starts a new conversation about the same limit.
      fingerprint: `${policy.id}|${policy.period_start || ''}`,
      dismissable: true,
      evidence: {
        budget: {
          spendUsd: spend,
          softLimitUsd: softLimit,
          hardLimitUsd: hardLimit,
          period: policy.period,
        },
      },
    });
  }
  return items;
}

/**
 * The part of a `ModelPriceOverride` this module reads. Kept structural so
 * the rules stay a pure function of plain data.
 */
export interface AttentionPriceOverride {
  model_alias?: string | null;
  ai_model_id?: string | null;
  is_active?: boolean | null;
  effective_from?: string | null;
  effective_until?: string | null;
}

/** An alias matches whether or not it carries its provider prefix. */
function aliasKeys(alias: string | null | undefined): string[] {
  const value = (alias || '').trim().toLowerCase();
  if (!value) return [];
  const slash = value.lastIndexOf('/');
  return slash > 0 ? [value, value.slice(slash + 1)] : [value];
}

/**
 * Every alias and model id an in-force override prices. An override that has
 * been switched off, has not started, or has already ended prices nothing.
 */
export function pricedByOverrideKeys(
  overrides: AttentionPriceOverride[] | null | undefined,
  now: Date
): Set<string> {
  const keys = new Set<string>();
  for (const override of overrides || []) {
    if (override.is_active === false) continue;
    if (
      override.effective_from &&
      timestampOf(override.effective_from) > now.getTime()
    ) {
      continue;
    }
    if (
      override.effective_until &&
      timestampOf(override.effective_until) <= now.getTime()
    ) {
      continue;
    }
    for (const key of aliasKeys(override.model_alias)) {
      keys.add(key);
    }
    if (override.ai_model_id) {
      keys.add(override.ai_model_id.toLowerCase());
    }
  }
  return keys;
}

function hasPriceOverride(
  model: GatewayUsageByModel,
  keys: Set<string>
): boolean {
  if (keys.size === 0) return false;
  if (model.ai_model_id && keys.has(model.ai_model_id.toLowerCase())) {
    return true;
  }
  return aliasKeys(model.model_alias).some((key) => keys.has(key));
}

function unpricedModelOf(model: GatewayUsageByModel): AttentionUnpricedModel {
  return {
    alias: model.model_alias || model.provider_name || 'Unknown model',
    provider: model.provider_name || '',
    requests: model.request_count,
    tokens: model.token_usage?.total_tokens || 0,
    lastRequestAt: model.last_request_at || null,
    aiModelId: model.ai_model_id || null,
  };
}

/**
 * A model with no price at all: requests it served carry no cost, not a cost
 * of zero. The summary's aggregate `unpriced_requests` says how many; this
 * says which, which is the part an operator can act on.
 *
 * `unpriced_request_count` distinguishes "nobody knows what this costs" from
 * "this is free", which `estimated_cost === 0` cannot. Servers older than
 * wave 8 do not send it, so there the two collapse back into one warning
 * rather than disappearing, except where an account price override says
 * outright what the model costs: an override of $0 is an answer, and the
 * console asked for a price it had already been given.
 *
 * A model somebody marked "unpriced is expected" (a local model, a flat-rate
 * subscription, a bill settled outside Preloop) is left out entirely: that is
 * an answer too, and repeating the question is how a badge stops being read.
 */
function unpricedRequestsOfModel(
  model: GatewayUsageByModel,
  overrideKeys: Set<string>
): number {
  if (model.request_count <= 0) return 0;
  if (model.unpriced_request_count === undefined) {
    if (hasPriceOverride(model, overrideKeys)) return 0;
    return model.estimated_cost ? 0 : model.request_count;
  }
  return Math.max(0, model.unpriced_request_count);
}

function unpricedModelsOf(
  usageSummary: AccountGatewayUsageSummaryResponse,
  overrideKeys: Set<string>,
  dismissals: readonly AttentionDismissalRecord[],
  now: Date,
  gaps?: ReadonlyMap<string, PriceGap>
): AttentionUnpricedModel[] {
  return (usageSummary.usage_by_model || [])
    .filter((model) => {
      // A legacy zero subtotal alone cannot identify a missing price.
      if (
        model.unpriced_request_count === undefined &&
        !usageSummary.unpriced_requests
      )
        return false;
      if (unpricedRequestsOfModel(model, overrideKeys) <= 0) return false;
      return !unpricedModelIsMarked(
        dismissals,
        model.model_alias,
        model.provider_name,
        now
      );
    })
    .map((model) => ({
      ...unpricedModelOf(model),
      unpriced: model.unpriced_request_count,
      gap:
        model.model_alias && model.unpriced_request_count
          ? gaps?.get(model.model_alias)
          : undefined,
    }))
    .sort((left, right) => right.requests - left.requests);
}

/**
 * Requests the account's marked-expected models account for, so the item's
 * "N requests unpriced" counts only the models it still lists. The summary's
 * aggregate covers every model, marked or not.
 *
 * It counts through the same predicate the list filters on, so a marked model
 * that is priced (or priced by an override, on a server that sends no
 * `unpriced_request_count`) contributes nothing: subtracting its traffic would
 * make the count disagree with the models still named.
 */
function markedUnpricedRequestsOf(
  usageSummary: AccountGatewayUsageSummaryResponse,
  overrideKeys: Set<string>,
  dismissals: readonly AttentionDismissalRecord[],
  now: Date
): number {
  return (usageSummary.usage_by_model || []).reduce((total, model) => {
    if (
      !unpricedModelIsMarked(
        dismissals,
        model.model_alias,
        model.provider_name,
        now
      )
    ) {
      return total;
    }
    return total + unpricedRequestsOfModel(model, overrideKeys);
  }, 0);
}

/** Models with token usage that recorded zero cost outside subscriptions. */
function zeroPricedModelsOf(
  usageSummary: AccountGatewayUsageSummaryResponse
): AttentionUnpricedModel[] {
  return (usageSummary.usage_by_model || [])
    .filter((model) => (model.zero_priced_request_count || 0) > 0)
    .map((model) => ({
      ...unpricedModelOf(model),
      requests: model.zero_priced_request_count || 0,
      zeroPriceItemId: model.zero_price_item_id,
      zeroPricedLastAt: model.zero_priced_last_at,
    }))
    .sort((left, right) => right.requests - left.requests);
}

/**
 * "3 models with $0 requests" - low tone, one click to accept. Kept separate from
 * the unpriced item because the fix is different: an unpriced model needs a
 * price, a zero-priced model needs somebody to confirm the zero.
 */
function zeroPricedItem(
  usageSummary: AccountGatewayUsageSummaryResponse,
  dismissals: readonly AttentionDismissalRecord[],
  now: Date
): AttentionItem[] {
  // A model answered on its own in the new Inbox is not asked about again.
  const answers = new Map(dismissals.map((row) => [row.item_id, row]));
  const models = zeroPricedModelsOf(usageSummary).filter((model) => {
    const answer = answers.get(model.zeroPriceItemId ?? '');
    return !(
      answer &&
      dismissalHidesFingerprint(
        answer,
        `zero:${model.alias}`,
        now,
        model.zeroPricedLastAt ?? model.lastRequestAt
      )
    );
  });
  if (models.length === 0) {
    return [];
  }
  return [
    {
      id: 'pricing:zero-priced',
      kind: 'pricing',
      severity: 'low',
      title: `${models.length} model${
        models.length === 1 ? '' : 's'
      } with $0 requests`,
      detail: 'Review recorded costs',
      href: PRICING_HREF,
      at: models[0].lastRequestAt,
      action: { label: 'Review prices', href: PRICING_HREF },
      // A newly zero-priced model reopens the question; the same set does not.
      fingerprint: `zero:${models
        .map((model) => model.alias)
        .sort()
        .join(',')}`,
      dismissable: true,
      quickDismiss: { label: 'Expected', reason: 'expected' },
      evidence: { zeroPricedModels: models },
    },
  ];
}

function pricingItems(
  usageSummary: AccountGatewayUsageSummaryResponse | null | undefined,
  priceOverrides: AttentionPriceOverride[] | null | undefined,
  dismissals: readonly AttentionDismissalRecord[],
  now: Date,
  advice?: AttentionInputs['priceAdvice']
): AttentionItem[] {
  if (!usageSummary) {
    return [];
  }
  const gaps = advice?.gaps;
  const overrideKeys = pricedByOverrideKeys(priceOverrides, now);
  const zeroPriced = zeroPricedItem(usageSummary, dismissals, now);
  const catalog = usageSummary.price_catalog;
  const fetchedAt = catalog?.fetched_at || null;
  const modelCount = catalog?.model_count ?? null;
  const allUnpricedRequests = usageSummary.unpriced_requests || 0;
  // Older summaries have no catalog metadata. Only an explicit empty
  // catalog establishes that no provider price list is loaded.
  const catalogMissing = modelCount === 0 || (!gaps && !catalog);
  const accountModels = unpricedModelsOf(
    usageSummary,
    overrideKeys,
    catalogMissing ? [] : dismissals,
    now,
    gaps
  );
  // Shared model markers still apply independently of personal notices.
  const unpricedRequests = Math.max(
    0,
    allUnpricedRequests -
      markedUnpricedRequestsOf(usageSummary, overrideKeys, dismissals, now)
  );
  const stale =
    Boolean(fetchedAt) &&
    now.getTime() - timestampOf(fetchedAt) > FOURTEEN_DAYS_MS;
  // A personal dismissal removes advice, never requests. A missing reply
  // cannot tell us whether this person has already dismissed a notice.
  const fingerprint = `${accountModels
    .map((model) => model.alias)
    .sort()
    .join(',')} catalog:${fetchedAt ?? 'none'}`;
  // Retain the account entry for Restore even if this reader has also
  // dismissed every individual notice.
  const shared = dismissals.find((row) => row.item_id === 'pricing:catalog');
  const personal =
    gaps !== undefined &&
    allUnpricedRequests > 0 &&
    !(shared && dismissalHidesFingerprint(shared, fingerprint, now));
  const unpricedModels = personal
    ? accountModels.filter((model) => model.gap?.dismissed === false)
    : accountModels;
  const known = accountModels.reduce(
    (count, model) => count + (model.unpriced ?? 0),
    0
  );
  const incomplete =
    personal &&
    (accountModels.some((model) => !model.gap) || known < unpricedRequests);

  const coverage = !incomplete
    ? ''
    : advice?.limited
      ? 'Not all model names fit in one price check. Totals include unchecked requests. Only verified notices have personal actions.'
      : 'Some personal notices could not be verified. Their requests still count toward the total.';

  // Per-model dismissals cannot resolve an account-wide catalog problem.
  if (catalogMissing && allUnpricedRequests > 0) {
    return [
      ...zeroPriced,
      {
        id: 'pricing:catalog',
        kind: 'pricing',
        severity: 'warning',
        title: 'No price catalog loaded',
        detail: joinReasons([
          `Estimated spend is missing for ${allUnpricedRequests} request${
            allUnpricedRequests === 1 ? '' : 's'
          } because no provider price list is loaded.`,
          coverage,
        ]),
        href: PRICING_HREF,
        at: null,
        action: { label: 'Update prices', href: PRICING_HREF },
        fingerprint,
        dismissable: true,
        evidence: {
          catalogMissing: true,
          unpricedRequests: allUnpricedRequests,
          unpricedModels,
        },
      },
    ];
  }

  // A rate can be missing even when no catalog metadata was returned.
  if (unpricedModels.length > 0 || incomplete) {
    const count = new Set(unpricedModels.map((model) => model.alias)).size;
    return [
      ...zeroPriced,
      {
        id: 'pricing:catalog',
        kind: 'pricing',
        severity: 'warning',
        title: incomplete
          ? 'Unpriced requests'
          : personal
            ? `${count} model${count === 1 ? '' : 's'} with unpriced requests`
            : `${count} model${count === 1 ? '' : 's'} without a price`,
        detail: joinReasons([
          unpricedRequests
            ? `${unpricedRequests} request${unpricedRequests === 1 ? '' : 's'} unpriced in total`
            : '',
          stale && fetchedAt
            ? `catalog last updated ${formatRelativeTime(fetchedAt, now)}`
            : '',
          coverage,
          !gaps ? UNPRICED_MODEL_FIX_HINT : '',
          gaps && !personal
            ? 'For editable models, use "Apply to past usage" to update estimates.'
            : '',
        ]),
        href: PRICING_HREF,
        at: fetchedAt,
        action: {
          label: personal ? 'Open pricing' : 'Update prices',
          href: PRICING_HREF,
        },
        fingerprint,
        dismissable: true,
        evidence: { unpricedModels, unpricedRequests },
      },
    ];
  }

  // Neither shape applies but the catalog itself has gone stale.
  if (catalog && stale && fetchedAt) {
    return [
      ...zeroPriced,
      {
        id: 'pricing:catalog',
        kind: 'pricing',
        severity: 'warning',
        title: 'Price catalog',
        detail: `Price catalog stale since ${formatRelativeTime(
          fetchedAt,
          now
        )}`,
        href: PRICING_HREF,
        at: fetchedAt,
        action: { label: 'Update prices', href: PRICING_HREF },
        fingerprint,
        dismissable: true,
        evidence: { unpricedRequests },
      },
    ];
  }
  return zeroPriced;
}

const SEVERITY_RANK: Record<AttentionSeverity, number> = {
  critical: 0,
  warning: 1,
  low: 2,
};

/**
 * Critical first, then warnings, then low; within a tone, most recent first,
 * items without a timestamp last.
 */
export function sortAttentionItems(items: AttentionItem[]): AttentionItem[] {
  return [...items].sort((left, right) => {
    if (left.severity !== right.severity) {
      return SEVERITY_RANK[left.severity] - SEVERITY_RANK[right.severity];
    }
    // A deadline outranks an arrival time: the request that expires first is
    // the one that stops being decidable first.
    const leftExpiry = left.approval?.expiresAt
      ? timestampOf(left.approval.expiresAt)
      : null;
    const rightExpiry = right.approval?.expiresAt
      ? timestampOf(right.approval.expiresAt)
      : null;
    if (leftExpiry !== null || rightExpiry !== null) {
      if (leftExpiry === null) return 1;
      if (rightExpiry === null) return -1;
      if (leftExpiry !== rightExpiry) return leftExpiry - rightExpiry;
    }
    const leftAt = left.at ? timestampOf(left.at) : null;
    const rightAt = right.at ? timestampOf(right.at) : null;
    if (leftAt === null && rightAt === null) return 0;
    if (leftAt === null) return 1;
    if (rightAt === null) return -1;
    return rightAt - leftAt;
  });
}

/**
 * Is this dismissal still hiding something showing for this reason? Same
 * fingerprint, and (for a snooze) not yet expired. Anything else and the item
 * comes back on its own, which is the point: dismissing is "quiet until it
 * changes", not "never tell me again".
 *
 * Exported so pages that derive one item from a summary rather than from the
 * whole inbox (the Models page, the model detail page) match a dismissal by
 * this rule and not by one of their own.
 *
 * The new Inbox also records `*` ("do not tell me again": whatever changes)
 * and `last:<time>` ("fixed": nothing newer than the event the person saw).
 */
export function dismissalHidesFingerprint(
  dismissal: AttentionDismissalRecord,
  fingerprint: string,
  now: Date,
  newestAt?: string | null
): boolean {
  const until =
    newestAt && dismissal.fingerprint.startsWith('last:')
      ? timestampOf(dismissal.fingerprint.slice('last:'.length))
      : NaN;
  if (
    dismissal.fingerprint !== fingerprint &&
    dismissal.fingerprint !== '*' &&
    !(timestampOf(newestAt ?? null) <= until)
  ) {
    return false;
  }
  if (dismissal.snooze_until) {
    return timestampOf(dismissal.snooze_until) > now.getTime();
  }
  return true;
}

function dismissalHides(
  dismissal: AttentionDismissalRecord,
  item: AttentionItem,
  now: Date
): boolean {
  if (
    item.snoozeHidesNewFingerprints &&
    dismissal.snooze_until &&
    timestampOf(dismissal.snooze_until) > now.getTime()
  ) {
    return true;
  }
  return dismissalHidesFingerprint(dismissal, item.fingerprint, now);
}

export function deriveAttentionItems(inputs: AttentionInputs): AttentionResult {
  const now = inputs.now || new Date();
  const dismissals = inputs.dismissals || [];
  const derived: AttentionItem[] = [
    ...(inputs.policyProposals || []).map((proposal): AttentionItem => ({
      id: `approval:policy:${proposal.id}`,
      kind: 'approval',
      severity: 'warning',
      title: 'Rule change',
      detail: proposal.summary.loosens
        ? 'May loosen access'
        : 'Review proposed rules',
      href: '/console/policies?proposal=' + encodeURIComponent(proposal.id),
      at: null,
      fingerprint: proposal.id,
      dismissable: false,
      policyProposal: proposal,
    })),
    ...(inputs.deliveryReports || [])
      .filter((report) => report.proposals.length > 0)
      .map((report): AttentionItem => ({
        id: `delivery_report:${report.id}`,
        kind: 'delivery_report',
        severity: 'warning',
        title: report.projects.join(', ') || 'Delivery report',
        detail: `${report.proposals.length} ${report.proposals.length === 1 ? 'proposal needs' : 'proposals need'} a decision${report.started_at ? ` · ${formatRelativeTime(report.started_at, now)}` : ''}`,
        href: `/console/delivery-reports/${encodeURIComponent(report.id)}#needs-you`,
        at: report.started_at,
        fingerprint: report.fingerprint,
        dismissable: true,
        evidence: { deliveryReport: report },
      })),
    ...approvalItems(inputs.approvals || [], now),
    ...agentItems(inputs.agents || [], inputs.sessions || [], now),
    ...flowItems(inputs.executions || [], now),
    ...governorHoldItems(inputs.flowGovernor, now),
    ...modelItems(inputs.gatewayFailures || [], now),
    ...summaryItems(inputs.sessionSummaries),
    ...budgetItems(inputs.budgetPolicies || []),
    ...spendOutlierItems(inputs.spendOutliers || []),
    ...pricingItems(
      inputs.usageSummary,
      inputs.priceOverrides,
      dismissals,
      now,
      inputs.priceAdvice
    ),
    ...(inputs.mcpFindings || [])
      .filter((finding) => inputs.focusedItemId === `mcp:${finding.id}`)
      .map((finding): AttentionItem => ({
        id: `mcp:${finding.id}`,
        kind: 'mcp',
        severity: finding.state === 'open' ? 'warning' : 'low',
        title:
          finding.state !== 'open'
            ? `MCP inventory finding ${finding.state}`
            : finding.evidence_class === 'observed_call'
              ? 'Observed MCP call needs inventory review'
              : 'Configured MCP route needs inventory review',
        detail: `Inventory approval: ${finding.approval_state}`,
        href: '/console/tools',
        at: finding.first_seen_at,
        fingerprint: finding.id,
        dismissable: false,
        evidence: { mcpFinding: finding },
      })),
    ...policyNoticeItems(inputs.policyNotices || []),
    ...classifierUnavailableItems(inputs.classifierStatus || []),
    ...policyBlockItems(inputs.policyBlocks || []),
    ...(inputs.extensionItems || [])
      .filter((item) => /^\/console(?:[/?#][^\\\x00-\x20]*)?$/.test(item.href))
      .map((item): AttentionItem => ({
        id: item.dismissalId,
        kind: 'extension',
        severity:
          item.fleetFinding?.evidence.reason === 'unapproved'
            ? 'critical'
            : item.fleetFinding?.evidence.reason === 'new_since_baseline'
              ? 'low'
              : item.severity === 'action'
                ? 'warning'
                : 'low',
        title: item.title,
        detail: item.detail,
        href: item.href,
        at: item.opened_at,
        evidence: item.fleetFinding
          ? { fleetFinding: item.fleetFinding }
          : undefined,
        fingerprint: item.fingerprint,
        dismissable: true,
      })),
  ];

  const byItemId = new Map<string, AttentionDismissalRecord>();
  for (const dismissal of dismissals) {
    byItemId.set(dismissal.item_id, dismissal);
  }

  const items: AttentionItem[] = [];
  const dismissed: DismissedAttentionItem[] = [];
  for (const item of derived) {
    const dismissal = byItemId.get(item.id);
    if (item.dismissable && dismissal && dismissalHides(dismissal, item, now)) {
      dismissed.push({ item, dismissal });
      continue;
    }
    items.push(item);
  }

  const sorted = sortAttentionItems(items);
  return {
    items: sorted,
    needsYou: deriveNeedsYou(
      sorted,
      inputs.answeredItems || [],
      dismissals,
      now
    ),
    dismissed: dismissed.sort(
      (left, right) =>
        timestampOf(right.dismissal.created_at) -
        timestampOf(left.dismissal.created_at)
    ),
  };
}

/** Non-empty kinds only, in the canonical section order. */
export function groupAttentionItems(
  items: AttentionItem[]
): Map<AttentionKind, AttentionItem[]> {
  const grouped = new Map<AttentionKind, AttentionItem[]>();
  for (const kind of ATTENTION_KIND_ORDER) {
    const forKind = items.filter((item) => item.kind === kind);
    if (forKind.length > 0) {
      grouped.set(kind, forKind);
    }
  }
  return grouped;
}

/**
 * Where the Overview strip chips point: the Attention page scrolls to this row
 * and tints it briefly. Ids contain `:` and `/` (model aliases), so the id is
 * encoded.
 */
export function attentionItemAnchor(itemId: string): string {
  return `/console/attention#item-${encodeURIComponent(itemId)}`;
}

/**
 * Chip nouns that differ from the section titles: a section can be called
 * "Pricing", but "1 pricing" is not something a reader can say, and
 * lowercasing "MCP routes" printed "mcp routes".
 */
const CHIP_NOUNS: Partial<Record<AttentionKind, [string, string]>> = {
  mcp: ['MCP route to review', 'MCP routes to review'],
  pricing: ['pricing question', 'pricing questions'],
};

/** "2 approvals", "1 agent" - the chip label used by the Attention page. */
export function attentionKindChipLabel(
  kind: AttentionKind,
  count: number
): string {
  const chip = CHIP_NOUNS[kind];
  if (chip) return `${count} ${count === 1 ? chip[0] : chip[1]}`;
  const meta = ATTENTION_KIND_META[kind];
  const noun = count === 1 ? meta.label : meta.plural;
  return `${count} ${noun.toLowerCase()}`;
}
