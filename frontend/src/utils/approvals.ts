import type { ApprovalRequest, ApprovalRuleContext } from '../types';
import { parseUTCDate } from './date';

/**
 * One reading of an approval request's state, shared by the list and the
 * detail page.
 *
 * The backend expires a request with a sweeper, so a row can sit in the
 * database as `pending` long after its `expires_at`. The list already
 * normalised that; the detail page did not, and showed a request that timed
 * out weeks ago as PENDING with live Approve and Deny buttons. Both surfaces
 * now read the clock through these helpers so they cannot disagree.
 */

/** Requests past this margin get the amber countdown: a decision is urgent. */
export const EXPIRING_SOON_MS = 5 * 60 * 1000;

/**
 * The approval-requests list endpoint caps here. A count at this size is a
 * floor, not a total — there may be more waiting past the page.
 */
export const APPROVAL_REQUESTS_PAGE_LIMIT = 100;

/**
 * Label for the post-decision "next waiting" link. When the pending page is
 * full the number is a floor (`100+`), not an authoritative total.
 */
export function formatNextWaitingLabel(
  waitingCount: number,
  fetchedCount: number,
  pageLimit: number = APPROVAL_REQUESTS_PAGE_LIMIT
): string {
  const count =
    fetchedCount >= pageLimit ? `${pageLimit}+` : String(waitingCount);
  return `Next waiting (${count})`;
}

/** True when the request is pending and its expiry (if any) is still ahead. */
export function isUnexpiredPendingRequest(
  request: ApprovalRequest,
  now: number = Date.now()
): boolean {
  if (request.status !== 'pending') {
    return false;
  }
  if (!request.expires_at) {
    return true;
  }
  return parseUTCDate(request.expires_at).getTime() > now;
}

/**
 * True while the request is pending, unexpired and still waits on the
 * signed-in user. A user who already voted (Deny, or Dismiss on a question,
 * on a request other approvers can still decide) is not asked again; the
 * request stays visible to everyone else.
 */
export function awaitsMyDecision(
  request: ApprovalRequest,
  now: number = Date.now()
): boolean {
  return isUnexpiredPendingRequest(request, now) && !request.my_decision;
}

/**
 * The local update after this user's decision. With several approvers the
 * server may record it as a vote and leave the request pending; reporting it
 * as resolved would make the row reappear on the next reload.
 */
export function decisionOutcome(
  decision: 'approved' | 'declined',
  updated: Partial<ApprovalRequest> | null | undefined
): Partial<ApprovalRequest> {
  return {
    ...updated,
    status: updated?.status ?? decision,
    resolved_at: updated?.resolved_at ?? null,
    my_decision: updated?.my_decision ?? decision,
  };
}

/** Explain a recorded decline while the remaining voters can still reach quorum. */
export function pendingDeclineMessage(request: ApprovalRequest): string {
  const expiry = request.expires_at
    ? parseUTCDate(request.expires_at).toLocaleString()
    : null;
  const next = request.remaining_approver
    ? `${request.remaining_approver} can still approve. It closes if they deny too${expiry ? ` or at ${expiry}` : ''}.`
    : `Other approvers can still vote${expiry ? ` until ${expiry}` : ''}.`;
  return `Your denial is recorded. ${next}`;
}

/** True once the request reached a final state (not pending). */
export function isResolvedStatus(status: string | undefined): boolean {
  return (
    status === 'approved' ||
    status === 'declined' ||
    status === 'expired' ||
    status === 'cancelled'
  );
}

/**
 * Returns the request as it should be rendered: a pending request whose
 * expiry has passed reads as not answered, resolved at its expiry.
 */
export function normalizeApprovalRequest(
  request: ApprovalRequest,
  now: number = Date.now()
): ApprovalRequest {
  if (
    request.status !== 'pending' ||
    request.timeout_decision === 'approve' ||
    isUnexpiredPendingRequest(request, now)
  ) {
    return request;
  }
  return {
    ...request,
    status: 'expired',
    resolved_at: request.resolved_at || request.expires_at,
  };
}

/** Milliseconds until the request expires; null when it never does. */
export function millisUntilExpiry(
  request: ApprovalRequest,
  now: number = Date.now()
): number | null {
  if (!request.expires_at) return null;
  return parseUTCDate(request.expires_at).getTime() - now;
}

/** True when the request expires within five minutes (amber countdown). */
export function isExpiringSoon(
  request: ApprovalRequest,
  now: number = Date.now()
): boolean {
  const remaining = millisUntilExpiry(request, now);
  return remaining !== null && remaining > 0 && remaining <= EXPIRING_SOON_MS;
}

/**
 * Splits a list into the requests that still need a decision and everything
 * else. The waiting group is ordered by how soon it expires, so the row that
 * will be lost first sits at the top; requests without an expiry come last.
 * History keeps the newest-first order it arrived in.
 */
export function partitionApprovalRequests(
  requests: ApprovalRequest[],
  now: number = Date.now()
): { waiting: ApprovalRequest[]; history: ApprovalRequest[] } {
  const waiting: ApprovalRequest[] = [];
  const history: ApprovalRequest[] = [];
  for (const request of requests) {
    // A pending request this user already voted on waits on the other
    // approvers, not on this user, so it belongs with the history.
    if (awaitsMyDecision(request, now)) {
      waiting.push(request);
    } else {
      history.push(request);
    }
  }
  waiting.sort((a, b) => {
    // Nobody waits for these any more, so they follow the live requests.
    const stopped = Number(isAbandoned(a)) - Number(isAbandoned(b));
    if (stopped) return stopped;
    const aExpiry = a.expires_at
      ? parseUTCDate(a.expires_at).getTime()
      : Number.POSITIVE_INFINITY;
    const bExpiry = b.expires_at
      ? parseUTCDate(b.expires_at).getTime()
      : Number.POSITIVE_INFINITY;
    return aExpiry - bExpiry;
  });
  return { waiting, history };
}

/**
 * True when the agent that raised this request stopped waiting for it.
 *
 * The call can no longer run, so no surface shows an expiry countdown for
 * it: the window no longer bounds anything the agent is waiting on (#2818).
 */
export function callerStoppedWaiting(request: {
  rule_context?: { caller_stopped_at?: unknown } | null;
}): boolean {
  return !!request.rule_context?.caller_stopped_at;
}

/** Said after the approval of a call that its agent has to ask for again. */
export const NOT_RUN_YET =
  'The call has not run yet: it runs when the agent asks again.';

/** Ends the sentence about an approval that came after the agent had gone. */
export const DID_NOT_RUN = ', did not run. The agent had stopped waiting.';

/** The same request before the decision. */
export const RUNS_WHEN_ASKED =
  'The agent is not waiting on the line. If you approve, the call runs when the agent asks again.';

/** The chip of an approved call that has not run. */
export const NOT_RUN_YET_LABEL = 'Approved, not run yet';

/** The chip of an approved call whose agent had gone. */
export const DID_NOT_RUN_LABEL = 'Approved, did not run';

/** The state of an approved call that has not run, or null. */
export function approvedCallLabel(facts: {
  status: string;
  did_not_run?: boolean;
  awaiting_poll?: boolean;
}): string | null {
  if (facts.status !== 'approved') return null;
  if (facts.did_not_run) return DID_NOT_RUN_LABEL;
  return facts.awaiting_poll ? NOT_RUN_YET_LABEL : null;
}

export const CALL_RUNNING = 'The call is running.';

/** How a call ended, for a request that was let through. */
export const CALL_END: Record<string, string> = {
  executed: 'The call ran.',
  upstream_error: 'The call ran. The server returned an error.',
  failed: 'The call was let through and failed.',
  cancelled: 'The call was cancelled by its caller.',
};

/**
 * True when the agent already has the answer "pending" and still may ask
 * again. Not the same as an agent that stopped waiting: that call never runs.
 */
export function callRunsWhenAsked(
  request: Pick<ApprovalRequest, 'status' | 'awaiting_poll'>
): boolean {
  return (
    !!request.awaiting_poll &&
    (request.status === 'pending' || request.status === 'approved')
  );
}

/** A live approval message, of which the broker may have refused the details. */
export interface LiveApprovalContext {
  rule_context?: ApprovalRequest['rule_context'];
  details_omitted?: boolean;
  caller_state?: {
    caller_left_at?: string | null;
    caller_stopped_at?: string | null;
  } | null;
}

/**
 * The rule context after a live message. A message too large for the broker
 * carries only the caller's state, which renews that part of what is known.
 */
export function liveRuleContext(
  message: LiveApprovalContext,
  known?: ApprovalRequest['rule_context']
): ApprovalRequest['rule_context'] {
  if (!message.details_omitted) return message.rule_context ?? known;
  if (!message.caller_state) return known;
  return {
    ...known,
    ...message.caller_state,
  } as ApprovalRequest['rule_context'];
}

/** What a live message says about a held call, as the server recorded it. */
export interface HeldCallNews {
  id: string;
  /** The part of an Inbox row's evidence that the message renews. */
  evidence: {
    awaiting_poll: boolean;
    /** The caller disconnected. The call waits for the agent to ask again. */
    caller_left: boolean;
    caller_stopped: boolean;
    did_not_run: boolean;
  };
  /** How the call ended, once it has. */
  ended?: string;
}

/** News of a call handed back to its agent, left by it, started or ended. */
export function heldCallNews(message: unknown): HeldCallNews | null {
  const news = message as
    | (Pick<ApprovalRequest, 'status' | 'tool_name'> &
        LiveApprovalContext & {
          type?: string;
          approval_request_id?: string;
          awaiting_poll?: boolean;
          call_state?: string;
        })
    | null;
  if (news?.type !== 'approval_updated' || !news.approval_request_id)
    return null;
  const rule_context = liveRuleContext(news);
  const call = { ...news, rule_context };
  return {
    id: `approval:${news.approval_request_id}`,
    evidence: {
      awaiting_poll: !!news.awaiting_poll,
      caller_left:
        !!news.awaiting_poll &&
        !!(rule_context as { caller_left_at?: unknown } | null)?.caller_left_at,
      caller_stopped: callerStoppedWaiting(call),
      did_not_run: approvedButDidNotRun(call),
    },
    ended: CALL_END[news.call_state ?? ''],
  };
}

/** The sentence kept after a decision, once the call ended or was left. */
export function settledText(text: string, news: HeldCallNews): string {
  if (news.ended) return text.replace(NOT_RUN_YET, news.ended);
  // An answer or a denial says nothing about a call.
  if (!news.evidence.did_not_run || !text.startsWith('Approved ')) return text;
  return text.includes(DID_NOT_RUN) ? text : text.replace(/\.$/, DID_NOT_RUN);
}

/** Approved after the agent had gone: the call never ran. */
export function approvedButDidNotRun(
  request: Pick<ApprovalRequest, 'status' | 'tool_name' | 'rule_context'>
): boolean {
  return (
    request.status === 'approved' &&
    request.tool_name !== 'ask_user' &&
    callerStoppedWaiting(request)
  );
}

/**
 * True for an undecided request that holds nothing up: its agent has gone and
 * the call cannot run. A human item still owes its answer, which the agent
 * collects later, so it is never one of these.
 */
export function isAbandoned(request: {
  status?: string;
  item_kind?: string | null;
  rule_context?: { caller_stopped_at?: unknown } | null;
}): boolean {
  return (
    (!request.status || request.status === 'pending') &&
    !request.item_kind &&
    callerStoppedWaiting(request)
  );
}

/** The pending requests of a session that hold its agent up. */
export function requestsHoldingAgentUp(
  rows: readonly unknown[]
): Array<{ id: string; status: string; requested_at?: string }> {
  return (rows as Array<Partial<ApprovalRequest>>)
    .filter((row) => !isAbandoned(row))
    .map((row) => ({
      id: String(row.id),
      status: String(row.status ?? 'pending'),
      requested_at:
        typeof row.requested_at === 'string' ? row.requested_at : undefined,
    }));
}

/** Status of a pending request whose agent has gone, wherever it is listed. */
export const NO_LONGER_WAITING = 'Agent no longer waiting';

/**
 * Shoelace badge variant for an approval status. One map, so a denied
 * request is red on Approvals, the detail page, Audit, in a session and on
 * a run's timeline. Pending is neutral (DESIGN.md, Chips): a request in
 * flight is a state, not a problem, and green is kept for approved.
 */
export function approvalStatusVariant(
  status: string
): 'primary' | 'success' | 'warning' | 'danger' | 'neutral' {
  switch (status) {
    case 'pending':
      return 'neutral';
    case 'approved':
      return 'success';
    case 'declined':
      return 'danger';
    default:
      // expired, cancelled and anything unknown.
      return 'neutral';
  }
}

/** An unanswered question that ended with the default its agent named. */
export const DEFAULT_APPLIED_LABEL = 'No answer, default applied';

/** How long a person can replace an applied default, as in the backend. */
const DEFAULT_OVERRULE_MS = 7 * 24 * 60 * 60 * 1000;

/** Whether nobody answered this question and its default was applied. */
export function defaultApplied(
  request: Pick<LocalPromptFacts, 'status' | 'auto_approved_reason'>
): boolean {
  return (
    request.status === 'approved' &&
    request.auto_approved_reason === 'question_default'
  );
}

/** Whether a person can still replace the default that was applied. */
export function canOverruleDefault(
  request: ApprovalRequest,
  now: number = Date.now()
): boolean {
  const at = request.defaulted_at || request.resolved_at;
  if (!defaultApplied(request) || !at) return false;
  const age = now - parseUTCDate(at).getTime();
  return age < DEFAULT_OVERRULE_MS;
}

/**
 * The server's sentence about the deadline, with the time of a question's
 * default in the reader's own time zone. Other sentences stay as they are.
 */
export function timeoutNotice(
  notice: string | null | undefined,
  deadline: string | null | undefined,
  now: number = Date.now()
): string {
  if (!notice) return '';
  const said = /^If you do not answer by [\d :-]+ UTC, /.exec(notice);
  if (!said || !deadline) return notice;
  const at = parseUTCDate(deadline);
  if (Number.isNaN(at.getTime())) return notice;
  const sameDay = at.toDateString() === new Date(now).toDateString();
  const when = at.toLocaleString([], {
    ...(sameDay ? {} : { month: 'short', day: 'numeric' }),
    hour: '2-digit',
    minute: '2-digit',
  });
  return `If you do not answer by ${when}, ${notice.slice(said[0].length)}`;
}

/** How a request was approved when no person looked at it. */
export function automaticApproval(reason: string): string {
  if (reason === 'question_default') return 'Nobody answered in time';
  if (reason === 'timeout') return 'Approved at the deadline, nobody answered';
  if (reason === 'bypass') return 'Approved by a bypass, nobody looked at it';
  return 'Approved by a setting, nobody looked at it';
}

/** An unanswered request whose agent asked again at its own prompt. */
export const LOCAL_PROMPT_LABELS = {
  ran: 'Allowed in the terminal',
  unknown: 'Not answered in Preloop',
} as const;

/** Sentence-case label for a status, with `declined` read as denied. */
export function approvalStatusLabel(status: string): string {
  switch (status) {
    case 'pending':
      return 'Pending';
    case 'approved':
      return 'Approved';
    case 'declined':
      return 'Denied';
    case 'expired':
      return 'Not answered';
    case 'cancelled':
      return 'Cancelled';
    default:
      return status;
  }
}

/** Who asks next when nobody answers a request here, or null when it ends. */
export function asksNext(
  request: Pick<LocalPromptFacts, 'rule_context'>
): string | null {
  const context = request.rule_context;
  if (!context?.asked_locally_on_expiry) return null;
  return context.asked_locally_by
    ? 'the agent asks at its own prompt'
    : 'Claude Code asks in its terminal';
}

/**
 * What an expired request says when Claude Code also asked it in its terminal:
 * the call ran, or nobody can tell. Null for every other request.
 */
export function localPromptOutcome(
  request: LocalPromptFacts
): 'ran' | 'unknown' | null {
  if (
    request.status !== 'expired' ||
    !request.rule_context?.asked_locally_on_expiry
  )
    return null;
  return request.rule_context.local_run ? 'ran' : 'unknown';
}

export interface LocalPromptFacts {
  status: string;
  auto_approved_reason?: string | null;
  /** Why it ended without a decision, and who put it away. */
  closed_reason?: string | null;
  dismissed_by?: string | null;
  rule_context?: Partial<
    Pick<
      ApprovalRuleContext,
      'asked_locally_on_expiry' | 'asked_locally_by' | 'local_run'
    >
  > | null;
}

/** Who asked after nobody answered in Preloop, as far as Preloop knows. */
export function localPromptAsker(askedBy: string | null | undefined): string {
  return askedBy
    ? 'The agent asked at its own permission prompt.'
    : 'Claude Code may have asked in its terminal.';
}

/** The status label, except for a prompt Claude Code also asked in its terminal. */
export function approvalOutcomeLabel(request: LocalPromptFacts): string {
  const local = localPromptOutcome(request);
  if (request.closed_reason === 'dismissed')
    return request.dismissed_by
      ? `Dismissed by ${request.dismissed_by}`
      : 'Dismissed';
  if (request.closed_reason === 'session_ended') return 'The session ended';
  if (local) return LOCAL_PROMPT_LABELS[local];
  if (defaultApplied(request)) return DEFAULT_APPLIED_LABEL;
  return approvalStatusLabel(request.status);
}

/** The outcome of a request with what became of its call, as in the Inbox. */
export function approvalStateLabel(
  request: LocalPromptFacts &
    Pick<ApprovalRequest, 'tool_name' | 'rule_context' | 'awaiting_poll'>
): string {
  if (defaultApplied(request)) return DEFAULT_APPLIED_LABEL;
  if (isAbandoned(request as ApprovalRequest)) return NO_LONGER_WAITING;
  return (
    approvedCallLabel({
      status: request.status,
      did_not_run: approvedButDidNotRun(request as ApprovalRequest),
      awaiting_poll: callRunsWhenAsked(request as ApprovalRequest),
    }) ?? approvalOutcomeLabel(request)
  );
}

/** Amber when an approved call has not run; the status colour otherwise. */
export function approvalStateVariant(
  request: Parameters<typeof approvalStateLabel>[0]
): ReturnType<typeof approvalStatusVariant> {
  return request.status !== 'approved' ||
    approvalStateLabel(request) === approvalOutcomeLabel(request)
    ? approvalStatusVariant(request.status)
    : 'warning';
}

/** Attribute decisions only to affirmative evidence stored on the request. */
export function approvalDecisionCause(request: ApprovalRequest): {
  label: string;
  decider: string | null;
  description: string;
} {
  if (request.auto_approved_reason === 'timeout') {
    return {
      label: 'Approved at timeout',
      decider: 'Preloop',
      description:
        'Preloop approved this call automatically when the timer ended.',
    };
  }
  if (request.auto_approved_reason === 'question_default') {
    return {
      label: DEFAULT_APPLIED_LABEL,
      decider: 'Preloop',
      description:
        'Nobody answered in time, so the agent went ahead with its default. No person approved it.',
    };
  }
  const causes: Record<string, { label: string; decider: string }> = {
    native_tool_approvals_off: {
      label: 'Native approvals off',
      decider: 'the native tool approvals setting (Off)',
    },
    claude_code_prompts_auto: {
      label: 'Approved automatically',
      decider: "the setting for Claude Code's own prompts",
    },
    bypass: { label: 'Time-boxed bypass', decider: 'a time-boxed bypass' },
    flow_approval_policy: {
      label: 'Rule',
      decider: "the flow's auto-approval rule",
    },
  };
  if (request.auto_approved_reason) {
    const cause = causes[request.auto_approved_reason];
    return cause
      ? {
          ...cause,
          description: `Auto-approved by ${cause.decider}. No person reviewed this call.`,
        }
      : {
          label: 'Automatic decision',
          decider: 'an automatic decision',
          description: `Recorded reason: ${request.auto_approved_reason}. No person reviewed this call.`,
        };
  }
  if (request.decided_by_ai)
    return {
      label: 'AI decision',
      decider: 'an AI reviewer',
      description: 'Decided by an AI reviewer. No person reviewed this call.',
    };
  if (request.human_decision_recorded)
    return {
      label: 'Person',
      decider: 'a person',
      description: 'A person reviewed this call.',
    };
  return {
    label: 'Decision source unknown',
    decider: null,
    description: 'This record does not identify who made the decision.',
  };
}

/** A stored line of the route history, in the words the rest of the page uses. */
export function historyDetail(detail?: string | null): string | undefined {
  return detail
    ?.replace(/^Expired:/, 'Not answered:')
    .replace(/^Declined by (.+?) \(\d+ decline\(s\)\)/, 'Denied by $1')
    .replace(
      /^One decline closes this request/,
      'One denial closes the request'
    )
    .replace(
      /^Approval request declined \(quorum cannot be reached: .*\)$/,
      'Denied: too few approvals were still possible'
    );
}
