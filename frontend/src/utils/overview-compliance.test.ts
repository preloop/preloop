import { expect } from '@open-wc/testing';

import { agentsOverBudget, buildComplianceChecks } from './overview-compliance';

const policy = (
  id: string,
  spend: number | null,
  soft: number | null,
  hard: number | null
) => ({
  subject_type: 'managed_agent',
  subject_id: id,
  current_spend_usd: spend,
  soft_limit_usd: soft,
  hard_limit_usd: hard,
});

describe('agentsOverBudget', () => {
  it('counts an agent over its hard limit once, under hard only', () => {
    expect(
      agentsOverBudget([
        policy('a', 12, 5, 10),
        policy('a', 12, 5, null),
        policy('b', 6, 5, 10),
        policy('c', 1, 5, 10),
      ])
    ).to.deep.equal({ soft: 1, hard: 1 });
  });

  it('skips policies without a spend reading or an agent subject', () => {
    expect(
      agentsOverBudget([
        policy('a', null, 1, 1),
        { ...policy('b', 9, 1, 1), subject_type: 'account' },
      ])
    ).to.deep.equal({ soft: 0, hard: 0 });
  });
});

describe('buildComplianceChecks', () => {
  const base = {
    discoveredNotOnboarded: 1,
    unapprovedExtensions: 2,
    budgetPolicies: [policy('a', 6, 5, 10)],
    redactions: 3,
    policyBlocks: 4,
    startDay: '2026-11-01',
  };

  it('orders Now checks before the selected period', () => {
    const checks = buildComplianceChecks(base);
    const scopes = checks.map((c) => c.scope);
    expect(scopes.lastIndexOf('now')).to.be.lessThan(scopes.indexOf('period'));
    expect(checks.find((c) => c.id === 'over-soft-budget')?.value).to.equal(1);
    expect(checks.find((c) => c.id === 'redactions')?.href).to.contain(
      'start_date=2026-11-01'
    );
  });

  it('adds the runner check only where it exists', () => {
    expect(buildComplianceChecks(base).some((c) => c.id === 'outside-runner'))
      .to.be.false;
    expect(
      buildComplianceChecks({ ...base, outsideRequiredRunner: 0 }).some(
        (c) => c.id === 'outside-runner'
      )
    ).to.be.true;
  });

  it('reports a failed budget read as unavailable, not zero', () => {
    const checks = buildComplianceChecks({ ...base, budgetFailed: true });
    expect(checks.find((c) => c.id === 'over-hard-budget')?.value).to.equal(
      'unavailable'
    );
  });
});
