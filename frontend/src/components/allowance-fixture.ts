import type { AllowanceStatus } from '../allowance-api';

/** One account at 75 percent, for tests. */
export function allowance(
  overrides: Partial<AllowanceStatus> = {}
): AllowanceStatus {
  return {
    available: true,
    allowance: {
      basis: 'monthly',
      limit_usd: '10',
      spent_usd: '7.62',
      left_usd: '2.38',
      period_start: '2026-12-01',
      renews_on: '2027-01-01',
    },
    enforcement: { metered: true, active: false, starts_on: '2027-02-01' },
    credit_usd: '0',
    at_limit: ['Nothing stops yet. From 1 February 2027 they stop.', 'More.'],
    renewal: 'The allowance renews on 1 January 2027 (UTC).',
    ways: [
      {
        kind: 'credit',
        label: 'Buy credit',
        path: '/console/settings/plan#credit',
        detail: 'Credit pays after the allowance.',
      },
      {
        kind: 'own_model',
        label: 'Use your own model',
        path: '/console/spend/allowance#own-model',
        detail: 'Add a provider key.',
      },
    ],
    notice: {
      key: 'monthly:2026-12-01:75',
      line: 75,
      title: '75% of your monthly allowance for built-in models is used',
      text: 'You have used $7.62 of the $10.00.',
    },
    own_model: {
      default_model: 'Built-in one',
      default_is_built_in: true,
      flows: [{ id: 'f 1', name: 'Nightly triage' }],
      can_edit_models: true,
    },
    ...overrides,
  };
}
