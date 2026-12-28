/**
 * Which limit stopped a run, in words, and where it is changed.
 *
 * The server names the limit from its own refusal. A limit it could not name
 * is said to be unknown: "a spending limit" is wrong for most of them.
 */
import type { RepairChanges } from '../repair-api';

export type RunLimitSetting = Exclude<
  keyof RepairChanges,
  'prompt_template' | 'ai_model_id'
>;

export interface RunLimit {
  key: string;
  label: string;
  /** The flow field that holds it; null when it is not a flow setting. */
  setting: RunLimitSetting | null;
  allowed: number | null;
  /** The flow set none, so the default of this Preloop instance applied. */
  instance_default: boolean;
}

/** Each limit as the flow form labels it, with the same bounds. */
export const LIMIT_FIELDS: Record<
  RunLimitSetting,
  { label: string; min: number; max: number; step: number }
> = {
  max_iterations: {
    label: 'Maximum model calls per run',
    min: 1,
    max: 1_000_000,
    step: 1,
  },
  max_total_tokens: {
    label: 'Maximum tokens per run',
    min: 1,
    max: 2_000_000_000,
    step: 1,
  },
  max_budget: {
    label: 'Spend limit per run (USD)',
    min: 0.01,
    max: 1_000_000,
    step: 0.01,
  },
  timeout_seconds: {
    label: 'Execution timeout (seconds)',
    min: 60,
    max: 86_400,
    step: 1,
  },
};

/** "120 turns (model calls)", "$5", "90 minutes". */
export function limitAmount(setting: RunLimitSetting, value: number): string {
  if (setting === 'max_budget')
    return `$${value.toLocaleString('en-US', { maximumFractionDigits: 6 })}`;
  if (setting === 'timeout_seconds')
    return value % 60
      ? `${value.toLocaleString('en-US')} seconds`
      : value === 60
        ? '1 minute'
        : `${(value / 60).toLocaleString('en-US')} minutes`;
  const unit =
    setting === 'max_total_tokens'
      ? 'token'
      : value === 1
        ? 'turn (model call)'
        : 'turns (model calls)';
  return `${value.toLocaleString('en-US')} ${unit}${unit === 'token' && value !== 1 ? 's' : ''}`;
}

const KIND: Record<RunLimitSetting, string> = {
  max_iterations: 'turn limit',
  max_total_tokens: 'token limit',
  max_budget: 'spend limit',
  timeout_seconds: 'time limit',
};

/** What stopped the run, to follow the flow's name: "stopped at its ...". */
export function limitPredicate(limit: RunLimit): string {
  if (limit.setting) {
    const amount =
      limit.allowed === null ? '' : limitAmount(limit.setting, limit.allowed);
    const kind = KIND[limit.setting];
    if (limit.instance_default)
      return `stopped at the default ${kind}${amount ? ` of ${amount}` : ''} per run`;
    return `stopped at its own ${kind}${amount ? ` of ${amount}` : ''} per run`;
  }
  switch (limit.key) {
    case 'limit_budget':
      return 'was stopped by a budget';
    case 'limit_hosted':
      return 'was stopped because the allowance for built-in models is used';
    case 'limit_unpriced':
      return 'was stopped because a budget applies and its model has no price';
    case 'provider_rate_limit':
      return "was stopped by the model provider's rate limit";
    default:
      return 'was stopped by a limit';
  }
}

/**
 * The cause of a run a known limit stopped, in the words Runs groups it by.
 * Null when the run's own message says more than the limit's name.
 */
export function limitCauseLine(limit?: RunLimit | null): string | null {
  if (
    !limit?.key.startsWith('limit_') ||
    limit.key === 'limit_unknown' ||
    // Its refusal names the amounts, the renewal date and how to continue.
    limit.key === 'limit_hosted'
  )
    return null;
  return `${limit.label}. The run ${limitPredicate(limit)}.`;
}

/** The run used the most this setting takes, so raising it is no way out. */
export function limitAtMax(limit: RunLimit): boolean {
  return (
    limit.setting !== null &&
    limit.allowed !== null &&
    limit.allowed >= LIMIT_FIELDS[limit.setting].max
  );
}

/** What follows from it, when raising the flow's own setting is not enough. */
export function limitAdvice(limit: RunLimit): string {
  if (limitAtMax(limit))
    return 'This limit cannot be set higher. Shorten the task or use another model.';
  if (limit.setting)
    return limit.instance_default
      ? 'The flow sets no limit of its own. One set on the flow replaces the default.'
      : '';
  switch (limit.key) {
    case 'limit_budget':
      return 'Runs start again when the budget is raised or its period ends.';
    case 'limit_hosted':
      return 'Use your own model, or see when the allowance renews and how to add to it.';
    case 'limit_unpriced':
      return 'Set a price for the model, then run it again.';
    case 'provider_rate_limit':
      return 'The provider sets this limit, not Preloop. Run it again later, or use another model.';
    default:
      return 'The run did not record which one. Open the run to see its last calls.';
  }
}

/** The page that holds the limit, or null when Preloop has none for it. */
export function limitSettingHref(
  limit: RunLimit,
  flowId: string
): { href: string; label: string } | null {
  if (limit.setting)
    return {
      href: `/console/flows/${encodeURIComponent(flowId)}?edit=true&setting=${limit.setting}`,
      label: 'Open this setting',
    };
  if (limit.key === 'limit_budget')
    return { href: '/console/spend/budgets', label: 'Open Budgets' };
  if (limit.key === 'limit_hosted')
    return { href: '/console/spend/allowance', label: 'See how to continue' };
  if (limit.key === 'limit_unpriced')
    return { href: '/console/models', label: 'Open Models' };
  return null;
}

/**
 * Twice what stopped the run, or what the flow allows now if that is more.
 * Always an amount the field takes; null when there is no higher one.
 */
export function suggestedLimit(
  limit: RunLimit,
  current: number | null
): number | null {
  if (!limit.setting || limit.allowed === null) return current;
  if (limitAtMax(limit)) return null;
  if (current !== null && current > limit.allowed) return current;
  const { min, max, step } = LIMIT_FIELDS[limit.setting];
  // Round up to a whole step, without the noise of binary fractions.
  const steps = Math.ceil(Number(((limit.allowed * 2) / step).toFixed(6)));
  const twice = Number((steps * step).toFixed(2));
  return Math.min(Math.max(twice, min), max);
}
