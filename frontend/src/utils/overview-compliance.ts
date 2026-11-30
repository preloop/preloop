/**
 * The Overview Compliance card's checks, built from reads the console
 * already makes: Settings > Compliance (extension state counts), the
 * discovered agents list, the budget policies the Usage card holds, and the
 * period counts of `GET /overview/pulse`. Nothing here is a second source
 * of truth; each check names where its number comes from.
 */

import { complianceSectionHref, type SectionKey } from '../compliance-settings';

export type CheckScope = 'now' | 'period';

/** A measured count, `null` while it loads, `'unavailable'` after a failed read. */
export type CheckValue = number | null | 'unavailable';

export interface ComplianceCheck {
  id: string;
  scope: CheckScope;
  /** Plural label, read after the count ("3 unapproved extensions loaded"). */
  label: string;
  /** Singular label, for a count of one. */
  one: string;
  value: CheckValue;
  /** Where the evidence is. */
  href?: string;
  /** Instead of `href`: an event the host turns into a dialog. */
  action?: 'open-budget-limits';
  /** The row on Settings > Compliance that sets this check's policy. */
  section: SectionKey;
}

export interface BudgetPolicyLike {
  subject_type?: string | null;
  subject_id?: string | null;
  soft_limit_usd?: number | null;
  hard_limit_usd?: number | null;
  current_spend_usd?: number | null;
}

/**
 * Agents at or over a budget limit, each counted once.
 *
 * An agent over its hard limit is counted only there, never also under
 * soft. Policies with no current spend (an older server, a failed spend
 * read) are not evidence of anything and are skipped.
 */
export function agentsOverBudget(policies: BudgetPolicyLike[]): {
  soft: number;
  hard: number;
} {
  const hard = new Set<string>();
  const soft = new Set<string>();
  for (const policy of policies) {
    if (policy.subject_type !== 'managed_agent' || !policy.subject_id) continue;
    const spend = policy.current_spend_usd;
    if (spend == null) continue;
    const hardLimit = policy.hard_limit_usd ?? 0;
    const softLimit = policy.soft_limit_usd ?? 0;
    if (hardLimit > 0 && spend >= hardLimit) hard.add(policy.subject_id);
    else if (softLimit > 0 && spend >= softLimit) soft.add(policy.subject_id);
  }
  for (const id of hard) soft.delete(id);
  return { soft: soft.size, hard: hard.size };
}

export interface ComplianceInputs {
  discoveredNotOnboarded: CheckValue;
  unapprovedExtensions: CheckValue;
  /**
   * Agent harnesses that report outside a runner the account requires
   * (Enterprise runner policy). `undefined` where the check does not exist.
   */
  outsideRequiredRunner?: CheckValue;
  budgetPolicies: BudgetPolicyLike[] | null;
  budgetFailed?: boolean;
  redactions: CheckValue;
  policyBlocks: CheckValue;
  startDay?: string | null;
}

/** The card's rows, Now first, then the selected period. */
export function buildComplianceChecks(
  inputs: ComplianceInputs
): ComplianceCheck[] {
  const budget = inputs.budgetPolicies
    ? agentsOverBudget(inputs.budgetPolicies)
    : null;
  const budgetValue = (n: (b: { soft: number; hard: number }) => number) =>
    inputs.budgetFailed ? 'unavailable' : budget ? n(budget) : null;
  const day = inputs.startDay ? `&start_date=${inputs.startDay}` : '';
  const checks: ComplianceCheck[] = [
    {
      id: 'not-onboarded',
      section: 'onboarding',
      scope: 'now',
      label: 'discovered agents not onboarded',
      one: 'discovered agent not onboarded',
      value: inputs.discoveredNotOnboarded,
      href: '/console/agents#not-yet-governed',
    },
  ];
  if (inputs.outsideRequiredRunner !== undefined) {
    checks.push({
      id: 'outside-runner',
      section: 'runner',
      scope: 'now',
      // The available signal for agent approval: a harness the runner
      // policy requires to run under a governed runner, reporting outside one.
      label: 'agents outside a required runner',
      one: 'agent outside a required runner',
      value: inputs.outsideRequiredRunner,
      href: '/console/settings/runners',
    });
  }
  checks.push(
    {
      id: 'unapproved-extensions',
      section: 'extensions',
      scope: 'now',
      label: 'unapproved extensions loaded',
      one: 'unapproved extension loaded',
      value: inputs.unapprovedExtensions,
      href: complianceSectionHref('outOfPolicy'),
    },
    {
      id: 'over-hard-budget',
      section: 'budgets',
      scope: 'now',
      label: 'agents over hard budget',
      one: 'agent over hard budget',
      value: budgetValue((b) => b.hard),
      action: 'open-budget-limits',
    },
    {
      id: 'over-soft-budget',
      section: 'budgets',
      scope: 'now',
      label: 'agents over soft budget',
      one: 'agent over soft budget',
      value: budgetValue((b) => b.soft),
      action: 'open-budget-limits',
    },
    {
      id: 'redactions',
      section: 'redaction',
      scope: 'period',
      // Records rewritten by stored-row redaction batches.
      label: 'records redacted',
      one: 'record redacted',
      value: inputs.redactions,
      href: `/console/audit?event_type=redaction_applied${day}`,
    },
    {
      id: 'policy-blocks',
      section: 'blocks',
      scope: 'period',
      label: 'policy blocks',
      one: 'policy block',
      value: inputs.policyBlocks,
      href: `/console/audit?event_type=policy_deny${day}`,
    }
  );
  return checks;
}

/** One label per check, for "Checked: ..." under an all-clear. */
export const CHECK_NAMES: Record<string, string> = {
  'not-onboarded': 'agent onboarding',
  'outside-runner': 'required runners',
  'unapproved-extensions': 'extensions',
  'over-hard-budget': 'agent budgets',
  'over-soft-budget': 'agent budgets',
  redactions: 'redactions',
  'policy-blocks': 'policy blocks',
};
