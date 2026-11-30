import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './compliance-policy-settings';
import {
  SET_UP_TITLE,
  editionNote,
  type ComplianceAccess,
  type ComplianceSettingsDeps,
  type CompliancePolicySettings,
} from './compliance-policy-settings';
import type { EnforcementPolicy } from '../extension-enforcement-api';
import type { FleetRule, FleetRuleSet } from '../device-fleet-api';
import type { RunnerPolicy } from '../api/runner-policy';

const OWNER: ComplianceAccess = {
  fleet: true,
  runnerPolicy: true,
  manageAgents: true,
  viewFleet: true,
  manageFleet: true,
  viewPolicies: true,
  managePolicies: true,
  viewCost: true,
  manageBudgets: true,
};

const READER: ComplianceAccess = {
  ...OWNER,
  manageAgents: false,
  manageFleet: false,
  managePolicies: false,
  manageBudgets: false,
};

const OSS_OWNER: ComplianceAccess = {
  ...OWNER,
  fleet: false,
  runnerPolicy: false,
  viewFleet: false,
  manageFleet: false,
};

const policy = (deny = false): EnforcementPolicy => ({
  revision: 3,
  options: {
    block_unapproved_plugins: true,
    restrict_marketplaces: false,
    managed_hooks_only: false,
    block_user_project_skills: false,
    disable_skill_shell: false,
    disable_sideload_flags: false,
    deliver_to_devices: true,
    deny_unapproved_at_runtime: deny,
  },
  marketplaces: [],
});

const rules = (onboarding = false, alert = false): FleetRuleSet => ({
  items: [
    {
      rule: 'discovered_not_onboarded',
      enabled: onboarding,
      channels: [],
      days: 3,
    },
    { rule: 'unapproved_extension', enabled: alert, channels: ['email'] },
  ] as FleetRule[],
  unknown: { future_rule: { enabled: true } },
});

const runner = (
  requirement: RunnerPolicy['account']['requirement'] = 'optional'
): RunnerPolicy => ({
  account: {
    requirement,
    mandated_capabilities: requirement === 'required' ? ['flows'] : [],
    grace_days: 7,
    enforcement: 'warn',
  },
  roles: {},
  teams: {},
  stale_after_days: 14,
});

function deps(
  access: ComplianceAccess,
  overrides: Partial<ComplianceSettingsDeps> = {}
): ComplianceSettingsDeps & {
  [K in keyof ComplianceSettingsDeps]: sinon.SinonStub;
} {
  const base = {
    access: sinon.stub().resolves(access),
    enforcement: sinon.stub().resolves(policy()),
    saveEnforcement: sinon.stub().callsFake(async (p: EnforcementPolicy) => ({
      ...p,
      revision: p.revision + 1,
    })),
    fleetRules: sinon.stub().resolves(rules()),
    saveFleetRules: sinon
      .stub()
      .callsFake(
        async (items: FleetRule[], unknown: Record<string, unknown>) => ({
          items,
          unknown,
        })
      ),
    runnerPolicy: sinon.stub().resolves(runner()),
    saveRunnerPolicy: sinon.stub().callsFake(async (p: RunnerPolicy) => p),
    budgets: sinon.stub().resolves([]),
    tools: sinon.stub().resolves([]),
    confirm: sinon.stub().resolves(true),
  };
  return { ...base, ...overrides } as never;
}

async function mount(d: ComplianceSettingsDeps) {
  const el = await fixture<CompliancePolicySettings>(
    html`<compliance-policy-settings .deps=${d}></compliance-policy-settings>`
  );
  await waitUntil(
    () =>
      el.shadowRoot?.querySelector(
        '[data-testid="policy-settings"], [data-testid="settings-unavailable"]'
      ),
    'settings render'
  );
  return el;
}

const q = (el: Element, selector: string) =>
  el.shadowRoot!.querySelector(selector) as HTMLElement & { value: string };

async function choose(
  el: CompliancePolicySettings,
  selector: string,
  value: string
) {
  const select = q(el, selector);
  select.value = value;
  select.dispatchEvent(new Event('sl-change'));
  await waitUntil(() => !(el as unknown as { busy: string }).busy);
  await el.updateComplete;
}

describe('compliance-policy-settings', () => {
  it('shows one row per check with its current setting', async () => {
    // protects=the policy rows and their values; fails_when=a check has no
    // row or shows a setting other than the stored one; no_claim=mocked APIs.
    const d = deps(OWNER, {
      enforcement: sinon.stub().resolves(policy(true)),
      fleetRules: sinon.stub().resolves(rules(true)),
      runnerPolicy: sinon.stub().resolves({
        ...runner('required'),
        roles: { r1: runner().account },
      }),
      budgets: sinon
        .stub()
        .resolves([{ soft_limit_usd: 5, hard_limit_usd: 10 }]),
      tools: sinon.stub().resolves([{ config_id: 'c', is_enabled: false }]),
    });
    const el = await mount(d);
    const text = (id: string) =>
      q(el, `#${id}`).textContent!.replace(/\s+/g, ' ');
    expect(text('policy-extensions')).to.contain('Block');
    expect(text('policy-onboarding')).to.contain('Required');
    expect(text('policy-onboarding')).to.contain('after 3 days');
    expect(text('policy-runner')).to.contain('Required');
    expect(text('policy-runner')).to.contain('1 role or team override');
    expect(text('policy-budgets')).to.contain('1 soft limit · 1 hard limit');
    expect(text('policy-redaction')).to.contain('Sensitive data');
    expect(text('policy-blocks')).to.contain('1 tool restricted');
    expect(q(el, '[data-testid="setup"]')).to.equal(null);
    expect(q(el, '[data-testid="edition-note"]')).to.equal(null);
  });

  it('sets Block through the enforcement policy after confirmation', async () => {
    // protects=the extension mode control; fails_when=it saves without
    // confirming, drops other options or skips the revision; no_claim=mocked.
    const d = deps(OWNER);
    const el = await mount(d);
    await choose(el, '[data-control="extension-mode"]', 'block');
    expect(d.confirm.calledOnce).to.equal(true);
    const saved = d.saveEnforcement.firstCall.args[0] as EnforcementPolicy;
    expect(saved.revision).to.equal(3);
    expect(saved.options.deny_unapproved_at_runtime).to.equal(true);
    expect(saved.options.block_unapproved_plugins).to.equal(true);
    expect(d.saveFleetRules.called).to.equal(false);
  });

  it('sets Warn through the fleet alert rule and keeps unknown rules', async () => {
    // protects=warn mode reuses the fleet rule; fails_when=the alert rule is
    // not enabled or rules this page does not know are dropped; no_claim=mocked.
    const d = deps(OWNER);
    const el = await mount(d);
    await choose(el, '[data-control="extension-mode"]', 'warn');
    const [items, unknown] = d.saveFleetRules.firstCall.args as [
      FleetRule[],
      Record<string, unknown>,
    ];
    expect(
      items.find((r) => r.rule === 'unapproved_extension')?.enabled
    ).to.equal(true);
    expect(unknown).to.have.property('future_rule');
    expect(d.saveEnforcement.called).to.equal(false);
  });

  it('saves nothing when the confirmation is cancelled', async () => {
    // protects=nothing is applied silently; fails_when=a cancelled dialog
    // still writes; no_claim=mocked.
    const d = deps(OWNER, { confirm: sinon.stub().resolves(false) });
    const el = await mount(d);
    await choose(el, '[data-control="extension-mode"]', 'block');
    await choose(el, '[data-control="runner"]', 'required');
    expect(d.saveEnforcement.called).to.equal(false);
    expect(d.saveRunnerPolicy.called).to.equal(false);
    expect(q(el, '[data-control="extension-mode"]').value).to.equal('record');
  });

  it('requires onboarding with the days entered', async () => {
    // protects=the onboarding control; fails_when=the days or a default
    // channel are not saved; no_claim=mocked.
    const d = deps(OWNER);
    const el = await mount(d);
    const sw = q(el, '[data-control="onboarding"]') as HTMLElement & {
      checked: boolean;
    };
    sw.checked = true;
    sw.dispatchEvent(new Event('sl-change'));
    await waitUntil(() => d.saveFleetRules.called);
    const items = d.saveFleetRules.firstCall.args[0] as FleetRule[];
    expect(items.find((r) => r.rule === 'discovered_not_onboarded')).to.include(
      {
        enabled: true,
        days: 3,
      }
    );
    expect(
      items.find((r) => r.rule === 'discovered_not_onboarded')?.channels
    ).to.deep.equal(['attention']);
  });

  it('sets the account runner requirement and clears capabilities off Required', async () => {
    // protects=the runner control; fails_when=the whole policy is not sent
    // back or capabilities survive outside Required; no_claim=mocked.
    const d = deps(OWNER, {
      runnerPolicy: sinon.stub().resolves(runner('required')),
    });
    const el = await mount(d);
    await choose(el, '[data-control="runner"]', 'forbidden');
    const saved = d.saveRunnerPolicy.firstCall.args[0] as RunnerPolicy;
    expect(saved.account.requirement).to.equal('forbidden');
    expect(saved.account.mandated_capabilities).to.deep.equal([]);
    expect(saved.stale_after_days).to.equal(14);
  });

  it('opens the existing budget dialog', async () => {
    // protects=budgets reuse the shared dialog; fails_when=the button does
    // not open it; no_claim=dialog internals.
    const el = await mount(deps(OWNER));
    q(el, '[data-control="budgets"]').click();
    await el.updateComplete;
    expect(
      (q(el, 'budget-limits-dialog') as HTMLElement & { open: boolean }).open
    ).to.equal(true);
  });

  it('shows settings without controls to a reader', async () => {
    // protects=RBAC; fails_when=a reader sees a control or the admin-only
    // enforcement policy is requested; no_claim=server checks are separate.
    const d = deps(READER);
    const el = await mount(d);
    for (const control of ['extension-mode', 'onboarding', 'runner', 'budgets'])
      expect(q(el, `[data-control="${control}"]`), control).to.equal(null);
    expect(d.enforcement.called).to.equal(false);
    expect(q(el, '#policy-runner').textContent).to.contain('Optional');
    expect(q(el, '#policy-extensions').textContent).to.contain(
      'Visible to people who manage agents'
    );
    expect(q(el, '[data-testid="setup"]')).to.equal(null);
  });

  it('leads with set-up and applies the listed defaults in one step', async () => {
    // protects=the empty state; fails_when=defaults are not listed, applied
    // without the button, or applied beyond what was listed; no_claim=mocked.
    const d = deps(OWNER);
    const el = await mount(d);
    const setup = q(el, '[data-testid="setup"]');
    expect(setup.textContent).to.contain(SET_UP_TITLE);
    expect(
      [...setup.querySelectorAll('[data-default]')].map((li) =>
        li.getAttribute('data-default')
      )
    ).to.deep.equal(['extension-mode', 'onboarding']);
    expect(d.saveFleetRules.called).to.equal(false);
    q(el, '[data-testid="apply-defaults"]').click();
    await waitUntil(() => d.saveFleetRules.callCount === 2);
    const last = d.saveFleetRules.lastCall.args[0] as FleetRule[];
    expect(
      last.find((r) => r.rule === 'unapproved_extension')?.enabled
    ).to.equal(true);
    expect(last.find((r) => r.rule === 'discovered_not_onboarded')).to.include({
      enabled: true,
      days: 7,
    });
    expect(d.saveEnforcement.called).to.equal(false);
    expect(d.saveRunnerPolicy.called).to.equal(false);
  });

  it('applies only the defaults left ticked', async () => {
    // protects=each default is the person's choice; fails_when=an unticked
    // default is saved; no_claim=mocked.
    const d = deps(OWNER);
    const el = await mount(d);
    const box = q(
      el,
      '[data-default="onboarding"] sl-checkbox'
    ) as HTMLElement & {
      checked: boolean;
    };
    box.checked = false;
    box.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    q(el, '[data-testid="apply-defaults"]').click();
    await waitUntil(() => d.saveFleetRules.callCount === 1);
    await new Promise((r) => setTimeout(r, 0));
    const items = d.saveFleetRules.firstCall.args[0] as FleetRule[];
    expect(
      items.find((r) => r.rule === 'discovered_not_onboarded')?.enabled
    ).to.equal(false);
    expect(d.saveFleetRules.callCount).to.equal(1);
  });

  it('does not offer set-up when a setting could not be read', async () => {
    // protects=a failed read never reads as "no policies"; fails_when=set-up
    // shows over an unreadable budget list; no_claim=mocked.
    const d = deps(OWNER, { budgets: sinon.stub().rejects(new Error('x')) });
    const el = await mount(d);
    expect(q(el, '[data-testid="setup"]')).to.equal(null);
  });

  it('names what the paid editions add once, in the open-source edition', async () => {
    // protects=the OSS owner sees every row and one edition line, and the
    // OSS default is block; fails_when=the note repeats, a fleet route is
    // read, or warn is selectable; no_claim=mocked.
    const d = deps(OSS_OWNER);
    const el = await mount(d);
    expect(
      el.shadowRoot!.querySelectorAll('[data-testid="edition-note"]')
    ).to.have.length(1);
    expect(q(el, '[data-testid="edition-note"]').textContent).to.equal(
      editionNote(OSS_OWNER)
    );
    expect(d.fleetRules.called).to.equal(false);
    expect(d.runnerPolicy.called).to.equal(false);
    expect(q(el, '[data-control="extension-mode"]')).to.exist;
    expect(
      q(
        el,
        '[data-control="extension-mode"] sl-option[value="warn"]'
      ).hasAttribute('disabled')
    ).to.equal(true);
    expect(
      [
        ...q(el, '[data-testid="setup"]').querySelectorAll('[data-default]'),
      ].map((li) => li.textContent?.trim().split('\n')[0])
    ).to.have.length(1);
    q(el, '[data-testid="apply-defaults"]').click();
    await waitUntil(() => d.saveEnforcement.called);
    expect(
      (d.saveEnforcement.firstCall.args[0] as EnforcementPolicy).options
        .deny_unapproved_at_runtime
    ).to.equal(true);
  });

  it('treats an unreadable fleet rule as unknown for an editor', async () => {
    // protects=an editor (manage_agents without fleet access) never sees
    // Record over Warn, and set-up never shows over unread fleet policies;
    // fails_when=the mode reads Record, the control is offered or set-up
    // appears; no_claim=mocked APIs.
    const d = deps({
      ...OWNER,
      viewFleet: false,
      manageFleet: false,
    });
    const el = await mount(d);
    expect(d.fleetRules.called).to.equal(false);
    expect(q(el, '[data-testid="mode-unknown"]').textContent).to.contain(
      'could not be read'
    );
    expect(q(el, '[data-control="extension-mode"]')).to.equal(null);
    expect(q(el, '[data-testid="setup"]')).to.equal(null);
  });

  it('treats a rejected fleet rule read as unknown', async () => {
    // protects=a failed fleet read is not "no policies"; fails_when=set-up
    // shows or Record is claimed; no_claim=mocked APIs.
    const d = deps(OWNER, { fleetRules: sinon.stub().rejects(new Error('x')) });
    const el = await mount(d);
    expect(q(el, '[data-testid="setup"]')).to.equal(null);
    expect(q(el, '[data-testid="mode-unknown"]')).to.exist;
  });

  it('outlines the row a link names', async () => {
    // protects=the Overview deep link lands on its row; fails_when=reveal
    // misses the id; no_claim=scroll position.
    const el = await mount(deps(OWNER));
    expect(el.reveal('policy-budgets')).to.equal(true);
    expect(q(el, '#policy-budgets').classList.contains('highlight')).to.equal(
      true
    );
    expect(el.reveal('nowhere')).to.equal(false);
  });
});
