import type { BudgetPolicy } from '../api';

const PERIOD_LABELS: Record<string, string> = {
  hourly: 'hourly budget',
  daily: 'daily budget',
  weekly: 'weekly budget',
  monthly: 'monthly budget',
  yearly: 'yearly budget',
  all_time: 'budget',
};

/**
 * The budget closest to its limit, for a compact "spend vs budget" figure.
 *
 * Only policies with a limit and a server-computed current spend count; the
 * hard limit is used, else the soft one. Returns null when none qualify.
 */
export function tightestBudget(
  policies: readonly BudgetPolicy[]
): { spentUsd: number; limitUsd: number; label: string } | null {
  let best: { spentUsd: number; limitUsd: number; label: string } | null = null;
  let bestRatio = -1;
  for (const policy of policies) {
    const limit = policy.hard_limit_usd ?? policy.soft_limit_usd;
    const spent = policy.current_spend_usd;
    if (limit == null || limit <= 0 || spent == null) continue;
    const ratio = spent / limit;
    if (ratio > bestRatio) {
      bestRatio = ratio;
      best = {
        spentUsd: spent,
        limitUsd: limit,
        label: PERIOD_LABELS[policy.period] ?? 'budget',
      };
    }
  }
  return best;
}
