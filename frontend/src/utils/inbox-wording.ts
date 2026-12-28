/**
 * The words of one Inbox notice, shared by the Inbox and Home: what the
 * dismissal choices do, what an HTTP status means, and the cause of a group
 * of failed requests. A cause is stated only when the server recorded it.
 */
import type { InboxRow } from '../console-inbox-item';

/** What a dismissal records: the same three reasons as everywhere else. */
export type DismissReason = 'expected' | 'snoozed' | 'fixed';

/** Hide an item whatever changes, until it is restored or the snooze ends. */
export const ANY_CHANGE = '*';

/** A budget asks again on its own: the choice never outlives the period. */
function isBudget(row: InboxRow): boolean {
  return row.kind === 'limits' && !!row.evidence.policy_id;
}

/** The choices in plain words, each with its effect. */
export function dismissChoices(
  row: InboxRow
): ReadonlyArray<readonly [DismissReason, string]> {
  // One finished run: it cannot be expected, snoozed or happen again.
  if (row.evidence.source === 'worker')
    return [['fixed', 'Mark as handled for everyone']];
  return [
    [
      'expected',
      isBudget(row)
        ? 'This is expected, hide it until the next period'
        : 'This is expected, do not tell me again',
    ],
    ['snoozed', 'Remind me in 7 days'],
    ['fixed', 'I fixed it, tell me if it returns'],
  ];
}

/** The write behind one choice. */
export function dismissBody(
  row: InboxRow,
  reason: DismissReason
): { fingerprint: string; reason: DismissReason; snooze_days?: number } {
  const own = row.fingerprint ?? '';
  const newest = row.evidence.newest_at;
  const fingerprint =
    row.evidence.source === 'zero_price'
      ? // The answer is about the model. A price set today leaves past
        // requests at $0, so only a later one asks again.
        reason === 'fixed' && typeof newest === 'string'
        ? `last:${newest}`
        : own
      : reason === 'fixed' || isBudget(row)
        ? own
        : ANY_CHANGE;
  return {
    fingerprint,
    reason,
    ...(reason === 'snoozed' ? { snooze_days: 7 } : {}),
  };
}

/** What was recorded, for the line that replaces the row. */
export function dismissedText(row: InboxRow, reason: DismissReason): string {
  if (row.evidence.source === 'worker')
    return `${row.title}: marked as handled for everyone.`;
  switch (reason) {
    case 'expected':
      return isBudget(row)
        ? `${row.title}: hidden for everyone until the next period.`
        : `${row.title}: marked as expected for everyone. It will not come back.`;
    case 'snoozed':
      return `${row.title}: hidden for everyone for 7 days.`;
    default:
      return `${row.title}: marked as fixed for everyone. It comes back if it happens again.`;
  }
}

export interface FailureCaller {
  type: 'agent' | 'flow';
  id: string;
  name: string;
  count: number;
}

export type FailureCause =
  | 'model_not_allowed'
  | 'budget'
  | 'limit_turns'
  | 'limit_tokens'
  | 'limit_spend'
  | 'limit_hosted'
  | 'limit_unpriced'
  | 'limit_unknown'
  | 'credential'
  | 'sign_in'
  | 'sign_in_renewing'
  | 'quota'
  | 'rate_limited'
  | 'provider_down'
  | 'content'
  | 'stopped'
  | 'refused';

/** Identical errors of one model, newest group first. */
export interface FailureGroup {
  at?: string | null;
  first_at?: string | null;
  count?: number;
  status_code?: number | null;
  error_class?: string | null;
  provider?: string | null;
  cause?: FailureCause;
  /** Newest requests read to name the callers. */
  sampled?: number;
  callers?: FailureCaller[];
  /** The provider had trouble and it has ended, so nothing is left to fix. */
  over?: boolean;
}

const STATUS: Record<number, string> = {
  400: 'the request was not valid',
  401: 'the sign-in was not accepted',
  402: 'payment is required',
  403: 'access was refused',
  404: 'the model or address was not found',
  408: 'the request took too long',
  413: 'the request was too large',
  422: 'the request was not valid',
  429: 'too many requests',
  499: 'the caller stopped waiting',
  500: 'the provider had an error',
  502: 'the provider could not be reached',
  503: 'the provider was not available',
  504: 'the provider took too long',
  529: 'the provider was overloaded',
};

/** "403, access was refused": the number and what it means. */
export function statusText(code: unknown, cause?: FailureCause): string {
  if (typeof code !== 'number') return 'No status recorded';
  // Preloop answers this 503 itself. The provider was never down.
  if (cause === 'sign_in_renewing')
    return `${code}, the sign-in was being renewed`;
  const meaning =
    STATUS[code] ??
    (code >= 500 ? 'the provider had an error' : 'the request was refused');
  return `${code}, ${meaning}`;
}

/** Who called: every name when the whole group was read, else the newest. */
export function callersText(group: FailureGroup): string {
  const callers = group.callers ?? [];
  if (!callers.length) return '';
  const names = callers.map((caller) => caller.name).join(', ');
  const sampled = group.sampled ?? 0;
  const named = callers.reduce((sum, caller) => sum + caller.count, 0);
  if (named < sampled) return `${names} and others`;
  return names;
}

/** Why it failed and what follows, in one or two sentences. */
export function causeText(group: FailureGroup, model: string): string {
  const provider = group.provider || 'The provider';
  const caller = (group.callers ?? [])[0]?.name ?? 'the caller';
  switch (group.cause) {
    case 'model_not_allowed':
      return `${model} is not on the list of models ${caller} may use, so Preloop refused the requests.`;
    case 'budget':
      return 'A budget was reached, so Preloop refused the requests.';
    case 'limit_turns':
      return `${caller} reached its limit of model calls per run, so Preloop refused the requests. The limit is a setting of the flow.`;
    case 'limit_tokens':
      return `${caller} reached its limit of tokens per run, so Preloop refused the requests. The limit is a setting of the flow.`;
    case 'limit_spend':
      return `${caller} reached its spend limit per run, so Preloop refused the requests. The limit is a setting of the flow.`;
    case 'limit_hosted':
      return 'The allowance for built-in models is used, so Preloop refused the requests. Built-in allowance in Spend shows when it renews and how to continue.';
    case 'limit_unpriced':
      return `A budget applies, but ${model} has no price, so Preloop refused the requests. Set a price for it.`;
    case 'limit_unknown':
      return 'A limit was reached, so Preloop refused the requests. Which limit was not recorded.';
    case 'credential':
      return `${provider} did not accept the key saved for this model.`;
    case 'sign_in':
      return `The subscription sign-in saved for ${model} is no longer valid. Sign in again where the agent runs, then reconnect the agent to Preloop.`;
    case 'sign_in_renewing':
      return `The subscription sign-in saved for ${model} was being renewed. Callers can retry later. If it keeps failing, open the agent where it runs.`;
    case 'quota':
      return `The ${group.provider || 'provider'} account has no credit or quota left. Add credit there, or use another key.`;
    case 'rate_limited':
      return `${provider} limits how fast requests may come. Callers can retry later. There is nothing to fix here.`;
    case 'provider_down':
      return `${provider} was not available. Callers can retry later. There is nothing to fix here.`;
    case 'content':
      return `${provider} refused the content of these requests.`;
    case 'stopped':
      return 'Model access was stopped for this account, so Preloop refused the requests.';
    default:
      return 'The provider refused these. No reason was recorded.';
  }
}
