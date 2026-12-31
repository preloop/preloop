import { batchLines } from '../utils/approval-batches';
import { chosenUsername } from '../utils/member-name';
import { RULE_FOR_TOOL, ruleForToolHref } from '../utils/approval-question';
import type { ApprovalRuleContext, ChangedArguments } from '../types';
import {
  approvalOutcomeLabel,
  automaticApproval,
  settledText,
  type HeldCallNews,
  type LocalPromptFacts,
} from '../utils/approvals';
import { approvalRouteLabel } from '../utils/approval-route-label';
import { claudePromptSettingLink } from '../utils/claude-prompts';
import { inboxToolLabel } from '../utils/tool-label';
import { hasPermission } from '../permissions';
import { canReviewToolRule } from '../utils/rule-authority';
import { argumentSummary } from '../utils/argument-summary';
import { visibleApprovalArguments } from '../utils/approval-identity';
import {
  agentCallTitle,
  argumentsBesideTitle,
  callCommand,
  commandLine,
  isGeneratedSummary,
  summaryAmounts,
  titleSaysCommand,
} from '../utils/call-title';
import { visibleLine, visibleText } from '../utils/visible-text';
import './bounded-content';
import { pressConsoleLink } from '../console-transition';
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import { approveRequest, declineRequest } from '../api';
import {
  hasDecisionFacts,
  INBOX_CHANGED_EVENT,
  pendingDecision,
  readInboxPage,
  refreshInboxCount,
  type InboxRow,
} from '../console-inbox-item';
import { keepRefusal, refusedDecisions } from '../console-refusals';
import {
  heldChoice,
  heldUntil,
  holdApproval,
  isHeld,
  onHeld,
  undoHeld,
} from '../approval-hold';
import './hold-countdown';
import { deliberatePressesOnly } from '../utils/deliberate-press';
import { currentConsoleSession } from '../console-session';
import consoleStyles from '../styles/console-styles.css?inline';
import { reducedMotionStyles } from '../styles/reduced-motion';
import { Router } from '../router';
import {
  DID_NOT_RUN,
  DID_NOT_RUN_LABEL,
  NOT_RUN_YET,
  NOT_RUN_YET_LABEL,
  timeoutNotice,
} from '../utils/approvals';
import {
  formatLocalDateTime,
  formatRelativeTime,
  parseUtc,
} from '../utils/date';
import { shortValue } from '../utils/rule-page-draft';
import {
  needsArgumentReader,
  type Inspection,
} from '../utils/argument-language';
import {
  continueWith,
  effectLabel,
  planLine,
  planOf,
  planSummary,
  receiptIsNews,
  receiptLine,
  receiptOf,
  sameWay,
  wayLabel,
  waysOf,
  type ContinuationReceipt,
  type IfDecided,
  type Way,
} from '../utils/continuation';
import './approval-request-content';
import './argument-changes';
import { changedLine } from './argument-changes';
import './argument-editor';
import {
  dropDraft,
  hasDraft,
  isEditRefusal,
  type ArgumentCorrection,
  type ArgumentEditDetail,
} from './argument-editor';
import './question-answer-panel';
import type { QuestionAnswerDetail } from './question-answer-panel';

interface Vote {
  user_id?: string | null;
  username?: string | null;
  approved?: boolean | null;
  at?: string | null;
  mine?: boolean;
  /** Somebody this reader may not see by name. */
  hidden?: boolean;
}

/** The approval evidence the routed read projects for the caller. */
export interface ApprovalEvidence extends ChangedArguments {
  /** This person can correct the arguments before approving. */
  can_edit?: boolean;
  /** Why the arguments cannot be changed. */
  edit_refusal?: string | null;
  request_id: string;
  agent: string;
  /** False once the call can no longer seed a rule; missing on older servers. */
  seeds_rule?: boolean;
  /** The person whose credential made the call, when one did. */
  requester?: string | null;
  tool: string;
  tool_source?: string | null;
  server?: string | null;
  arguments: Record<string, unknown>;
  /** False for reference records, runner consent, model and result holds. */
  has_tool_arguments?: boolean;
  arguments_complete?: boolean;
  reasoning?: string | null;
  inspection?: Inspection;
  rule?: string | null;
  rule_name?: string | null;
  /** The rule's own explanation of why this call matched. */
  why?: string | null;
  compared?: unknown;
  workflow?: string | null;
  timeout_decision?: string | null;
  /** A question only: what the agent does when nobody answers in time. */
  default_notice?: string | null;
  require_reason?: boolean;
  approvals_required?: number | null;
  votes?: Vote[];
  my_vote?: boolean | null;
  status: string;
  /** The agent stopped waiting: approving no longer runs the call. */
  caller_stopped?: boolean;
  /** The caller disconnected. The call runs when its agent asks again. */
  caller_left?: boolean;
  /** The agent got the answer "pending": the call runs when it asks again. */
  awaiting_poll?: boolean;
  /** Approved after the agent had gone, so nothing ran. */
  did_not_run?: boolean;
  /** Approved without a person: "timeout", "bypass" or a setting. */
  auto_approved_reason?: string | null;
  item_kind?: string | null;
  question?: string | null;
  options?: string[];
  allow_free_text?: boolean;
  question_schema?: Record<string, unknown> | null;
  question_items?: Record<string, unknown>[];
  has_answer_form?: boolean;
  comment?: string | null;
  decided_by_ai?: boolean;
  runtime_session_id?: string | null;
  execution_id?: string | null;
  own?: boolean;
  /** Why it ended without a decision: "dismissed" or "session_ended". */
  reason?: string | null;
  /** Who dismissed it, as far as this person may know. */
  dismissed_by?: string | null;
  /** Somebody else decides it. This person may only read it. */
  for_others?: boolean;
  can_approve?: boolean;
  /** The server marks this call as hard to undo. Unknown counts as marked. */
  high_risk?: boolean;
  /** Claude Code asked the same question in its terminal. */
  asked_locally_on_expiry?: boolean;
  /** The held call goes to its agent's own prompt once nobody answered. */
  asked_locally_by?: string | null;
  /** The agent whose own prompt this is; set only for such a prompt. */
  prompt_agent_id?: string | null;
  local_run?: ApprovalRuleContext['local_run'];
  /** What the decision did next, on a decided row. */
  continuation?: unknown;
}

export interface InboxDecidedDetail {
  id: string;
  approved: boolean;
  /** What was recorded, in one sentence, for the place the row leaves. */
  text: string;
  /** The case, where the whole record stays. A notice has none. */
  href?: string;
  /** What the link opens, when it is not a case. */
  linkLabel?: string;
  /** Takes it back, where that is possible. */
  undo?: () => Promise<void>;
  /** What the decision did next, when the server said. */
  receipt?: ContinuationReceipt | null;
}

/** A person's own decision, kept on the page as one line. */
export interface DecidedLine {
  id: string;
  text: string;
  href?: string;
  linkLabel?: string;
  undo?: () => Promise<void>;
  /** What the decision did next. Its line then says what became of the call. */
  receipt?: ContinuationReceipt | null;
}

/**
 * A kept line after news of its call. A line that says what the decision
 * did next already says more than "did not run", and keeps its words.
 */
export function lineAfterNews(line: DecidedLine, news: HeldCallNews): string {
  return receiptIsNews(line.receipt ?? null)
    ? line.text
    : settledText(line.text, news);
}

/** Longest question or answer a confirmation repeats; the case has it all. */
const ANSWER_LENGTH = 80;

const clip = (text: string): string =>
  text.length > ANSWER_LENGTH ? text.slice(0, ANSWER_LENGTH - 1) + '…' : text;

/** A sentence, and after it what the decision did next. */
const then = (said: string, receipt: ContinuationReceipt): string =>
  `${said}${/[.!?…]$/.test(said) ? '' : '.'} ${receiptLine(receipt)}.`;

/**
 * What the server recorded, in the words of the control that was pressed.
 * An approval permits a call: it never says that the call ran, and says so
 * when it could not run any more.
 */
export function decidedText(
  evidence: ApprovalEvidence,
  question: boolean,
  approved: boolean,
  answer?: QuestionAnswerDetail,
  recorded?: string,
  title = '',
  didNotRun = false,
  awaitingPoll = false,
  /** Whether somebody still waited for the answer. */
  heard = true,
  /** What the decision did next. It then says what became of the call. */
  receipt: ContinuationReceipt | null = null
): string {
  const next = receiptIsNews(receipt) ? receipt : null;
  if (question) {
    // Several questions can wait at once, so the line says which one.
    const asked = title.trim() ? ` “${clip(visibleLine(title.trim()))}”` : '';
    if (!approved)
      return next
        ? then(`Declined to answer${asked}`, next)
        : `Declined to answer${asked}. ${heard ? 'The agent was told.' : 'Nobody was waiting for it.'}`;
    const given = (answer?.answerText ?? answer?.selectedOption ?? '').trim();
    const said = given
      ? `Answered${asked}: ${clip(visibleLine(given))}`
      : `Answered${asked}. The form was sent.`;
    return next ? then(said, next) : said;
  }
  if (recorded === 'pending')
    return `Your ${approved ? 'approval' : 'denial'} of ${inboxToolLabel(evidence)} is recorded. Waiting on others.`;
  if (next)
    return then(
      `${approved ? 'Approved' : 'Denied'} ${inboxToolLabel(evidence)}`,
      next
    );
  if (approved && didNotRun)
    return `Approved ${inboxToolLabel(evidence)}${DID_NOT_RUN}`;
  if (approved && awaitingPoll)
    return `Approved ${inboxToolLabel(evidence)}. ${NOT_RUN_YET}`;
  return `${approved ? 'Approved' : 'Denied'} ${inboxToolLabel(evidence)}.`;
}

/** The same sentence for a call that was approved as somebody changed it. */
export function correctedText(
  recorded: string,
  evidence: ApprovalEvidence,
  status?: string,
  otherApprovers = false
): string {
  const tool = inboxToolLabel(evidence);
  if (status === 'pending')
    return otherApprovers
      ? `Your changes to ${tool} are saved. The rules ask other approvers about the changed call, so it waits for them.`
      : `Your changes to ${tool} and your approval are recorded. Waiting on others.`;
  const start = `Approved ${tool}`;
  return recorded.startsWith(start)
    ? `${start} with changes${recorded.slice(start.length)}`
    : recorded;
}

/** Said before the decision, in place of the time left. */
export const STOPPED_WAITING =
  'The agent stopped waiting, so this call will not run';

const RUNS_LATER = 'Runs when the agent asks again';
const CALLER_LEFT = 'The caller disconnected';

/** Who took part in a decision, as far as this reader may know. */
function voter(vote: Vote): string {
  if (vote.mine) return 'you';
  if (vote.hidden) return 'a member you cannot see';
  return chosenUsername(vote.username) || 'an approver';
}

/** Who or what decided: a person, a rule, an AI approver or the deadline. */
export function decidedBy(
  evidence: ApprovalEvidence,
  question = false
): string {
  const { status, auto_approved_reason: auto } = evidence;
  const word =
    status === 'approved'
      ? question
        ? 'Answered'
        : 'Approved'
      : status === 'declined'
        ? question
          ? 'Declined'
          : 'Denied'
        : '';
  // A vote may be there without a decision: one more was needed, or it came
  // after the deadline. Then somebody did answer.
  if (status === 'expired' && evidence.reason === 'session_ended')
    return 'The session ended before anyone answered';
  if (status === 'cancelled' && evidence.reason === 'dismissed')
    return evidence.dismissed_by
      ? `Dismissed by ${evidence.dismissed_by}`
      : 'Dismissed without a decision';
  if (status === 'expired')
    return evidence.votes?.length
      ? 'Expired without a final decision'
      : 'Nobody answered in time';
  if (status === 'cancelled') return 'Cancelled before anyone decided';
  if (!word) return '';
  if (auto) return automaticApproval(auto);
  if (evidence.decided_by_ai) return `${word} by the AI approver`;
  const people = (evidence.votes ?? [])
    .filter((vote) => vote.approved === (status === 'approved'))
    .map(voter);
  return people.length ? `${word} by ${people.join(', ')}` : '';
}

/** What was asked, as a statement: the decision about it is made. */
export function decidedTitle(row: InboxRow): string {
  const evidence = row.evidence as unknown as ApprovalEvidence;
  if (!evidence?.agent) return visibleLine(row.title);
  if (row.kind === 'questions')
    return visibleLine(
      `${evidence.agent} asked: ${evidence.question || row.title}`
    );
  if (row.kind !== 'approvals') return visibleLine(row.title);
  const who = askedBy(evidence);
  const tool = inboxToolLabel(evidence);
  return (
    agentCallTitle(who, tool, evidence.arguments) ??
    `${who} asked to run ${tool}`
  );
}

/** How much of a reason a closed row shows; the case has all of it. */
const REASON_LENGTH = 80;

/** Who decided and why, then the arguments that tell two calls apart. */
export function decidedLine(row: InboxRow): string {
  const evidence = row.evidence as unknown as ApprovalEvidence;
  const question = row.kind === 'questions';
  const by = decidedBy(evidence, question);
  const why = evidence.status === 'declined' ? evidence.comment?.trim() : '';
  const parts = [
    by && why
      ? `${by}: “${shortValue(visibleLine(why).replace(/\s+/g, ' '), REASON_LENGTH)}”`
      : by,
  ];
  if (evidence.status === 'pending')
    parts.push(
      `You ${evidence.my_vote ? 'approved' : 'denied'}. Waiting on others`
    );
  const receipt = receiptOf(evidence.continuation);
  const next = receiptIsNews(receipt) ? receipt : null;
  if (next) parts.push(receiptLine(next));
  if (!question) {
    // What the decision did next says more than that nobody waited.
    if (!next && evidence.did_not_run)
      parts.push('The agent had stopped waiting');
    else if (!next && evidence.awaiting_poll) parts.push(RUNS_LATER);
    const changed = changedLine(
      evidence.argument_changes,
      evidence.argument_history
    );
    if (changed) parts.push(changed);
    const args = argumentSummary(argumentsBesideTitle(evidence.arguments));
    if (args.line)
      parts.push(args.line + (args.hidden ? ` · ${args.hidden} more` : ''));
  }
  return parts.filter(Boolean).join(' · ');
}

/** An approval nobody gave has its own state on every decided row. */
export function decidedState(
  status: string,
  evidence: { auto_approved_reason?: string | null } | null | undefined
): string {
  return status === 'approved' && evidence?.auto_approved_reason
    ? 'auto_approved'
    : status;
}

/** A request that left the list, before it is known who decided it. */
export const GONE = 'gone';

/** One literal chip per decision state; the chip check reads each variant. */
export function decisionChip(
  status: string,
  question = false,
  evidence:
    | (LocalPromptFacts['rule_context'] & { reason?: string | null })
    | null = null,
  didNotRun = false,
  awaitingPoll = false
): unknown {
  const approved = status === 'approved' || status === 'auto_approved';
  // Amber: the call was approved and nothing happened.
  if (didNotRun && approved)
    return html`<sl-badge class="chip" variant="warning" pill
      >${DID_NOT_RUN_LABEL}</sl-badge
    >`;
  if (awaitingPoll && approved)
    return html`<sl-badge class="chip" variant="warning" pill
      >${NOT_RUN_YET_LABEL}</sl-badge
    >`;
  // A question is answered or declined; nobody approved anything.
  if (question && status === 'approved')
    return html`<sl-badge class="chip" variant="success" pill
      >Answered</sl-badge
    >`;
  if (question && status === 'auto_approved')
    return html`<sl-badge class="chip" variant="neutral" pill
      >Default applied</sl-badge
    >`;
  if (question && status === 'declined')
    return html`<sl-badge class="chip" variant="neutral" pill
      >Declined</sl-badge
    >`;
  switch (status) {
    case 'approved':
      return html`<sl-badge class="chip" variant="success" pill
        >Approved</sl-badge
      >`;
    case 'auto_approved':
      return html`<sl-badge class="chip" variant="neutral" pill
        >Auto-approved</sl-badge
      >`;
    case 'declined':
      return html`<sl-badge class="chip" variant="danger" pill
        >Denied</sl-badge
      >`;
    case 'expired':
      return html`<sl-badge class="chip" variant="neutral" pill
        >${approvalOutcomeLabel({ status, rule_context: evidence })}</sl-badge
      >`;
    case 'cancelled':
      if (evidence?.reason === 'dismissed')
        return html`<sl-badge class="chip" variant="neutral" pill
          >Dismissed</sl-badge
        >`;
      return html`<sl-badge class="chip" variant="neutral" pill
        >Cancelled</sl-badge
      >`;
    case 'pending':
      return html`<sl-badge class="chip" variant="neutral" pill
        >Your vote</sl-badge
      >`;
    case GONE:
      return html`<sl-badge class="chip" variant="neutral" pill
        >No longer waiting</sl-badge
      >`;
    case 'waiting':
      return html`<sl-badge class="chip" variant="neutral" pill
        >Waiting</sl-badge
      >`;
    default:
      return html`<sl-badge class="chip" variant="neutral" pill
        >${status}</sl-badge
      >`;
  }
}

/** Minutes or hours left, in the words of the mock. */
export function timeLeft(deadline: string | null, now = Date.now()): string {
  if (!deadline) return '';
  const ms = Date.parse(deadline) - now;
  if (!Number.isFinite(ms)) return '';
  if (ms <= 0) return 'Not answered';
  const minutes = Math.ceil(ms / 60_000);
  if (minutes < 60) return `${minutes} min left`;
  const hours = Math.round(minutes / 60);
  if (hours < 48) return `${hours} h left`;
  return `${Math.round(hours / 24)} days left`;
}

function inWords(deadline: string | null): string {
  const left = timeLeft(deadline);
  return left.endsWith(' left') ? left.replace(/ left$/, '') : '';
}

/** Short scalar arguments read best on one line, as `key: value`. */
export function inlineArguments(args: Record<string, unknown>): string | null {
  const entries = Object.entries(args ?? {});
  if (needsArgumentReader(args) || !entries.length || entries.length > 8)
    return null;
  if (entries.some(([, v]) => v !== null && typeof v === 'object')) return null;
  const line = visibleText(
    entries.map(([k, v]) => `${k}: ${String(v)}`).join(' · ')
  );
  return line.length <= 240 ? line : null;
}

/** Who asked: the person and the agent they used, or the agent alone. */
export function askedBy(evidence: ApprovalEvidence): string {
  const person = evidence.requester?.trim();
  if (person && evidence.agent === 'An agent') return visibleLine(person);
  return visibleLine(
    person && !evidence.agent.includes(', signed in as ')
      ? `${person} via ${evidence.agent}`
      : evidence.agent
  );
}

/** The rule that held the call and why it applies, in one line. */
export function whyHeld(evidence: ApprovalEvidence): string {
  const compared =
    typeof evidence.compared === 'string'
      ? evidence.compared
      : evidence.compared
        ? JSON.stringify(evidence.compared)
        : '';
  const name =
    evidence.rule_name ||
    evidence.rule ||
    approvalRouteLabel(evidence.workflow || '');
  const why = evidence.why || compared;
  return visibleText(name && why ? `${name}: ${why}` : name || why);
}

/** The longest rule name the closed row shows; the open row has the rest. */
const RULE_LENGTH = 80;

/** Who has voted, and how. */
const voteLine = (votes: Vote[]): string =>
  votes
    .map(
      (v) =>
        `${voter(v).replace(/^./, (c) => c.toUpperCase())} ${v.approved ? 'approved' : 'denied'}`
    )
    .join(', ');

/**
 * Votes on a call that expired, each with its recorded time. A vote is called
 * late only when both its time and the deadline are known.
 */
function expiredVoteLine(votes: Vote[], deadline: string | null): string {
  const end = parseUtc(deadline);
  return votes
    .map((vote) => {
      const at = parseUtc(vote.at);
      if (!vote.at || at === null)
        return `${voteLine([vote])}, time not recorded`;
      const late = end !== null && at > end ? ', after the deadline' : '';
      return `${voteLine([vote])} at ${formatLocalDateTime(vote.at)}${late}`;
    })
    .join(' · ');
}

/** Said when nobody is left who could use the answer. Empty otherwise. */
export function callerGone(
  row: InboxRow,
  evidence: ApprovalEvidence,
  plan: IfDecided | null = null
): string {
  const question = row.kind === 'questions';
  if (row.asker?.state === 'ended')
    return question || plan
      ? 'The session that asked has ended'
      : 'The session that asked has ended, so this call will not run';
  return evidence.caller_stopped && !question ? STOPPED_WAITING : '';
}

/** The rule that held the call, by the name people gave it. */
function heldBy(evidence: ApprovalEvidence): string {
  return visibleText(
    evidence.rule_name ||
      evidence.rule ||
      approvalRouteLabel(evidence.workflow || '')
  );
}

const shortRule = (rule: string): string =>
  rule.length > RULE_LENGTH ? rule.slice(0, RULE_LENGTH - 1) + '…' : rule;

/** Whether a text already names something, so the next line need not. */
const names = (text: string, name: string): boolean =>
  text.toLowerCase().includes(name.trim().toLowerCase());

/**
 * Who wants to do what. Only a title the server generated is reworded: any
 * other summary is the agent's text. The arguments stand in the line below.
 */
export function requestTitle(row: InboxRow): string {
  return visibleLine(titleOf(row));
}

/** The title before hidden characters are written out, to compare with. */
function titleOf(row: InboxRow): string {
  // One flow can fail for several reasons, each a row of its own.
  if (row.kind === 'failures' && row.evidence.flow && row.detail)
    return `${row.title}: ${row.detail.toLowerCase()}`;
  const evidence = row.evidence as unknown as ApprovalEvidence;
  if (row.kind !== 'approvals' || !evidence?.agent) return row.title;
  const listed = isGeneratedSummary(row.title, evidence.tool);
  if (!listed && row.title !== `${evidence.agent} asks to run ${evidence.tool}`)
    return row.title;
  const who = askedBy(evidence);
  const tool = inboxToolLabel(evidence);
  return (
    agentCallTitle(who, tool, evidence.arguments) ??
    [
      `${who} asks to run ${tool}`,
      listed ? summaryAmounts(row.title, evidence.tool) : '',
    ]
      .filter(Boolean)
      .join(': ')
  );
}

/** Older servers only distinguish complete arguments from protected data. */
function inboxBatches(
  evidence: ApprovalEvidence,
  args: Record<string, unknown>
): string[] {
  const inputs = evidence.has_tool_arguments ?? evidence.arguments_complete;
  return inputs === false || evidence.arguments?._preloop_reference === true
    ? []
    : batchLines(args);
}

/**
 * The second line of a request, the same on Home and in the Inbox: what the
 * title leaves out, the arguments, the rule that held it and the time left.
 */
export function requestLine(row: InboxRow): string {
  const evidence = row.evidence as unknown as ApprovalEvidence;
  if (!evidence?.agent) return visibleLine(row.detail);
  const title = requestTitle(row);
  const who = askedBy(evidence);
  const parts: string[] = names(title, who) ? [] : [who];
  // A plan says what a decision does. Without one, only that nobody waits.
  const plan = row.state === 'waiting' ? planOf(row) : null;
  const next = plan
    ? planSummary(plan, row.kind === 'questions' ? 'answer' : 'decision')
    : '';
  const gone =
    row.state === 'waiting' && !next ? callerGone(row, evidence, plan) : '';
  const stopped = !!gone || !!next;
  if (gone || next) parts.unshift(gone || next);
  if (row.kind === 'approvals') {
    const tool = inboxToolLabel(evidence);
    if (!names(title, tool)) parts.push(tool);
    const all = visibleApprovalArguments(evidence.arguments);
    const args = argumentSummary(
      titleOf(row) === row.title
        ? all
        : argumentsBesideTitle(evidence.arguments)
    );
    parts.push(...inboxBatches(evidence, all));
    if (args.line || !Object.keys(all).length)
      parts.push(
        (args.line || 'No arguments') +
          (args.hidden ? ` · ${args.hidden} more` : '')
      );
    const changed = changedLine(
      evidence.argument_changes,
      evidence.argument_history
    );
    if (changed) parts.push(changed);
    const rule = heldBy(evidence);
    if (rule) parts.push(`Held by ${shortRule(rule)}`);
    const votes = evidence.votes ?? [];
    if (row.state === 'waiting' && votes.length) parts.push(voteLine(votes));
    const needed = evidence.approvals_required ?? 1;
    if (needed > 1)
      parts.push(
        `${votes.filter((v) => v.approved).length} of ${needed} approvals`
      );
  } else {
    // A question is asked under a rule or a route, as a call is held by one.
    const rule = heldBy(evidence) || visibleLine(row.detail);
    if (rule) parts.push(shortRule(rule));
  }
  // Once nobody waits, the deadline ends nothing.
  if (row.state === 'waiting' && !stopped) {
    if (row.kind === 'approvals' && evidence.awaiting_poll) {
      if (evidence.caller_left) parts.push(CALLER_LEFT);
      parts.push(RUNS_LATER);
    }
    const left = timeLeft(row.deadline);
    if (left) parts.push(left);
  }
  return parts.join(' · ');
}

/**
 * Whether the closed row leaves out something a person must see or give
 * before approving: a call the server marks as hard to undo, arguments that
 * do not fit, a query to read, or a required reason.
 */
export function mustReview(evidence: ApprovalEvidence): boolean {
  const args = argumentSummary(visibleApprovalArguments(evidence.arguments));
  return (
    evidence.high_risk !== false ||
    needsArgumentReader(evidence.arguments) ||
    !!evidence.inspection ||
    !!evidence.require_reason ||
    evidence.can_approve === false ||
    !!evidence.argument_changes?.length ||
    args.hidden > 0 ||
    args.shortened
  );
}

/** The rule editor link for a call, when this person may draft or propose one. */
export function ruleLink(
  evidence: ApprovalEvidence
): { href: string; label: string } | null {
  const permissions = currentConsoleSession()?.permissions;
  const direct = canReviewToolRule(permissions);
  const suggest =
    hasPermission(permissions, 'view_approvals') &&
    hasPermission(permissions, 'decide_approvals');
  if (evidence.seeds_rule === false)
    return direct && ruleFromCallHref(evidence)
      ? { href: ruleForToolHref(evidence.request_id), label: RULE_FOR_TOOL }
      : null;
  const href = direct || suggest ? ruleFromCallHref(evidence) : null;
  return href
    ? {
        href,
        label: direct ? 'Rule from this call' : 'Propose a rule from this call',
      }
    : null;
}

/** The server resolves the permitted tool from the id, without original arguments. */
export function ruleFromCallHref(evidence: ApprovalEvidence): string | null {
  if (
    evidence.item_kind ||
    evidence.question ||
    evidence.tool === 'owner_consent'
  )
    return null;
  return `/console/rule-editor?from_approval=${encodeURIComponent(evidence.request_id)}`;
}

/** A refusal that no second press can change: this answer is lost. */
export function isFinalRefusal(error: unknown): boolean {
  const { status, message } = (error ?? {}) as {
    status?: number;
    message?: string;
  };
  return (
    [403, 404, 409, 412].includes(status ?? 0) ||
    (status === 400 && /^Request already /.test(message ?? ''))
  );
}

/** What the row was about, in its closed line's words. */
export function decisionAbout(row: InboxRow): string {
  const evidence = row.evidence as unknown as ApprovalEvidence;
  if (row.kind === 'questions') return visibleLine(row.title);
  const { line } = argumentSummary(
    visibleApprovalArguments(evidence.arguments)
  );
  return [inboxToolLabel(evidence), line].filter(Boolean).join(' · ');
}

/** Who decided instead, as far as this person may know. */
export async function outcomeOf(row: InboxRow): Promise<InboxRow | undefined> {
  try {
    const page = await readInboxPage(
      {
        state: 'decided',
        range: '30d',
        kind: row.kind,
        ...(row.evidence.tool ? { tool: String(row.evidence.tool) } : {}),
      },
      null,
      50
    );
    return page.items.find((item) => item.id === row.id);
  } catch {
    return undefined;
  }
}

/** One plain sentence on what stands, and one on the answer that is lost. */
function lostText(
  row: InboxRow,
  approved: boolean,
  status?: string,
  decided?: InboxRow
): string {
  const question = row.kind === 'questions';
  const mine = question
    ? approved
      ? 'Your answer'
      : 'Your Decline to answer'
    : approved
      ? 'Your Approve'
      : 'Your Deny';
  const evidence = decided?.evidence as unknown as ApprovalEvidence | undefined;
  const state = evidence?.status ?? status;
  if (!state || state === 'pending')
    return `This request changed or is no longer yours to decide. ${mine} did not count.`;
  if (state === 'expired')
    return `The time to answer was over. ${mine} came too late and did not count.`;
  const by = evidence ? decidedBy(evidence, question) : '';
  const word =
    by ||
    (state === 'approved' ? 'Approved' : state === 'declined' ? 'Denied' : '');
  const first = word
    ? `Already ${word[0].toLowerCase()}${word.slice(1)}.`
    : 'This request is closed.';
  return `${first} ${mine} did not count.`;
}

/**
 * Keep a refused decision in view until the person puts it away, first with
 * what the refusal itself says and then with who decided.
 */
export async function reportRefusal(
  row: InboxRow,
  approved: boolean,
  status?: string,
  /** What the decision that stands did next. */
  receipt: ContinuationReceipt | null = null
): Promise<string> {
  const did = receiptIsNews(receipt) ? ` ${receiptLine(receipt!)}.` : '';
  const keep = (said: string): string => {
    const text = said + did;
    keepRefusal({
      id: row.id,
      about: decisionAbout(row),
      text,
      href: `/console/approvals/${encodeURIComponent(String(row.evidence.request_id))}`,
    });
    return text;
  };
  const cache = currentConsoleSession()?.cache;
  const text = keep(lostText(row, approved, status));
  const decided = await outcomeOf(row);
  if (!decided || cache !== currentConsoleSession()?.cache) return text;
  // Read and put away before the name arrived.
  if (!refusedDecisions().some((item) => item.id === row.id)) return text;
  return keep(lostText(row, approved, status, decided));
}

/** The state a refusal names: "Request already declined", with or without changes. */
export const refusedStatus = (message?: string): string | undefined =>
  /^(?:Request|This request is) already (\w+)/.exec(message ?? '')?.[1];

function refusal(error: unknown): string {
  const status = (error as { status?: number })?.status;
  if (status === 409 || status === 412)
    return 'This request changed. Review it again.';
  if (status === 403 || status === 404)
    return 'This request is no longer assigned to you.';
  if (status === 401) return 'Sign in again to decide this request.';
  const message = (error as Error)?.message;
  return message && !/^Failed to /.test(message)
    ? message
    : 'Could not update this request.';
}

/** A press this soon after rows moved was aimed at what stood there before. */
const SETTLE_MS = 600;

let reasons: {
  cache?: NonNullable<ReturnType<typeof currentConsoleSession>>['cache'];
  byRow: Map<string, string>;
} = { byRow: new Map() };

/**
 * Reasons typed and not sent, one for each request. They outlive the row that
 * was open, but not the page or the signed-in person.
 */
function typedReasons(): Map<string, string> {
  const cache = currentConsoleSession()?.cache;
  if (reasons.cache !== cache) reasons = { cache, byRow: new Map() };
  return reasons.byRow;
}

/** Test seam: a page that was just opened holds no typed reasons. */
export function clearTypedReasonsForTest(): void {
  reasons.byRow.clear();
}

/** Whether Home shows this row with its actions, and so with a More menu. */
export function hasMoreMenu(row: InboxRow): boolean {
  return (
    row.kind === 'approvals' &&
    row.state !== 'decided' &&
    row.eligible &&
    row.evidence.own !== true &&
    hasDecisionFacts(row)
  );
}

/**
 * Facts, consequence and one decision for a held call or a question.
 *
 * The parent owns the row. This element never removes it: it fires
 * `inbox-decided` after the server confirms, and `inbox-refused` with the
 * reason after a refusal, so the list, Home and the badge stay together.
 */
@customElement('inbox-decision')
export class InboxDecision extends LitElement {
  @property({ attribute: false }) row?: InboxRow;
  /** Bulk confirmation shows the evidence without independent actions. */
  @property({ type: Boolean }) reviewOnly = false;

  /** The closed row on Home: its second line, its links and the decision. */
  @property({ type: Boolean, reflect: true }) compact = false;

  /** The closed row of the Inbox: only its decision, beside the row's text. */
  @property({ type: Boolean, reflect: true }) bar = false;

  /** When rows last moved, so a press aimed at another row is not a vote. */
  @property({ attribute: false }) movedAt = -Infinity;

  @state() private denyOnEnter = false;
  @state() private reason = '';
  @state() private reasonOpen = false;
  @state() private busy: 'approve' | 'deny' | null = null;
  @state() private message = '';
  @state() private done: boolean | null = null;
  /** Approved here, and nothing ran. */
  private idle = false;
  /** Approved here, and it runs when the agent asks again. */
  private later = false;
  /** The confirmation of the decision made here. */
  private said = '';
  /** Home: the row was opened in place, with everything it left out. */
  @state() private reviewed = false;
  /** The way of continuing picked from the menu. None means the default. */
  @state() private way: Way | null = null;
  /**
   * The server refused the plan on screen. Its default is not sent either:
   * the buttons wait until the row was read again.
   */
  @state() private stalePlan = false;
  /** The arguments are open as fields. */
  @state() private editing = false;
  /** How many of them this person changed. */
  @state() private changed = 0;
  private changedNames = '';

  private releaseScope?: () => void;
  private unwatch?: () => void;

  constructor() {
    super();
    deliberatePressesOnly(this);
  }

  /** An approval given here or on the open row, while Undo is offered. */
  private get undoable(): boolean {
    return isHeld(this.row?.id);
  }

  /** Nothing can be pressed: a decision is on its way, or the plan is stale. */
  private get held(): boolean {
    return this.busy !== null || this.stalePlan;
  }

  protected willUpdate(changed: Map<string, unknown>): void {
    const before = changed.get('row') as InboxRow | undefined;
    // The row as the server has it now, with its plan.
    if (changed.has('row')) this.stalePlan = false;
    if (changed.has('row') && before?.id !== this.row?.id) {
      this.reviewed = false;
      this.way = null;
      this.reason = typedReasons().get(this.row?.id ?? '') ?? '';
      this.reasonOpen = !!this.reason;
      this.denyOnEnter = false;
      // A correction that was typed and not sent is still there.
      this.editing = hasDraft(this.evidence?.request_id);
      this.changed = 0;
    }
  }

  /** What a decision does next, while one can still be made. */
  private get plan(): IfDecided | null {
    return this.row?.state === 'waiting' ? planOf(this.row) : null;
  }

  /** The picked way while the plan still offers it, else the default. */
  private get chosen(): Way | null {
    const plan = this.plan;
    if (!plan) return null;
    const ways = waysOf(plan);
    return ways.find((way) => sameWay(way, this.way)) ?? ways[0];
  }

  connectedCallback(): void {
    super.connectedCallback();
    this.unwatch = onHeld(() => this.requestUpdate());
    this.releaseScope = currentConsoleSession()?.cache.onDispose(() => {
      this.row = undefined;
      this.reason = this.message = this.said = '';
      this.done = null;
    });
  }

  disconnectedCallback(): void {
    this.releaseScope?.();
    this.unwatch?.();
    super.disconnectedCallback();
  }

  static styles = [
    unsafeCSS(consoleStyles),
    reducedMotionStyles,
    css`
      /* The one decision action reads as a tint, like the mock, not a paint. */
      sl-button[variant='success']::part(base) {
        background: color-mix(
          in srgb,
          var(--sl-color-success-500) 16%,
          transparent
        );
        border-color: transparent;
        color: var(--sl-color-success-800);
      }
      sl-button[variant='success']::part(base):hover {
        background: color-mix(
          in srgb,
          var(--sl-color-success-500) 24%,
          transparent
        );
      }
      a.pending {
        background: var(--console-hover-tint);
        opacity: 0.7;
      }
      :host {
        display: block;
        min-width: 0;
        overflow-wrap: anywhere;
      }
      dl {
        margin: 0;
      }
      .fact {
        padding: var(--sl-spacing-x-small) 0;
        border-bottom: 1px solid var(--console-hairline);
      }
      dt {
        font-size: var(--console-text-body);
        color: var(--sl-color-neutral-900);
      }
      dd {
        margin: 2px 0 0;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        overflow-wrap: anywhere;
      }
      @media (min-width: 768px) {
        dl {
          display: grid;
          grid-template-columns: repeat(2, minmax(0, 1fr));
          column-gap: var(--sl-spacing-medium);
        }
        .fact.wide {
          grid-column: 1 / -1;
        }
      }
      .consequence {
        margin: var(--sl-spacing-medium) 0 var(--sl-spacing-small);
        font-size: var(--console-text-body);
      }
      .actions {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
      }
      .actions a {
        color: var(--console-link-color);
      }
      /* However long the call is, the decision stays on screen with the call
         it is about: it follows the text, and sticks to the bottom edge while
         more of the text is below. */
      .decision {
        position: sticky;
        /* Down to the edge of the scroller, over its own padding. */
        bottom: calc(-1 * var(--console-page-padding-bottom, 0px));
        z-index: 1;
        padding-block: var(--sl-spacing-x-small);
        background: var(--console-surface);
      }
      /* On a short screen it would cover the call it is about. */
      @media (max-height: 500px) {
        .decision {
          position: static;
        }
      }
      .undo {
        font-size: var(--console-text-meta);
        color: var(--sl-color-neutral-900);
      }
      bounded-content {
        --bounded-content-height: min(38vh, 22rem);
      }
      .call {
        margin: 0 0 var(--sl-spacing-x-small);
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .said,
      [data-batch] {
        overflow-wrap: anywhere;
        max-height: 32vh;
        overflow: auto;
      }
      .call code {
        font-family: var(--sl-font-mono);
        color: var(--sl-color-neutral-900);
      }
      textarea {
        width: 100%;
        box-sizing: border-box;
        min-height: 3.5em;
        margin-bottom: var(--sl-spacing-small);
        font: inherit;
        color: inherit;
        background: transparent;
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-x-small);
      }
      label {
        display: block;
        font-size: var(--console-text-meta);
        margin-bottom: 4px;
      }
      [role='alert'] {
        margin: var(--sl-spacing-x-small) 0;
        font-size: var(--console-text-meta);
        color: var(--sl-color-warning-800);
      }
      .link-button {
        border: 0;
        background: none;
        padding: 0;
        font: inherit;
        color: var(--console-link-color);
        cursor: pointer;
      }
      .readback {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
        align-items: center;
        margin-top: var(--sl-spacing-small);
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .readback a {
        color: var(--console-link-color);
        font-size: var(--console-text-body);
      }
      @media (max-width: 767px) {
        .decision {
          bottom: calc(-1 * var(--console-page-padding-x-compact, 0px));
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button {
          --sl-input-height-small: 44px;
        }
        :host(:not([compact])) a,
        :host(:not([compact])) .link-button,
        :host([compact]) .actions a,
        :host([compact]) .actions .link-button,
        :host([compact]) .readback a {
          display: inline-flex;
          align-items: center;
          min-height: 44px;
          min-width: 44px;
        }
        .actions {
          gap: var(--sl-spacing-small);
        }
      }
      /* Home (compact): one line says what the title does not; the actions
         line up on the right when there is room and drop below when not. */
      :host([compact]) {
        display: grid;
        grid-template-columns: minmax(0, 1fr);
        column-gap: var(--sl-spacing-large);
        container-type: inline-size;
      }
      :host([compact]) > * {
        grid-column: 1;
      }
      .said {
        margin: 0;
        font-size: var(--console-text-meta);
        line-height: 1.45;
        color: var(--console-meta-color);
      }
      .review {
        margin-top: var(--sl-spacing-x-small);
      }
      :host([bar]) .actions {
        flex-wrap: nowrap;
      }
      /* Buttons that name what happens next are longer: they may wrap. */
      :host([bar]) .actions.wide {
        flex-wrap: wrap;
        justify-content: flex-end;
      }
      .default-notice {
        margin: 0 0 var(--sl-spacing-x-small);
      }
      .next {
        margin: var(--sl-spacing-x-small) 0 0;
        font-size: var(--console-text-meta);
        line-height: 1.45;
        color: var(--console-meta-color);
      }
      sl-dropdown[data-ways] sl-button::part(base) {
        padding-inline: 0;
      }
      sl-dropdown[data-ways] sl-button::part(label) {
        padding-inline: var(--sl-spacing-2x-small);
      }
      :host([bar]) [role='alert'] {
        margin-bottom: 0;
      }
      :host([compact]) .consequence {
        margin: 2px 0 0;
        font-size: var(--console-text-meta);
        line-height: 1.45;
        color: var(--sl-color-neutral-800);
      }
      :host([compact]) .actions {
        margin-top: var(--sl-spacing-x-small);
      }
      :host([compact]) .links,
      :host([compact]) .decide {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-medium);
      }
      :host([compact]) .actions {
        justify-content: space-between;
        column-gap: var(--sl-spacing-medium);
      }
      :host([compact]) .decide {
        gap: var(--sl-spacing-small);
        margin-inline-start: auto;
      }

      /* Not hoisted: a size container is no longer the containing block of
         fixed content, and Shoelace's own maths still assumes it is, which
         puts a hoisted menu far from its button. */
      sl-dropdown {
        position: relative;
      }
      .more {
        display: inline-flex;
        align-items: center;
        gap: var(--sl-spacing-3x-small);
      }

      :host([compact]) label {
        margin-top: var(--sl-spacing-x-small);
      }
      @container (min-width: 52rem) {
        :host([compact]) .actions {
          grid-column: 2;
          grid-row: 1;
          align-self: center;
          justify-content: flex-end;
          margin-top: 0;
          max-width: 26rem;
        }
      }
    `,
  ];

  private get evidence(): ApprovalEvidence | undefined {
    return this.row?.evidence as unknown as ApprovalEvidence | undefined;
  }

  /** Focus the first decision control, for Review next and Home. */
  focusDecision(options?: FocusOptions): boolean {
    const target = this.renderRoot.querySelector<HTMLElement>(
      'sl-button[data-decide], question-answer-panel, a[data-case]'
    );
    target?.focus(options);
    return Boolean(target);
  }

  private reviewFirst(evidence: ApprovalEvidence): boolean {
    return (
      this.closed &&
      (mustReview(evidence) || !!this.reason.trim() || this.hasDraft)
    );
  }

  /** Record a vote from a button here, or from a key on the row around it. */
  async decide(
    approved: boolean,
    answer?: QuestionAnswerDetail
  ): Promise<void> {
    const evidence = this.evidence;
    if (
      !this.isConnected ||
      !evidence ||
      this.busy ||
      this.undoable ||
      this.stalePlan ||
      !this.row?.eligible ||
      this.reviewOnly ||
      this.row.state !== 'waiting' ||
      evidence.own ||
      evidence.for_others ||
      this.done !== null ||
      !hasDecisionFacts(this.row)
    )
      return;
    const { row } = this;
    const id = row.id;
    const question = this.row.kind === 'questions';
    // Never approve from a summary: the first press shows what it leaves out.
    // A question shows its text and options in full, and pressing one of
    // them is the answer.
    if (approved && !question && this.reviewFirst(evidence)) {
      this.review();
      return;
    }
    if (approved && evidence.can_approve === false) return;
    // A typed reason is read again before it goes out with a decision.
    if (!question && this.closed && this.reason.trim()) {
      await this.askReason();
      return;
    }
    if (
      !question &&
      (approved || this.bar) &&
      performance.now() - this.movedAt < SETTLE_MS
    ) {
      this.message = approved
        ? 'Check the call, then approve.'
        : 'The list moved. Press Deny again.';
      return;
    }
    const reason = (answer?.comment ?? this.reason).trim();
    if (evidence.require_reason && !reason) {
      this.reasonOpen = true;
      this.message = 'Add a reason before deciding.';
      await this.updateComplete;
      this.renderRoot.querySelector<HTMLElement>('#reason')?.focus();
      return;
    }
    let correction: ArgumentCorrection | null = null;
    if (approved && !question && this.editing) {
      const answer = this.editor?.correction() ?? null;
      if (answer === false) {
        this.message = 'Check the marked argument, then approve.';
        return;
      }
      correction = answer;
    }
    this.busy = approved ? 'approve' : 'deny';
    this.message = '';
    const chosen = this.chosen;
    const picked = continueWith(chosen);
    // The place around the row keeps it until the server has answered.
    this.dispatchEvent(
      new CustomEvent('inbox-deciding', { bubbles: true, composed: true })
    );
    if (approved && !question) {
      const waiting = holdApproval([id], row.deadline);
      if (this.undoable) await this.focusUndo();
      if (!(await waiting).size) {
        this.busy = null;
        await this.undone(id);
        return;
      }
    }
    const settle = pendingDecision(this, row);
    const options = {
      comment: reason || null,
      selected_option: answer?.selectedOption,
      answer_text: answer?.answerText,
      answer: answer?.answer,
      ...(picked && { continue_with: picked }),
      ...(approved && { arguments_version: evidence.arguments_version }),
      ...correction,
    };
    try {
      const result = (await (approved
        ? approveRequest(evidence.request_id, options)
        : declineRequest(evidence.request_id, options))) as {
        status?: string;
        awaiting_poll?: boolean;
        rule_context?: { caller_stopped_at?: string } | null;
        continuation?: unknown;
        argument_history?: ApprovalEvidence['argument_history'];
      } | null;
      typedReasons().delete(id);
      if (correction) dropDraft(evidence.request_id);
      const receipt = receiptOf(result?.continuation);
      // A session that goes on with the decision is not "nothing ran".
      const goesOn =
        !!receipt &&
        receipt.state !== 'failed' &&
        ['resume', 'start', 'prompt_parent'].includes(receipt.action);
      // Somebody was faster: the server answers with what stands instead.
      const lost = approved ? 'declined' : 'approved';
      if ([lost, 'expired', 'cancelled'].includes(result?.status ?? ''))
        throw Object.assign(new Error(`Request already ${result!.status}`), {
          status: 409,
        });
      if (this.isConnected && this.row?.id === id) {
        this.done = approved;
        // The answer knows better than the row: the agent may have left
        // while the person was reading.
        this.idle =
          approved &&
          !question &&
          !goesOn &&
          result?.status !== 'pending' &&
          !!(
            result?.rule_context?.caller_stopped_at || evidence.caller_stopped
          );
        this.later =
          approved &&
          !question &&
          !this.idle &&
          result?.status !== 'pending' &&
          (result?.awaiting_poll ?? !!evidence.awaiting_poll);
        const recorded = decidedText(
          evidence,
          question,
          approved,
          answer,
          result?.status,
          this.row?.title,
          this.idle,
          this.later,
          row.asker == null || row.asker.state === 'waiting',
          receipt
        );
        const text = correction
          ? correctedText(
              recorded,
              evidence,
              result?.status,
              result?.argument_history?.slice(-1)[0]?.sent_to_other_approvers
            )
          : recorded;
        this.said = text;
        // Before the counts settle: the last row must not leave the page
        // without the line that says what was decided.
        this.dispatchEvent(
          new CustomEvent<InboxDecidedDetail>('inbox-decided', {
            detail: {
              id,
              approved,
              text,
              href: `/console/approvals/${encodeURIComponent(evidence.request_id)}`,
              ...(receipt && { receipt }),
            },
            bubbles: true,
            composed: true,
          })
        );
      }
      settle(false);
    } catch (error) {
      const here = this.isConnected && this.row?.id === id;
      const first = receiptOf(
        (error as { continuation?: unknown }).continuation
      );
      const stands = refusedStatus((error as Error).message);
      // A repeat of the decision that stands: nothing was sent a second
      // time, and the answer carries what the first one did.
      if (
        first &&
        here &&
        (error as { status?: number }).status === 400 &&
        stands === (approved ? 'approved' : 'declined')
      ) {
        settle(false);
        this.done = approved;
        this.idle = this.later = false;
        const text = then(
          question
            ? `Already ${approved ? 'answered' : 'declined'}`
            : `Already ${approved ? 'approved' : 'denied'} ${inboxToolLabel(evidence)}`,
          first
        );
        this.said = text;
        this.dispatchEvent(
          new CustomEvent<InboxDecidedDetail>('inbox-decided', {
            detail: {
              id,
              approved,
              text,
              href: `/console/approvals/${encodeURIComponent(evidence.request_id)}`,
              receipt: first,
            },
            bubbles: true,
            composed: true,
          })
        );
        return;
      }
      settle(true);
      if (isEditRefusal(error)) {
        // Nothing was decided. The request still waits, maybe with other
        // arguments, and what this person typed stays.
        if (!here) {
          keepRefusal({
            id,
            about: decisionAbout(row),
            text: `${(error as Error).message} Your Approve did not count.`,
            href: `/console/approvals/${encodeURIComponent(evidence.request_id)}`,
          });
          return;
        }
        this.message = (error as Error).message;
        this.editor?.refused(error as { code?: string; argument?: string });
        currentConsoleSession()?.cache.invalidate(
          'console.inbox',
          'console.home.inbox'
        );
        window.dispatchEvent(new CustomEvent(INBOX_CHANGED_EVENT));
        return;
      }
      if (picked && (error as { status?: number }).status === 422 && here) {
        // The item no longer offers that way. What it offers now is not on
        // screen yet, so nothing is decided before it was read again.
        this.way = null;
        this.stalePlan = true;
        this.message =
          'What happens next changed. Check the line under the buttons, then decide again.';
        currentConsoleSession()?.cache.invalidate(
          'console.inbox',
          'console.home.inbox'
        );
        window.dispatchEvent(new CustomEvent(INBOX_CHANGED_EVENT));
        return;
      }
      if (isFinalRefusal(error)) {
        // The row may be gone already, and this element with it.
        void reportRefusal(row, approved, stands, first);
        currentConsoleSession()?.cache.invalidate(
          'console.inbox',
          'console.inbox.count',
          'console.home.inbox'
        );
        window.dispatchEvent(new CustomEvent(INBOX_CHANGED_EVENT));
        void refreshInboxCount();
      } else if (!here)
        // The page moved on before the answer, so no row can say it.
        keepRefusal({
          id,
          about: decisionAbout(row),
          text: `Could not confirm your ${approved ? 'Approve' : 'Deny'}. Open the case to see if it counted.`,
          href: `/console/approvals/${encodeURIComponent(evidence.request_id)}`,
        });
      if (!here) return;
      this.message = refusal(error);
      this.dispatchEvent(
        new CustomEvent('inbox-refused', {
          detail: { id: this.row.id, message: this.message },
          bubbles: true,
          composed: true,
        })
      );
      await this.updateComplete;
      this.focusDecision();
    } finally {
      this.busy = null;
    }
  }

  /** Undo takes the place of the pressed button, and its focus. */
  private async focusUndo(): Promise<void> {
    if (!this.matches(':focus-within')) return;
    await this.updateComplete;
    this.renderRoot
      .querySelector<HTMLElement>('[data-undo]')
      ?.focus({ preventScroll: true });
  }

  /** The approval was taken back before it was sent: all is as before. */
  private async undone(id: string): Promise<void> {
    if (!this.isConnected || this.row?.id !== id) return;
    const event = new CustomEvent('inbox-undone', {
      detail: { id },
      bubbles: true,
      composed: true,
      cancelable: true,
    });
    if (!this.dispatchEvent(event)) return;
    await this.updateComplete;
    this.focusDecision({ preventScroll: true });
  }

  /** In place of the controls while a decision was not sent yet. */
  private renderUndo(): unknown {
    return html`<span class="undo" role="status"
        ><hold-countdown .until=${heldUntil(this.row!.id)}
          >${heldChoice(this.row!.id) === false ? 'Denying' : 'Approving'}</hold-countdown
        >. Nothing has run yet.</span
      ><sl-button
        data-undo
        size="small"
        aria-label=${`Undo: ${requestTitle(this.row!)}`}
        @click=${() => undoHeld(this.row!.id)}
        >Undo</sl-button
      >`;
  }

  /** The closed row, on Home until it is opened and always in the Inbox. */
  private get closed(): boolean {
    return this.bar || (this.compact && !this.reviewed);
  }

  /** Show what the closed row leaves out: here, or in the row around it. */
  private review(): void {
    const open = this.dispatchEvent(
      new CustomEvent('inbox-review', {
        bubbles: true,
        composed: true,
        cancelable: true,
      })
    );
    if (!open || this.bar) return;
    this.reviewed = true;
    // Approve takes the place of Review: the same double press is no vote.
    this.movedAt = performance.now();
    void this.updateComplete.then(() =>
      this.renderRoot.querySelector<HTMLElement>('.review')?.focus()
    );
  }

  /** What each answer does, and what happens without one. */
  private consequence(evidence: ApprovalEvidence): string {
    if (evidence.can_approve === false)
      return 'Another admin must approve desktop control. You can deny it now.';
    const needed = evidence.approvals_required ?? 1;
    const approving =
      needed > 1
        ? `Approve counts as one of the ${needed} approvals it needs.${evidence.awaiting_poll ? ' The call then runs when the agent asks again.' : ''}`
        : evidence.awaiting_poll
          ? evidence.caller_left
            ? 'The caller disconnected. If you approve, the call runs once, when the agent asks again.'
            : 'Approve lets this call run once, when the agent asks again.'
          : 'Approve lets this call run once.';
    const plan = this.plan;
    const gone = this.row ? callerGone(this.row, evidence, plan) : '';
    // With a plan the line under the buttons says what each answer does.
    // A bulk confirmation has no such line, and never resumes or starts.
    if (plan && plan.action !== 'reply' && !this.reviewOnly)
      return `${gone ? `${gone}. ` : ''}Approve and Deny both do what the line under the buttons says.${this.row?.can_dismiss ? ' Dismiss closes this and starts nothing.' : ''}`;
    if (gone)
      return `${gone}. Approve or Deny only records your decision. If the agent tries again, it asks again.`;
    const denying = 'Deny stops it and tells the agent.';
    const left = inWords(this.row?.deadline ?? null);
    const fallback = left
      ? evidence.asked_locally_on_expiry
        ? evidence.asked_locally_by
          ? ` With no answer in ${left}, the agent asks at its own prompt.`
          : ` With no answer in ${left}, Claude Code asks in its terminal.`
        : evidence.timeout_decision === 'approve'
          ? ` With no answer in ${left}, it is approved.`
          : ` With no answer in ${left}, it expires and does not run.`
      : '';
    return `${approving} ${denying}${fallback}`;
  }

  private renderVotes(evidence: ApprovalEvidence): unknown {
    const votes = evidence.votes ?? [];
    const required = evidence.approvals_required ?? 1;
    if (!votes.length && required <= 1) return nothing;
    const yes = votes.filter((v) => v.approved).length;
    const named =
      evidence.status === 'expired'
        ? expiredVoteLine(votes, this.row?.deadline ?? null)
        : voteLine(votes);
    const remaining = Math.max(0, required - yes);
    return html`<div class="fact">
      <dt>Votes</dt>
      <dd>
        ${named || 'No votes yet'}${
          remaining && evidence.status === 'pending'
            ? ` · ${remaining} more approval${remaining === 1 ? '' : 's'} needed`
            : ''
        }
      </dd>
    </div>`;
  }

  /**
   * The facts of a request. The bulk confirmation has no row around it, so
   * it shows all of them; an open row only what the row itself leaves out.
   */
  private get editor(): HTMLElementTagNameMap['argument-editor'] | null {
    return this.renderRoot.querySelector('argument-editor');
  }

  private get hasDraft(): boolean {
    return hasDraft(this.evidence?.request_id);
  }

  /** Open the arguments as fields, or go back to them. */
  private async edit(): Promise<void> {
    this.editing = true;
    this.message = '';
    await this.updateComplete;
    await this.editor?.focusFirst();
  }

  private renderEditor(evidence: ApprovalEvidence, late: boolean): unknown {
    if (!this.editing || (late && !this.hasDraft)) return nothing;
    return html`<argument-editor
      request-id=${evidence.request_id}
      .version=${evidence.arguments_version ?? 0}
      ?disabled=${this.busy !== null}
      ?late=${late}
      @argument-edit=${(event: CustomEvent<ArgumentEditDetail>) => {
        this.changed = event.detail.changed;
        this.changedNames = event.detail.names;
        this.message = '';
      }}
      @argument-edit-close=${() => {
        this.editing = false;
        void this.updateComplete.then(() =>
          this.renderRoot
            .querySelector<HTMLElement>('[data-edit]')
            ?.focus({ preventScroll: true })
        );
      }}
    ></argument-editor>`;
  }

  /** Why there is no Edit, for whoever looks for it. */
  private renderNoEdit(evidence: ApprovalEvidence): unknown {
    return !evidence.can_edit && evidence.edit_refusal
      ? html`<p class="next" data-no-edit>
          ${/[.!?]$/.test(evidence.edit_refusal) ? evidence.edit_refusal : `${evidence.edit_refusal}.`}
        </p>`
      : nothing;
  }

  private renderFacts(evidence: ApprovalEvidence, all = false): unknown {
    // The row's title already has a short command in full.
    const args =
      !all && this.titleHasCommand(evidence)
        ? argumentsBesideTitle(evidence.arguments)
        : visibleApprovalArguments(evidence.arguments);
    const summary = argumentSummary(args);
    const inline = evidence.inspection ? null : inlineArguments(args);
    const name = heldBy(evidence);
    const why = whyHeld(evidence);
    const facts = [
      all
        ? html`<div class="fact">
            <dt>Asked by</dt>
            <dd>${askedBy(evidence)}</dd>
          </div>`
        : nothing,
      all || evidence.server
        ? html`<div class="fact">
            <dt>${all ? 'Tool' : 'Server'}</dt>
            <dd>
              ${
                all
                  ? visibleLine(
                      [inboxToolLabel(evidence), evidence.server]
                        .filter(Boolean)
                        .join(' · ')
                    )
                  : visibleLine(evidence.server ?? '')
              }
            </dd>
          </div>`
        : nothing,
      evidence.reasoning
        ? html`<div class="fact wide">
            <dt>Reason given</dt>
            <dd>${visibleText(evidence.reasoning)}</dd>
          </div>`
        : nothing,
      all ||
      evidence.inspection ||
      needsArgumentReader(args) ||
      summary.hidden ||
      summary.shortened
        ? html`<div
            class=${inline && inline.length <= 60 ? 'fact' : 'fact wide'}
          >
            <dt>Arguments</dt>
            <dd>
              ${
                inline ??
                html`<approval-request-content
                  outline
                  full
                  .inspection=${evidence.inspection}
                  .args=${args}
                ></approval-request-content>`
              }
            </dd>
          </div>`
        : nothing,
      evidence.argument_changes?.length
        ? html`<div class="fact wide">
            <dt>Changed before approval</dt>
            <dd>
              <argument-changes
                .changes=${evidence.argument_changes}
                .history=${evidence.argument_history ?? []}
              ></argument-changes>
            </dd>
          </div>`
        : nothing,
      why && (all || why !== name || name.length > RULE_LENGTH)
        ? html`<div class="fact">
            <dt>Why it was held</dt>
            <dd>${why}</dd>
          </div>`
        : nothing,
      this.renderVotes(evidence),
    ].filter((fact) => fact !== nothing);
    if (!facts.length) return nothing;
    // A bulk confirmation lists many calls and has its own scroller.
    return all
      ? html`<dl>${facts}</dl>`
      : html`<bounded-content><dl>${facts}</dl></bounded-content>`;
  }

  /** Whether the title of this row spells out the whole command. */
  private titleHasCommand(evidence: ApprovalEvidence): boolean {
    return (
      !!this.row &&
      titleOf(this.row) !== this.row.title &&
      titleSaysCommand(evidence.arguments)
    );
  }

  /** The call in one line beside its decision, when the text is long. */
  private renderCall(evidence: ApprovalEvidence): unknown {
    // The agent's values must not stand over a button that approves others.
    if (this.editing && this.changed)
      return html`<p class="call">
        ${inboxToolLabel(evidence)}, with your changes to ${this.changedNames}
      </p>`;
    const args = visibleApprovalArguments(evidence.arguments);
    const batches = inboxBatches(evidence, args);
    const batch = batches.length
      ? html`<p class="call" data-batch>
          ${inboxToolLabel(evidence)} · ${batches.join(' · ')}
        </p>`
      : nothing;
    if (this.titleHasCommand(evidence)) return batch;
    const command = commandLine(args);
    if (!command && batches.length) return batch;
    const summary = argumentSummary(args);
    if (!summary.hidden && !summary.shortened) return batch;
    // A command of a few lines stays on screen with its title.
    const text = callCommand(args) ?? '';
    if (command && text.length <= 240 && text.split('\n').length <= 3)
      return batch;
    return html`<p class="call">
        ${inboxToolLabel(evidence)}:
        <code>${command?.text ?? summary.line}</code>${
          command?.text.endsWith('…')
            ? ` · ${command.length.toLocaleString('en-US')} characters`
            : !command && summary.hidden
              ? ` · ${summary.hidden} more`
              : nothing
        }
      </p>
      ${batch}`;
  }

  /** The quiet link that opens an optional reason, beside the actions. */
  private renderReasonLink(evidence: ApprovalEvidence): unknown {
    if (this.reasonOpen || evidence.require_reason) return nothing;
    return html`<button
      type="button"
      class="link-button"
      @click=${() => void this.openReason()}
    >
      Add a reason
    </button>`;
  }

  /**
   * The same field before and after somebody else decides, so whoever types
   * keeps the cursor and the text.
   */
  private renderReason(evidence: ApprovalEvidence, late: boolean): unknown {
    if (
      late ? !this.reason.trim() : !this.reasonOpen && !evidence.require_reason
    )
      return nothing;
    return html`<label for="reason"
        >${
          late
            ? 'Your reason. It was not sent.'
            : this.denyOnEnter
              ? `Reason (${evidence.require_reason ? 'required' : 'optional'}) · Enter to deny, Shift+Enter for a new line`
              : `Reason ${evidence.require_reason ? '(required)' : '(optional). The agent reads it if you deny.'}`
        }</label
      >
      <textarea
        id="reason"
        @keydown=${(event: KeyboardEvent) => {
          if (
            !this.denyOnEnter ||
            late ||
            event.key !== 'Enter' ||
            event.shiftKey ||
            event.ctrlKey ||
            event.metaKey ||
            event.altKey ||
            event.isComposing
          )
            return;
          event.preventDefault();
          if (!event.repeat) void this.decide(false);
        }}
        .value=${this.reason}
        maxlength="2000"
        @input=${(event: Event) => {
          this.reason = (event.target as HTMLTextAreaElement).value;
          if (this.row) typedReasons().set(this.row.id, this.reason);
          if (this.reason.trim()) this.message = '';
        }}
      ></textarea>`;
  }

  private renderCaseLinks(evidence: ApprovalEvidence): unknown {
    const rule = ruleLink(evidence);
    const id = encodeURIComponent(evidence.request_id);
    return html`<a
        data-case
        @pointerdown=${pressConsoleLink}
        href=${`/console/approvals/${id}`}
        >Open case</a
      >
      ${rule ? html`<a href=${rule.href}>${rule.label}</a>` : nothing}
      <a href=${`/console/audit?approval_id=${id}`}>Audit log</a>
      ${
        evidence.runtime_session_id
          ? html`<a
              href=${`/console/sessions/${encodeURIComponent(evidence.runtime_session_id)}`}
              >Open session</a
            >`
          : nothing
      }`;
  }

  private renderReadback(evidence: ApprovalEvidence): unknown {
    const row = this.row!;
    const status =
      this.done === null
        ? evidence.status
        : this.done
          ? 'approved'
          : 'declined';
    const mine =
      status === 'pending' && evidence.my_vote != null
        ? `You ${evidence.my_vote ? 'approved' : 'denied'}. Waiting on others.`
        : '';
    const decider = decidedBy(evidence, row.kind === 'questions');
    const when = row.decided_at;
    if (this.done !== null && this.said)
      return html`<div class="readback" role="status">
        <span>${this.said}</span>${this.renderCaseLinks(evidence)}
      </div>`;
    return html`<div class="readback" role="status">
      ${decisionChip(status === 'pending' ? 'waiting' : decidedState(status, evidence), row.kind === 'questions', evidence, evidence.did_not_run, evidence.awaiting_poll)}
      ${mine ? html`<span>${mine}</span>` : nothing}
      ${
        decider || when
          ? html`<span
              >${decider}${
                when
                  ? html`${decider ? ' · ' : ''}<time
                        datetime=${when}
                        title=${formatLocalDateTime(when)}
                        >${formatRelativeTime(when)}</time
                      >`
                  : nothing
              }</span
            >`
          : nothing
      }
      ${evidence.comment ? html`<span>“${visibleText(evidence.comment)}”</span>` : nothing}
      ${this.renderCaseLinks(evidence)}
    </div>`;
  }

  private renderQuestion(evidence: ApprovalEvidence): unknown {
    return html`${
        evidence.default_notice
          ? html`<p class="default-notice" data-testid="default-notice">
              ${timeoutNotice(evidence.default_notice, this.row?.deadline)}
            </p>`
          : nothing
      }<question-answer-panel
        compact
        decline-elsewhere
        ?question-shown=${(evidence.question ?? '').trim() === (this.row?.title ?? '').trim()}
        .question=${evidence.question ?? ''}
        .options=${evidence.options ?? []}
        .allowFreeText=${evidence.allow_free_text ?? true}
        .inputSchema=${evidence.question_schema ?? null}
        .items=${evidence.question_items ?? []}
        .submitting=${this.busy !== null}
        send-label=${this.chosen ? effectLabel('Send', this.chosen, 'Send answer') : 'Send answer'}
        @question-answer=${(event: CustomEvent<QuestionAnswerDetail>) =>
          this.decide(true, event.detail)}
        @question-dismiss=${() => this.decide(false)}
      ></question-answer-panel>`;
  }

  /**
   * The other ways a decision can continue the work. Picking one changes
   * what the buttons say; nothing is sent until one of them is pressed.
   */
  private renderWays(quiet = false): unknown {
    const plan = this.plan;
    const chosen = this.chosen;
    if (!plan || !chosen) return nothing;
    const ways = waysOf(plan);
    const label = 'Change what happens next';
    return html`<sl-dropdown placement="bottom-end" data-ways>
      ${
        quiet
          ? html`<button
              slot="trigger"
              type="button"
              class="link-button more"
              aria-label=${label}
            >
              Other ways<sl-icon
                name="chevron-down"
                aria-hidden="true"
              ></sl-icon>
            </button>`
          : html`<sl-button
              slot="trigger"
              size="small"
              caret
              title=${label}
              aria-label=${label}
              ?disabled=${this.held}
            ></sl-button>`
      }
      <sl-menu
        @sl-select=${(event: CustomEvent<{ item: { value: string } }>) => {
          this.way = ways[Number(event.detail.item.value)] ?? null;
          this.message = '';
        }}
      >
        ${ways.map(
          (way, index) =>
            html`<sl-menu-item
              type="checkbox"
              value=${String(index)}
              ?checked=${sameWay(way, chosen)}
              >${wayLabel(way)}</sl-menu-item
            >`
        )}
      </sl-menu>
    </sl-dropdown>`;
  }

  /** Under the buttons: the session, the machine and why. */
  private renderNext(): unknown {
    const plan = this.plan;
    const chosen = this.chosen;
    if (!plan || !chosen) return nothing;
    return html`<p class="next" data-next aria-live="polite">
      ${planLine(plan, chosen)}
    </p>`;
  }

  /** Declining is an answer. Dismiss, on the row, is none. */
  private renderDecline(): unknown {
    return html`<sl-dropdown placement="bottom-end">
      <button
        slot="trigger"
        type="button"
        class="link-button more"
        aria-label=${`More for ${visibleLine(this.row?.title ?? 'this question')}`}
      >
        More<sl-icon name="chevron-down" aria-hidden="true"></sl-icon>
      </button>
      <sl-menu
        @sl-select=${(event: CustomEvent<{ item: { value: string } }>) => {
          if (event.detail.item.value === 'decline') void this.decide(false);
        }}
      >
        <sl-menu-item value="decline" ?disabled=${this.held}
          >Decline to answer</sl-menu-item
        >
      </sl-menu>
    </sl-dropdown>`;
  }

  /** Deny with a reason: open what is left out, and ask for it. */
  async askReason(): Promise<void> {
    if (this.bar) {
      this.dispatchEvent(
        new CustomEvent('inbox-review', {
          detail: { reason: true },
          bubbles: true,
          composed: true,
          cancelable: true,
        })
      );
      return;
    }
    this.denyOnEnter = true;
    this.movedAt = performance.now();
    await this.openReason();
  }

  private async openReason(): Promise<void> {
    // The reason belongs to a decision, so it opens with what it is about.
    this.reviewed = true;
    this.reasonOpen = true;
    await this.updateComplete;
    // The browser counts a field under the sticky decision row as visible,
    // so focus alone would leave it there on a phone.
    const field = this.renderRoot.querySelector<HTMLTextAreaElement>('#reason');
    field?.focus({ preventScroll: true });
    field?.scrollIntoView({ block: 'center' });
  }

  /** Home keeps one link in view; the rest wait behind More. */
  private renderMore(evidence: ApprovalEvidence): unknown {
    const rule = ruleLink(evidence);
    return html`<sl-dropdown placement="bottom-end">
      <button
        slot="trigger"
        type="button"
        class="link-button more"
        aria-label=${`More for ${visibleLine(this.row?.title ?? 'this request')}`}
      >
        More<sl-icon name="chevron-down" aria-hidden="true"></sl-icon>
      </button>
      <sl-menu
        @sl-select=${(event: CustomEvent<{ item: { value: string } }>) => {
          switch (event.detail.item.value) {
            case 'details':
              this.review();
              break;
            case 'rule':
              if (rule) Router.go(rule.href);
              break;
            case 'reason':
              void this.openReason();
              break;
            case 'hide':
              this.dispatchEvent(
                new CustomEvent('inbox-hide', { bubbles: true, composed: true })
              );
          }
        }}
      >
        ${this.reviewed ? nothing : html`<sl-menu-item value="details">Show details</sl-menu-item>`}
        ${rule ? html`<sl-menu-item value="rule">${rule.label}</sl-menu-item>` : nothing}
        ${
          this.reasonOpen || evidence.require_reason
            ? nothing
            : html`<sl-menu-item value="reason">Add a reason</sl-menu-item>`
        }
        <sl-menu-item value="hide">Hide from Home</sl-menu-item>
      </sl-menu>
    </sl-dropdown>`;
  }

  /**
   * Deny, Approve, Open case and Add a reason, in one order everywhere. The
   * closed rows of Home and the Inbox put the decision last at the right edge; the DOM follows, so
   * focus order matches what is on screen.
   */
  private renderActions(evidence: ApprovalEvidence): unknown {
    if (this.undoable) return this.renderUndo();
    // The closed row names the step it takes: a call that must be read
    // first offers Review here and Approve only once it is open.
    const review = this.reviewFirst(evidence);
    const chosen = this.chosen;
    const approve = review
      ? html`<sl-button data-decide size="small" @click=${() => this.review()}
          >Review</sl-button
        >`
      : html`<sl-button
          data-decide
          size="small"
          variant="success"
          ?loading=${this.busy === 'approve'}
          ?disabled=${this.held || evidence.can_approve === false}
          @click=${() => this.decide(true)}
          >${this.approveLabel(chosen)}</sl-button
        >`;
    // A required reason is asked for in the open row, for either answer.
    const deny =
      this.closed && evidence.require_reason
        ? nothing
        : html`<sl-button
            ?data-decide=${this.compact || this.bar}
            size="small"
            ?loading=${this.busy === 'deny'}
            ?disabled=${this.held}
            @click=${() => this.decide(false)}
            >${chosen ? effectLabel('Deny', chosen) : 'Deny'}</sl-button
          >`;
    // Deny stays one press; the reason is its neighbour, never a step.
    const why =
      (this.bar || (this.compact && !this.reasonOpen)) &&
      !evidence.require_reason
        ? html`<sl-button
            data-deny-reason
            size="small"
            ?disabled=${this.held}
            @click=${() => void this.askReason()}
            aria-label="Deny with a reason"
            >Reason…</sl-button
          >`
        : nothing;
    if (this.bar) return html`${why}${deny}${approve}`;
    const edit =
      evidence.can_edit && !this.closed && !this.editing
        ? html`<sl-button
            data-edit
            size="small"
            aria-label="Edit the arguments"
            ?disabled=${this.held}
            @click=${() => void this.edit()}
            >Edit</sl-button
          >`
        : nothing;
    const open = html`<a
      data-case
      @pointerdown=${pressConsoleLink}
      href=${`/console/approvals/${encodeURIComponent(evidence.request_id)}`}
      >Open case</a
    >`;
    const rule = ruleLink(evidence);
    const draft = rule
      ? html`<a data-rule href=${rule.href}>${rule.label}</a>`
      : nothing;
    const ways = this.renderWays();
    return this.compact
      ? html`<span class="links">${open}${this.renderMore(evidence)}</span
          ><span class="decide">${why}${deny}${edit}${approve}${ways}</span>`
      : html`${deny}${edit}${approve}${ways}${open}${draft}${this.renderReasonLink(evidence)}`;
  }

  /** The words on Approve say when the call is not the one the agent sent. */
  private approveLabel(chosen: Way | null): string {
    const label = chosen ? effectLabel('Approve', chosen) : 'Approve';
    return this.editing && this.changed
      ? label.replace(/^Approve\b/, 'Approve with changes')
      : label;
  }

  render(): unknown {
    const row = this.row;
    const evidence = this.evidence;
    if (!row || !evidence) return nothing;
    const decided = row.state === 'decided' || this.done !== null;
    const question = row.kind === 'questions';
    if (this.reviewOnly)
      return html`${this.renderFacts(evidence, true)}
        <p class="consequence">${this.consequence(evidence)}</p>`;
    if (this.bar)
      return this.done !== null
        ? html`<span role="status"
            >${decisionChip(this.done ? 'approved' : 'declined', false, null, this.idle, this.later)}</span
          >`
        : html`<div
              class=${this.plan && this.plan.action !== 'reply' ? 'actions wide' : 'actions'}
              role="group"
              aria-label=${`Decide: ${requestTitle(row)}`}
            >
              ${this.renderActions(evidence)}
            </div>
            ${this.message ? html`<div role="alert">${this.message}</div>` : nothing}`;
    if (!decided && row.eligible && !evidence.own && !hasDecisionFacts(row))
      return html`<p class="consequence">
          The request details are incomplete. Review the case before deciding.
        </p>
        ${evidence.request_id ? html`<div class="actions"><a data-case href=${'/console/approvals/' + encodeURIComponent(evidence.request_id)}>Open case</a></div>` : nothing}`;
    // A held call that can still be decided here, with everything on show.
    const open =
      !decided &&
      !question &&
      !this.closed &&
      row.eligible &&
      !evidence.own &&
      !evidence.for_others;
    const late = decided && this.done === null && !question;
    return html`
      ${
        question
          ? nothing
          : !this.compact
            ? this.renderFacts(evidence)
            : html`<div>
                <slot name="title"></slot>
                <p class="said">${requestLine(row)}</p>
                ${
                  this.closed || decided
                    ? nothing
                    : html`<div class="review" tabindex="-1">
                        ${this.renderFacts(evidence)}
                        ${row.eligible && !evidence.own ? html`<p class="consequence">${this.consequence(evidence)}</p>` : nothing}
                      </div>`
                }
              </div>`
      }
      ${open && !this.compact ? html`<p class="consequence">${this.consequence(evidence)}</p>` : nothing}
      ${late ? this.renderReadback(evidence) : nothing}
      ${open || late ? this.renderEditor(evidence, late) : nothing}
      ${open || late ? this.renderReason(evidence, late) : nothing}
      ${open ? this.renderNoEdit(evidence) : nothing}
      ${
        decided
          ? late
            ? nothing
            : this.renderReadback(evidence)
          : evidence.own || evidence.for_others
            ? html`<p class="consequence">
                  ${evidence.own ? 'You asked for this call.' : nothing}
                  ${evidence.workflow ? `${approvalRouteLabel(evidence.workflow)} decides it.` : 'Another person decides it.'}
                </p>
                <div class="actions">${this.renderCaseLinks(evidence)}</div>`
            : !row.eligible
              ? html`<p class="consequence">
                  This request is no longer assigned to you.
                </p>`
              : question
                ? html`${this.renderQuestion(evidence)}
                    <div class="actions">
                      <a
                        data-case
                        @pointerdown=${pressConsoleLink}
                        href=${`/console/approvals/${encodeURIComponent(evidence.request_id)}`}
                        >Open case</a
                      >
                      ${this.renderWays(true)}${this.renderDecline()}
                    </div>
                    ${this.renderNext()}`
                : this.closed
                  ? html`<div class="actions">
                        ${this.renderActions(evidence)}
                      </div>
                      ${this.renderNext()}`
                  : html`<div class="decision">
                      ${this.renderCall(evidence)}
                      ${this.message && this.editing ? html`<div role="alert">${this.message}</div>` : nothing}
                      <div class="actions">${this.renderActions(evidence)}</div>
                      ${this.renderNext()}
                    </div>`
      }
      ${this.closed || !evidence.prompt_agent_id ? nothing : html`<p class="consequence" data-prompt-line>${claudePromptSettingLink(evidence.prompt_agent_id, currentConsoleSession()?.permissions)}</p>`}
      ${this.message && !(open && this.editing) ? html`<div role="alert">${this.message}</div>` : nothing}
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'inbox-decision': InboxDecision;
  }
}
