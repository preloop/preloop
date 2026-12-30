/**
 * The day's amount for the Preloop agent, in the words a person sees. The
 * panel, Find and Start all read it from the same server answer. It is a
 * small module on purpose, so launchers do not load the panel bundle.
 */

import { formatUsd } from '../utils/money';
import { recordRead } from '../views/authed/record-list';
import type { AgentAccess } from './preloop-agent-panel';

/**
 * Today's amounts, with money spent told apart from what requests in
 * progress reserve at their worst case. On the account's own model Preloop
 * charges nothing, so the amounts are labelled as an estimate.
 */
export function spendCopy(access: AgentAccess): string | null {
  const spent = Number(access.spent_usd);
  const reserved = Number(access.reserved_usd);
  if (
    access.spent_usd === null ||
    access.spent_usd === undefined ||
    !Number.isFinite(spent)
  )
    return null;
  const held = Number.isFinite(reserved) && reserved > 0;
  // An estimate of nothing may only mean the model has no price. A zero
  // amount would read as "this cost nothing", so none is shown.
  if (access.estimate && spent === 0 && !held)
    return 'no cost recorded (estimate, billed by your provider).';
  const total = Number(access.daily_usd ?? 0);
  const of =
    access.model_capped !== false && total > 0 ? ` of ${formatUsd(total)}` : '';
  const parts = [`${formatUsd(spent)} spent${of}`];
  if (held)
    parts.push(`${formatUsd(reserved)} reserved for requests in progress`);
  const note = access.estimate ? ' (estimate, billed by your provider)' : '';
  return `${parts.join(', ')}${note}.`;
}

const REVIEWS = 'Changes waiting for your review can still be approved.';

function clock(when: Date): string {
  return when.toLocaleTimeString([], {
    hour: '2-digit',
    minute: '2-digit',
    timeZoneName: 'short',
  });
}

/** Name the reset in the person's own time and zone. The server says it in UTC. */
export function withLocalReset(text: string, now = new Date()): string {
  const reset = new Date(
    Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() + 1)
  );
  return text.replace(/midnight UTC/g, clock(reset));
}

/** Whether only the day's amount stands in the way of another answer. */
export function closedForToday(access: AgentAccess): boolean {
  return !access.available && access.reason === 'daily_cap';
}

/** Say what fills the day, when that ends and what works until then. */
export function dailyCapCopy(access: AgentAccess): {
  title: string;
  body: string;
  action?: { label: string; href: string };
} {
  if (access.limit_cause === 'reserved')
    return {
      // A reservation is not money spent.
      title: 'Requests in progress are holding your daily limit.',
      body: `Nothing more was spent. ${spendCopy(access) ?? ''} Try again when they finish. ${REVIEWS}`,
    };
  if (access.cap_resets_at === null)
    return {
      title: 'The daily limit is lower than the price of one request.',
      body: 'An account admin can raise it in the agent settings.',
    };
  const builtIn = access.model_source === 'built_in';
  const own = builtIn && access.can_choose_model;
  const next = own
    ? ' To continue now, set a model with your own API key in Models.'
    : builtIn
      ? ' To continue now, ask an account admin to set a model with the account’s own API key.'
      : '';
  return {
    // An answer needs room for its worst case, so some money can be left.
    title:
      Number(access.remaining_usd ?? 0) > 0
        ? 'What is left of today’s amount does not cover another answer.'
        : builtIn
          ? 'Today’s amount for the built-in model is used up.'
          : 'You’ve reached your daily limit.',
    body: `${withLocalReset('It resets at midnight UTC.')}${next} ${REVIEWS}`,
    action: own ? { label: 'Open Models', href: '/console/models' } : undefined,
  };
}

/**
 * Use the server's membership decision, including rollouts open to everyone.
 * A daily limit still leaves history, and admins can finish account setup.
 */
export async function agentOffer(signal?: AbortSignal): Promise<{
  offered: boolean;
  notice: string;
} | null> {
  try {
    const access = await recordRead<AgentAccess>('/agent/eligibility', signal);
    if (closedForToday(access)) {
      const { title, body } = dailyCapCopy(access);
      return { offered: true, notice: `${title} ${body}` };
    }
    const denied =
      access.available === false &&
      ([
        'admins_only',
        'rollout',
        'no_access',
        'instance_off',
        'old_console',
      ].includes(access.reason) ||
        (access.reason === 'account_off' && access.can_manage === false) ||
        (access.reason === 'no_model' &&
          access.can_choose_model === false &&
          !access.can_manage));
    return { offered: !denied, notice: '' };
  } catch (error) {
    // The eligibility endpoint rejects non-personal sessions with 403.
    if ((error as { status?: number })?.status === 403)
      return { offered: false, notice: '' };
    // A failed read says nothing about membership. The panel can retry.
    return null;
  }
}

/** Why the agent takes no message today. */
export async function agentDayNotice(signal?: AbortSignal): Promise<string> {
  return (await agentOffer(signal))?.notice ?? '';
}
