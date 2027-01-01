import { formatLocalDateTime } from './date';
import { visibleLine } from './visible-text';

/** What a decision does next, in the order the server tries them. */
export type ContinuationAction =
  'reply' | 'prompt' | 'prompt_parent' | 'resume' | 'start' | 'hold';

/** One other way of continuing that the item offers. */
export interface ContinuationAlternative {
  action: ContinuationAction;
  session_id: string | null;
  name: string | null;
}

/** `if_decided` on an Inbox item: the default and the alternatives. */
export interface IfDecided extends ContinuationAlternative {
  host: string | null;
  reason: string | null;
  /** How long a kept decision waits. Only with `hold`. */
  until?: string | null;
  alternatives: ContinuationAlternative[];
}

/** `continue_with` on a decision route. Omitted for the default. */
export interface ContinueWith {
  action: ContinuationAction;
  session_id?: string | null;
}

/** `continuation` in the answer of a decision route. */
export interface ContinuationReceipt {
  action: ContinuationAction;
  session_id: string | null;
  name: string | null;
  host: string | null;
  state: 'sent' | 'queued' | 'started' | 'failed';
  reason: string | null;
  fallback_from?: string[];
  until?: string | null;
  command_id?: string | null;
}

/** One entry of the menu beside a decision: the default or an alternative. */
export interface Way extends ContinuationAlternative {
  /** What the server does when nothing is chosen. */
  preset: boolean;
  /** Record the decision and start nothing. */
  recordOnly: boolean;
}

const ACTIONS: readonly string[] = [
  'reply',
  'prompt',
  'prompt_parent',
  'resume',
  'start',
  'hold',
];

const isAction = (value: unknown): value is ContinuationAction =>
  typeof value === 'string' && ACTIONS.includes(value);

const text = (value: unknown): string | null =>
  typeof value === 'string' && value.trim() ? value : null;

/**
 * The plan of a row, or null when the server sent none or one this console
 * cannot read. Without a plan the row is drawn as it was before plans.
 */
export function planOf(
  row: { if_decided?: unknown } | null | undefined
): IfDecided | null {
  const plan = row?.if_decided as Partial<IfDecided> | null | undefined;
  if (!plan || typeof plan !== 'object' || !isAction(plan.action)) return null;
  const alternatives = Array.isArray(plan.alternatives)
    ? plan.alternatives.filter((step) => step && isAction(step.action))
    : [];
  return {
    action: plan.action,
    session_id: text(plan.session_id),
    name: text(plan.name),
    host: text(plan.host),
    reason: text(plan.reason),
    until: text(plan.until),
    alternatives: alternatives.map((step) => ({
      action: step.action,
      session_id: text(step.session_id),
      name: text(step.name),
    })),
  };
}

/** A receipt as a decision route sent it, or null when it sent none. */
export function receiptOf(value: unknown): ContinuationReceipt | null {
  const receipt = value as Partial<ContinuationReceipt> | null | undefined;
  if (!receipt || typeof receipt !== 'object' || !isAction(receipt.action))
    return null;
  return {
    action: receipt.action,
    session_id: text(receipt.session_id),
    name: text(receipt.name),
    host: text(receipt.host),
    state: (['sent', 'queued', 'started', 'failed'] as const).includes(
      receipt.state as ContinuationReceipt['state']
    )
      ? (receipt.state as ContinuationReceipt['state'])
      : 'sent',
    reason: text(receipt.reason),
    fallback_from: Array.isArray(receipt.fallback_from)
      ? receipt.fallback_from.filter((step) => typeof step === 'string')
      : [],
    until: text(receipt.until),
    command_id: text(receipt.command_id),
  };
}

/**
 * The default first, then the alternatives. "Record only" is always the last
 * one, also when an older plan left it out.
 */
export function waysOf(plan: IfDecided): Way[] {
  const ways: Way[] = [
    {
      action: plan.action,
      session_id: plan.session_id,
      name: plan.name,
      preset: true,
      recordOnly: false,
    },
    ...plan.alternatives
      .filter((step) => step.action !== 'hold')
      .map((step) => ({ ...step, preset: false, recordOnly: false })),
  ];
  ways.push({
    action: 'hold',
    session_id: null,
    name: null,
    preset: false,
    recordOnly: true,
  });
  return ways;
}

/** What a chosen way sends. The default sends nothing. */
export function continueWith(way: Way | null | undefined): ContinueWith | null {
  if (!way || way.preset) return null;
  if (way.recordOnly) return { action: 'hold' };
  return { action: way.action, session_id: way.session_id };
}

/**
 * Whether two ways are the same entry of the menu. Each reading of a plan
 * builds its ways anew, so they are told apart by what they do.
 */
export function sameWay(
  one: Way | null | undefined,
  other: Way | null | undefined
): boolean {
  return (
    !!one &&
    !!other &&
    one.action === other.action &&
    one.session_id === other.session_id &&
    one.recordOnly === other.recordOnly &&
    one.preset === other.preset
  );
}

/**
 * A session by the name people gave it, and its machine. An agent is named
 * after its machine by default, so a name that ends in it says it already.
 */
function who(name: string | null, host: string | null, fallback = ''): string {
  const named = name ? visibleLine(name) : fallback;
  if (!host) return named;
  const on = `on ${visibleLine(host)}`;
  if (named.toLowerCase().endsWith(` ${on.toLowerCase()}`)) return named;
  return named ? `${named} ${on}` : on;
}

/** The entry of a way in the menu. */
export function wayLabel(way: Way): string {
  if (way.recordOnly) return 'Record only';
  const name = way.name ? visibleLine(way.name) : '';
  switch (way.action) {
    case 'prompt':
      return name ? `Wake ${name}` : 'Wake the asking session';
    case 'reply':
      return name ? `Reply to ${name}` : 'Reply to the session that asked';
    case 'prompt_parent':
      return name ? `Send to ${name}` : 'Send to the session that started it';
    case 'resume':
      return name ? `Resume ${name}` : 'Resume the session';
    case 'start':
      return 'Start a new session';
    default:
      return name ? `Keep for ${name}` : 'Keep until a session can use it';
  }
}

/** Longest session name on a button. The line under it has the whole name. */
const BUTTON_NAME = 28;

const short = (name: string): string =>
  name.length > BUTTON_NAME ? name.slice(0, BUTTON_NAME - 1) + '…' : name;

/** The pressed control: an approval, a denial or an answer. */
export type Verb = 'Approve' | 'Deny' | 'Send';

/**
 * The words on a decision button: the decision, and what it does next. A
 * waiting agent reads the decision itself, so nothing is added there.
 */
export function effectLabel(
  verb: Verb,
  way: Way,
  plain: string = verb
): string {
  if (way.recordOnly)
    return verb === 'Send'
      ? 'Record answer'
      : verb === 'Approve'
        ? 'Record approval'
        : 'Record denial';
  switch (way.action) {
    case 'prompt':
      return `${verb} and wake`;
    case 'reply':
      return plain;
    case 'prompt_parent':
      return verb === 'Send' && way.name
        ? `Send to ${short(visibleLine(way.name))}`
        : plain;
    case 'resume':
      return `${verb} and resume`;
    case 'start':
      return `${verb} and start a new session`;
    default:
      return `${verb} and keep`;
  }
}

/** A time as the line says it: today's by the clock, others with the day. */
function untilWords(until: string | null | undefined): string {
  return until ? formatLocalDateTime(until) : '';
}

/**
 * The line under the buttons: the session and the machine, why, and for how
 * long a kept decision waits. An alternative has no reason from the server,
 * so the line says only what it does.
 */
export function planLine(plan: IfDecided, way: Way): string {
  if (way.recordOnly)
    return 'Nothing is resumed or started. Your decision is recorded with the item.';
  if (!way.preset) {
    const name = way.name ? visibleLine(way.name) : '';
    switch (way.action) {
      case 'resume':
        return `Resumes ${name || 'the session that asked'}.`;
      case 'start':
        return name
          ? `Starts a new session of ${name} in the same directory.`
          : 'Starts a new session in the same directory.';
      case 'prompt_parent':
        return `Goes to ${name || 'the session that started it'} as a prompt.`;
      default:
        return `Goes to ${name || 'the session that asked'}.`;
    }
  }
  const where = who(plan.name, plan.host);
  const until = plan.action === 'hold' ? untilWords(plan.until) : '';
  const reason = plan.reason ? visibleLine(plan.reason) : '';
  return [
    where,
    [reason, until ? `Kept until ${until}.` : ''].filter(Boolean).join(' '),
  ]
    .filter(Boolean)
    .join(' · ');
}

/**
 * The part of a closed row's second line that says what a decision does.
 * Empty while the agent waits: the row then reads as it always did.
 */
export function planSummary(
  plan: IfDecided,
  what: 'decision' | 'answer'
): string {
  switch (plan.action) {
    case 'prompt':
      return `Your ${what} wakes ${who(plan.name, plan.host, 'the asking session')}`;
    case 'reply':
      return '';
    case 'prompt_parent':
      return `Your ${what} goes to ${who(plan.name, plan.host, 'the session that started it')}`;
    case 'resume':
      return `Your ${what} resumes ${who(plan.name, plan.host, 'the session that asked')}`;
    case 'start':
      return `Your ${what} starts a new session${plan.host ? ` on ${visibleLine(plan.host)}` : ''}`;
    default:
      return `Your ${what} is kept, no session starts now`;
  }
}

const TRIED: Record<string, string> = {
  resume: 'resume',
  start: 'start a new session',
  reply: 'reach the session',
  prompt: 'wake the session',
  prompt_parent: 'reach the session that started it',
};

/** What failed first, in the words of the line that follows it. */
function tried(steps: readonly string[]): string {
  const words = steps.map((step) => TRIED[step]).filter(Boolean);
  if (!words.length) return '';
  return `Could not ${words.join(' or ')}`;
}

/**
 * What a decision did next, in one sentence without its full stop: the
 * session and the machine, a fallback when the first way failed, and the
 * reason when nothing could be done.
 */
export function receiptLine(receipt: ContinuationReceipt): string {
  const { action, state } = receipt;
  const target = who(receipt.name, receipt.host);
  const reason = receipt.reason
    ? visibleLine(receipt.reason).replace(/\.$/, '')
    : '';
  const failedFirst = tried(receipt.fallback_from ?? []);
  if (state === 'failed') {
    const what = failedFirst || 'Could not continue the work';
    return reason ? `${what}: ${reason}` : what;
  }
  const until = untilWords(receipt.until);
  let did: string;
  switch (action) {
    case 'prompt':
      did =
        state === 'queued'
          ? 'Prompt queued for the asking session'
          : 'The session was told';
      break;
    case 'reply':
      if (reason && !receipt.command_id) return reason;
      did =
        state === 'queued'
          ? `Queued for ${target || 'the session'}`
          : `Sent to ${target || 'the session'}`;
      break;
    case 'resume':
      did =
        state === 'queued'
          ? `Queued to resume ${target || 'the session'}`
          : `Resumed ${target || 'the session'}`;
      break;
    case 'start': {
      const on = receipt.host ? ` on ${visibleLine(receipt.host)}` : '';
      did =
        state === 'queued'
          ? `Queued a new session${on}`
          : `Started a new session${on}`;
      break;
    }
    case 'hold':
      did = until
        ? `Kept until ${until}${receipt.name ? ` for ${visibleLine(receipt.name)}` : ''}`
        : failedFirst
          ? 'kept with the item'
          : reason || 'Kept with the item';
      break;
    default:
      did =
        state === 'queued'
          ? `Queued for ${target || 'the session'}`
          : `Sent to ${target || 'the session'}`;
  }
  if (!failedFirst) return did;
  if (action === 'start') return `${failedFirst}, ${lower(did)} instead`;
  return `${failedFirst}, ${lower(did)}`;
}

const lower = (words: string): string =>
  words ? words[0].toLowerCase() + words.slice(1) : words;

/** Whether a receipt says more than "the waiting agent has it". */
export function receiptIsNews(receipt: ContinuationReceipt | null): boolean {
  return (
    !!receipt &&
    !(
      receipt.action === 'reply' &&
      receipt.state === 'sent' &&
      !(receipt.fallback_from ?? []).length
    )
  );
}
