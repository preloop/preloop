import type { BudgetPolicy } from '../api';

export const ESTIMATE_BASIS = 'api_equivalent_estimate';

/** What a budget may count, in the words both consoles use. */
export const BASIS_CHOICES: Record<string, string> = {
  metered: 'Metered spend',
  [ESTIMATE_BASIS]: 'Estimated usage',
};

export const ESTIMATE_LABEL = 'Estimated usage at API prices, not a bill';

export const ESTIMATE_HELP =
  'Counts all usage at API prices, including subscription seats and Cursor. This is an estimate, not a bill, so this budget can only alert.';

/** Only a person and a team can have a budget on estimated usage. */
export function allowsEstimate(subjectType: string): boolean {
  return subjectType === 'user' || subjectType === 'team';
}

export function isEstimate(policy: Pick<BudgetPolicy, 'basis'>): boolean {
  return policy.basis === ESTIMATE_BASIS;
}

/** The period's amount on the budget's own basis. */
export function budgetAmount(
  policy: Pick<
    BudgetPolicy,
    'basis' | 'current_spend_usd' | 'current_estimate_usd'
  >
): number | null | undefined {
  return isEstimate(policy)
    ? policy.current_estimate_usd
    : policy.current_spend_usd;
}
