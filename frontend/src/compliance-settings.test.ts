import { expect } from '@open-wc/testing';
import {
  alertForMode,
  changedContentConsequence,
  budgetSummary,
  complianceDefaults,
  complianceSectionHref,
  extensionMode,
  isRestrictedTool,
  noPoliciesConfigured,
  onboardingConsequence,
  optionsForMode,
  type PolicySnapshot,
} from './compliance-settings';
import type { EnforcementOptions } from './extension-enforcement-api';
import type { FleetRule } from './device-fleet-api';

const OPTIONS: EnforcementOptions = {
  block_unapproved_plugins: true,
  restrict_marketplaces: false,
  managed_hooks_only: false,
  block_user_project_skills: false,
  disable_skill_shell: false,
  disable_sideload_flags: false,
  deliver_to_devices: true,
  deny_unapproved_at_runtime: false,
};

const rule = (changes: Partial<FleetRule> = {}): FleetRule => ({
  rule: 'discovered_not_onboarded',
  enabled: true,
  channels: ['attention', 'email'],
  days: 7,
  ...changes,
});

const CLEAN: PolicySnapshot = {
  mode: 'record',
  onboardingRequired: false,
  runnerRequirement: 'optional',
  runnerOverrides: 0,
  budgetLimits: 0,
  restrictedTools: 0,
};

describe('compliance settings', () => {
  it('reads the extension mode from the stored policy and alert rule', () => {
    // protects=record/warn/block come from existing stores; fails_when=the
    // runtime deny or the fleet alert is ignored; no_claim=none.
    expect(extensionMode(OPTIONS)).to.equal('record');
    expect(extensionMode(OPTIONS, { enabled: true })).to.equal('warn');
    expect(
      extensionMode(
        { ...OPTIONS, deny_unapproved_at_runtime: true },
        { enabled: true }
      )
    ).to.equal('block');
  });

  it('changes only the runtime deny and keeps every other option', () => {
    // protects=a mode change never drops device restrictions set on the
    // Extensions tab; fails_when=other options are reset; no_claim=none.
    expect(optionsForMode(OPTIONS, 'block')).to.deep.equal({
      ...OPTIONS,
      deny_unapproved_at_runtime: true,
    });
    expect(
      optionsForMode({ ...OPTIONS, deny_unapproved_at_runtime: true }, 'warn')
    ).to.deep.equal(OPTIONS);
    expect([
      alertForMode('record'),
      alertForMode('warn'),
      alertForMode('block'),
    ]).to.deep.equal([false, true, null]);
  });

  it('says what happens to an agent that is not onboarded', () => {
    // protects=the consequence line; fails_when=days or channels are wrong;
    // no_claim=none.
    expect(onboardingConsequence(rule())).to.equal(
      'Opens a finding after 7 days and notifies by attention, email.'
    );
    expect(onboardingConsequence(rule({ days: 1, channels: [] }))).to.equal(
      'Opens a finding after 1 day.'
    );
    expect(onboardingConsequence(rule({ enabled: false }))).to.contain(
      'Not required'
    );
  });

  it('summarises budget limits and restricted tools', () => {
    // protects=the budget and policy block summaries; fails_when=zero limits
    // count or the seeded send-note policy counts as configured; no_claim=none.
    expect(budgetSummary([])).to.equal(null);
    expect(
      budgetSummary([
        { soft_limit_usd: 10, hard_limit_usd: 20 },
        { soft_limit_usd: 5, hard_limit_usd: 0 },
      ])
    ).to.equal('2 soft limits · 1 hard limit');
    expect(isRestrictedTool({ config_id: 'c', is_enabled: false })).to.equal(
      true
    );
    expect(isRestrictedTool({ config_id: null, is_enabled: false })).to.equal(
      false
    );
    expect(
      isRestrictedTool({
        name: 'send_note',
        source: 'builtin',
        config_id: 'c',
        is_enabled: false,
        access_rules: [{}],
      })
    ).to.equal(false);
  });

  it('offers set-up only when every setting was read and none is set', () => {
    // protects=the empty state never covers real policies; fails_when=a
    // failed read or any configured setting still shows "Set up compliance";
    // no_claim=none.
    expect(noPoliciesConfigured(CLEAN)).to.equal(true);
    expect(noPoliciesConfigured({ ...CLEAN, mode: null })).to.equal(false);
    expect(
      noPoliciesConfigured({ ...CLEAN, onboardingRequired: null })
    ).to.equal(false);
    expect(noPoliciesConfigured({ ...CLEAN, budgetLimits: null })).to.equal(
      false
    );
    expect(noPoliciesConfigured({ ...CLEAN, mode: 'warn' })).to.equal(false);
    expect(
      noPoliciesConfigured({ ...CLEAN, onboardingRequired: true })
    ).to.equal(false);
    expect(
      noPoliciesConfigured({ ...CLEAN, runnerRequirement: 'required' })
    ).to.equal(false);
    expect(noPoliciesConfigured({ ...CLEAN, restrictedTools: 2 })).to.equal(
      false
    );
  });

  it('lists only the defaults this edition and person can apply', () => {
    // protects=defaults match edition and RBAC; fails_when=a reader is
    // offered a default or the open-source edition is offered fleet rules;
    // no_claim=none.
    const keys = (o: Parameters<typeof complianceDefaults>[0]) =>
      complianceDefaults(o).map((d) => [d.key, d.title]);
    expect(
      keys({ fleet: true, canManageAgents: true, canManageFleet: true })
    ).to.deep.equal([
      ['extension-mode', 'Warn on unapproved extensions'],
      ['onboarding', 'Require discovered agents to be onboarded within 7 days'],
    ]);
    expect(
      keys({ fleet: false, canManageAgents: true, canManageFleet: false })
    ).to.deep.equal([['extension-mode', 'Block unapproved extensions']]);
    expect(
      keys({ fleet: true, canManageAgents: false, canManageFleet: false })
    ).to.deep.equal([]);
  });

  it('links to a section of the page', () => {
    // protects=the Overview card deep links; fails_when=an anchor drifts from
    // the row ids; no_claim=none.
    expect(complianceSectionHref('runner')).to.equal(
      '/console/settings/compliance#policy-runner'
    );
  });

  // protects=Block names only what the hook compares; fails_when=a mixed
  // bulk approve or an unchecked kind promises a refusal; no_claim=none.
  it('scopes the Block consequence to the kinds runtime denial compares', () => {
    for (const kinds of [
      ['skill'],
      ['command'],
      ['subagent'],
      ['skill', 'subagent'],
    ])
      expect(changedContentConsequence('block', kinds)).to.contain(
        'a changed version is refused until someone reviews it, on agents with the Preloop hook installed.'
      );
    expect(changedContentConsequence('block', ['mcp_server'])).to.contain(
      'matched by name: a changed version still runs.'
    );
    expect(changedContentConsequence('block', ['plugin'])).to.contain(
      'does not check a changed plugin: it still runs.'
    );
    for (const kinds of [[], ['skill', 'plugin'], ['hook', 'mcp_server']])
      expect(changedContentConsequence('block', kinds)).to.equal(
        'Unapproved extensions is set to Block: a changed skill, command or subagent is refused until someone reviews it, on agents with the Preloop hook installed. A changed plugin, hook or MCP server still runs.'
      );
    // Without Block every kind still runs, so the kind does not matter.
    expect(changedContentConsequence('warn', ['mcp_server'])).to.equal(
      changedContentConsequence('warn', ['skill'])
    );
  });
});
