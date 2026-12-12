import { expect } from '@open-wc/testing';
import {
  COLLAPSED_STEP_LIMIT,
  GUIDE_STEPS,
  RECOMMENDATION_STEP_ID,
  collapsedGuideSteps,
  guideInputsResolved,
  resolveGuideSteps,
  retainPinnedSteps,
  type GuideInputs,
  type ResolvedStep,
} from './guide-steps';

/** An empty account: nothing connected, nothing configured, RBAC off. */
function inputs(overrides: Partial<GuideInputs> = {}): GuideInputs {
  return {
    intent: 'govern',
    permissions: null,
    managedAgents: [],
    totalAgentsCount: 0,
    hasFlows: false,
    budgetPolicies: [],
    hasToolPolicy: false,
    hasToolApproval: false,
    userManagementEnabled: false,
    enabledUsersCount: 1,
    discoveredNotOnboarded: 0,
    unapprovedExtensions: 0,
    outsideRequiredRunner: undefined,
    flowExecutions: [],
    deliveryReportEnabled: null,
    recommendation: null,
    ...overrides,
  };
}

const ids = (steps: ResolvedStep[]) => steps.map((step) => step.id);
const find = (steps: ResolvedStep[], id: string) =>
  steps.find((step) => step.id === id);
const resolve = (overrides: Partial<GuideInputs> = {}, skipped = {}) =>
  resolveGuideSteps(inputs(overrides), skipped);

const connectedAgent = { onboarding_state: 'fully_onboarded' };
const registeredAgent = { onboarding_state: 'incomplete' };
const overHard = {
  subject_type: 'managed_agent',
  subject_id: 'agent-1',
  hard_limit_usd: 10,
  current_spend_usd: 12,
};
const withinLimit = { ...overHard, current_spend_usd: 1 };

function runs(flowId: string, statuses: string[]) {
  // Newest first: index 0 started most recently.
  return statuses.map((status, n) => ({
    flow_id: flowId,
    status,
    start_time: new Date(Date.UTC(2026, 10, 20, 12 - n)).toISOString(),
  }));
}

describe('guide steps catalogue', () => {
  // Protects AC 7: the table order is the tie-break inside a kind, so a
  // reordered or duplicated entry changes what the card shows first.
  it('has exactly 15 unique entries in the order of the table', () => {
    expect(ids(GUIDE_STEPS as unknown as ResolvedStep[])).to.deep.equal([
      'fix-discovered',
      'fix-runner',
      'fix-extensions',
      'fix-budget',
      'fix-not-connected',
      'fix-flow-failing',
      'setup-agent',
      'setup-tool',
      'setup-flow',
      'setup-budget',
      'setup-tool-policy',
      'grow-tool-approval',
      'grow-delivery-report',
      'grow-second-agent',
      'grow-invite',
    ]);
    expect(new Set(GUIDE_STEPS.map((d) => d.id)).size).to.equal(15);
  });

  // Protects AC 26: every row carries one short line of why. Rejects an
  // empty reason, one over 60 characters, or an exclamation mark.
  it('gives every entry a plain reason of at most 60 characters', () => {
    for (const def of GUIDE_STEPS) {
      const reason = def.reason(inputs());
      expect(reason, def.id).to.not.equal('');
      expect(reason.length, def.id).to.be.at.most(60);
      expect(reason, def.id).to.not.contain('!');
    }
  });

  describe('one test per entry', () => {
    // Each rejects a step that appears on the wrong input, ticks on the
    // wrong value, or points somewhere other than the table says.
    it('fix-discovered counts discovered agents and links to them', () => {
      const step = find(
        resolve({ discoveredNotOnboarded: 2 }),
        'fix-discovered'
      );
      expect(step?.label).to.equal('Onboard 2 discovered agents');
      expect(step?.done).to.be.false;
      expect(step?.target).to.deep.equal({
        href: '/console/agents#not-yet-governed',
      });
      // A zero count is not a row: no ticked "Onboard 0 discovered agents".
      expect(find(resolve(), 'fix-discovered')).to.be.undefined;
    });

    it('fix-runner applies only where the runner check exists', () => {
      expect(find(resolve(), 'fix-runner')).to.be.undefined;
      const step = find(resolve({ outsideRequiredRunner: 3 }), 'fix-runner');
      expect(step?.label).to.equal('Move 3 agents into a required runner');
      expect(step?.target).to.deep.equal({ href: '/console/settings/runners' });
    });

    it('fix-extensions counts unapproved extensions', () => {
      const step = find(resolve({ unapprovedExtensions: 1 }), 'fix-extensions');
      expect(step?.label).to.equal('Review 1 unapproved extension');
      expect(step?.target).to.deep.equal({
        href: '/console/settings/compliance',
      });
    });

    it('fix-budget counts agents over a limit and opens the limits dialog', () => {
      expect(find(resolve(), 'fix-budget'), 'no policies').to.be.undefined;
      expect(find(resolve({ budgetPolicies: [withinLimit] }), 'fix-budget')).to
        .be.undefined;
      const step = find(resolve({ budgetPolicies: [overHard] }), 'fix-budget');
      expect(step?.label).to.equal('1 agent over budget');
      expect(step?.target).to.deep.equal({ action: 'open-budget-limits' });
    });

    it('fix-not-connected counts registered agents that never connected', () => {
      expect(find(resolve(), 'fix-not-connected')).to.be.undefined;
      const step = find(
        resolve({
          managedAgents: [registeredAgent, registeredAgent],
          totalAgentsCount: 2,
        }),
        'fix-not-connected'
      );
      expect(step?.label).to.equal('Resume setup for 2 agents');
      expect(step?.target).to.deep.equal({ href: '/console/agents' });
    });

    // Protects AC 12 as well.
    it('resumes writable setup directly and counts verified SDK and tool-only agents', () => {
      const waiting = {
        id: 'agent/1',
        onboarding_state: 'waiting_for_local_config',
      };
      const managedAgents = [waiting, { ...registeredAgent, read_only: true }];
      const steps = resolve({ managedAgents });
      expect(find(steps, 'fix-not-connected')?.target).to.deep.equal({
        href: '/console/agents/agent%2F1?tab=credentials',
      });
      expect(find(steps, 'setup-agent')?.done).to.equal(false);
      expect(
        find(resolve({ managedAgents, permissions: [] }), 'fix-not-connected')
      ).not.to.exist;
      for (const agent of [
        { onboarding_state: 'mcp_proxy_only' },
        {
          ...registeredAgent,
          enrolled_via: 'operator_registration',
          total_requests: 1,
        },
      ]) {
        const ready = resolve({ managedAgents: [agent] });
        expect(find(ready, 'setup-agent')?.done).to.equal(true);
        expect(find(ready, 'fix-not-connected')).not.to.exist;
      }
    });

    it('fix-flow-failing needs three failed runs in a row, newest first', () => {
      const failing = find(
        resolve({
          hasFlows: true,
          flowExecutions: runs('flow-a', ['FAILED', 'FAILED', 'FAILED']),
        }),
        'fix-flow-failing'
      );
      expect(failing?.done).to.be.false;
      expect(failing?.label).to.equal('1 flow failed its last 3 runs');
      expect(failing?.target).to.deep.equal({ href: '/console/flows/flow-a' });

      const recovered = find(
        resolve({
          hasFlows: true,
          flowExecutions: runs('flow-a', ['FAILED', 'FAILED', 'SUCCEEDED']),
        }),
        'fix-flow-failing'
      );
      expect(recovered, 'two failures and a success').to.be.undefined;

      const two = find(
        resolve({
          hasFlows: true,
          flowExecutions: [
            ...runs('flow-a', ['FAILED', 'FAILED', 'FAILED']),
            ...runs('flow-b', ['FAILED', 'FAILED', 'FAILED']),
          ],
        }),
        'fix-flow-failing'
      );
      expect(two?.target).to.deep.equal({ href: '/console/flows' });
      expect(two?.fingerprint).to.match(/^2:/);
    });

    it('setup-agent ticks only once an agent is more than registered', () => {
      expect(find(resolve(), 'setup-agent')?.done).to.be.false;
      expect(
        find(
          resolve({ managedAgents: [registeredAgent], totalAgentsCount: 1 }),
          'setup-agent'
        )?.done
      ).to.be.false;
      expect(
        find(
          resolve({ managedAgents: [connectedAgent], totalAgentsCount: 1 }),
          'setup-agent'
        )?.done
      ).to.be.true;
    });

    it('setup-tool asks for a server once an agent is connected', () => {
      // Unknown server list: the step is not offered rather than guessed.
      expect(find(resolve(), 'setup-tool')).to.equal(undefined);
      const agent = { managedAgents: [connectedAgent], totalAgentsCount: 1 };
      const open = find(
        resolve({ ...agent, hasMcpServer: false }),
        'setup-tool'
      );
      expect(open?.done).to.be.false;
      expect(open?.label).to.equal('Connect a tool');
      expect(open?.target).to.deep.equal({
        href: '/console/tools?add_server=1',
      });
      expect(
        find(resolve({ ...agent, hasMcpServer: true }), 'setup-tool')?.done
      ).to.be.true;
      // It comes straight after the agent step, before limits and rules.
      const setup = ids(resolve({ ...agent, hasMcpServer: false })).filter(
        (id) => id.startsWith('setup-')
      );
      expect(setup.slice(0, 2)).to.deep.equal(['setup-agent', 'setup-tool']);
    });

    it('setup-flow ticks once a flow exists', () => {
      expect(find(resolve({ intent: 'flows' }), 'setup-flow')?.done).to.be
        .false;
      expect(
        find(resolve({ intent: 'flows', hasFlows: true }), 'setup-flow')?.done
      ).to.be.true;
    });

    it('setup-budget ticks once any budget policy exists', () => {
      expect(find(resolve(), 'setup-budget')?.done).to.be.false;
      expect(
        find(resolve({ budgetPolicies: [withinLimit] }), 'setup-budget')?.done
      ).to.be.true;
      expect(find(resolve(), 'setup-budget')?.target).to.deep.equal({
        action: 'open-budget-limits',
      });
    });

    it('setup-tool-policy follows hasToolPolicy', () => {
      expect(find(resolve(), 'setup-tool-policy')?.done).to.be.false;
      expect(find(resolve({ hasToolPolicy: true }), 'setup-tool-policy')?.done)
        .to.be.true;
    });

    it('grow-tool-approval follows hasToolApproval', () => {
      expect(find(resolve(), 'grow-tool-approval')?.done).to.be.false;
      expect(
        find(resolve({ hasToolApproval: true }), 'grow-tool-approval')?.done
      ).to.be.true;
    });

    it('grow-delivery-report applies only when the flag is readable', () => {
      expect(find(resolve(), 'grow-delivery-report'), 'null').to.be.undefined;
      expect(
        find(resolve({ deliveryReportEnabled: false }), 'grow-delivery-report')
          ?.done
      ).to.be.false;
      expect(
        find(resolve({ deliveryReportEnabled: true }), 'grow-delivery-report')
          ?.done
      ).to.be.true;
    });

    it('grow-second-agent applies after the first connected agent', () => {
      expect(find(resolve(), 'grow-second-agent')).to.be.undefined;
      const one = { managedAgents: [connectedAgent], totalAgentsCount: 1 };
      expect(find(resolve(one), 'grow-second-agent')?.done).to.be.false;
      expect(
        find(
          resolve({
            managedAgents: [connectedAgent, connectedAgent],
            totalAgentsCount: 2,
          }),
          'grow-second-agent'
        )?.done
      ).to.be.true;
    });

    it('grow-invite applies only with user management and opens the dialog', () => {
      expect(find(resolve(), 'grow-invite')).to.be.undefined;
      const step = find(
        resolve({ userManagementEnabled: true }),
        'grow-invite'
      );
      expect(step?.done).to.be.false;
      expect(step?.target).to.deep.equal({ action: 'open-invite' });
      expect(
        find(
          resolve({ userManagementEnabled: true, enabledUsersCount: 2 }),
          'grow-invite'
        )?.done
      ).to.be.true;
    });
  });

  describe('intent', () => {
    // Protects AC 8 (addendum A): a flows user with no agents is never told
    // to onboard one. Rejects a catalogue that ignores the declared intent.
    it('never offers agent steps to a flows user without agents', () => {
      const steps = resolve({ intent: 'flows' });
      expect(ids(steps)).to.not.include('setup-agent');
      expect(ids(steps)).to.not.include('grow-second-agent');
      expect(ids(steps)).to.include('setup-flow');
    });

    // Protects AC 8 (addendum A): once the account has a connected agent it
    // governs, whatever it declared. Rejects intent as the only filter.
    it('adds govern steps for a flows user once an agent is connected', () => {
      const steps = resolve({
        intent: 'flows',
        managedAgents: [connectedAgent],
        totalAgentsCount: 1,
      });
      expect(ids(steps)).to.include('grow-second-agent');
    });

    // Protects AC 25: a govern user with a flow gets the flow steps, with
    // setup-flow already done and the failing-flow check still applied.
    it('adds flows steps for a govern user once a flow exists', () => {
      const steps = resolve({
        intent: 'govern',
        hasFlows: true,
        flowExecutions: runs('flow-a', ['FAILED', 'FAILED', 'FAILED']),
      });
      expect(find(steps, 'setup-flow')?.done).to.be.true;
      expect(ids(collapsedGuideSteps(steps))).to.not.include('setup-flow');
      expect(find(steps, 'fix-flow-failing')?.done).to.be.false;
    });

    // AC 25: with no failing flow the check draws no "0 flows" row.
    it('draws no failing-flow row while every flow is healthy', () => {
      expect(
        find(
          resolve({ hasFlows: true, flowExecutions: [] }),
          'fix-flow-failing'
        )
      ).to.be.undefined;
    });

    // Open point 2: explore gets every setup step.
    it('gives an explorer every setup step', () => {
      const steps = resolve({ intent: 'explore' });
      expect(ids(steps).filter((id) => id.startsWith('setup-'))).to.deep.equal([
        'setup-agent',
        'setup-flow',
        'setup-budget',
        'setup-tool-policy',
      ]);
    });
  });

  describe('ranking and cap', () => {
    // Protects AC 9: an existing account that never chose keeps today's
    // three required steps, in today's order.
    it('shows the govern setup steps to a user who never chose', () => {
      expect(ids(collapsedGuideSteps(resolve()))).to.deep.equal([
        'setup-agent',
        'setup-budget',
        'setup-tool-policy',
      ]);
    });

    // Protects AC 10 and the cap of AC 14: a fix outranks every setup step,
    // and the collapsed list never grows past three.
    it('puts a fix first and caps the collapsed list at three', () => {
      const collapsed = collapsedGuideSteps(
        resolve({ discoveredNotOnboarded: 2, unapprovedExtensions: 1 })
      );
      expect(collapsed).to.have.length(COLLAPSED_STEP_LIMIT);
      expect(collapsed[0].id).to.equal('fix-discovered');
      expect(collapsed[0].label).to.equal('Onboard 2 discovered agents');
      expect(collapsed[1].id).to.equal('fix-extensions');
      expect(collapsed[2].id).to.equal('setup-agent');
    });

    // A pinned step keeps its row once done; an unpinned done step does not
    // take one. Rejects a list that swaps a ticked row for a new step.
    it('keeps a pinned step in place once it is done', () => {
      const steps = resolve({ budgetPolicies: [withinLimit] });
      expect(ids(collapsedGuideSteps(steps))).to.not.include('setup-budget');
      expect(
        ids(collapsedGuideSteps(steps, new Set(['setup-budget'])))
      ).to.deep.equal(['setup-agent', 'setup-budget', 'setup-tool-policy']);
    });
  });

  // Protects AC 13: with RBAC on, a step the viewer cannot act on is not
  // offered. Rejects "Set a spending limit" for someone without
  // manage_budgets.
  it('drops steps whose permission the viewer lacks', () => {
    const steps = resolve({ permissions: ['manage_agents'] });
    expect(ids(steps)).to.include('setup-agent');
    expect(ids(steps)).to.not.include('setup-budget');
    expect(ids(steps)).to.not.include('setup-tool-policy');
    // Steps without a permission stay.
    expect(
      ids(resolve({ permissions: [], unapprovedExtensions: 1 }))
    ).to.deep.equal(['fix-extensions']);
  });

  describe('unresolved and unavailable inputs', () => {
    // Protects AC 11: a failed or refused compliance read must not draw a
    // step, and a loading one must hold the whole card.
    it('draws no step for an unavailable or refused count', () => {
      const steps = resolve({
        discoveredNotOnboarded: 'unavailable',
        unapprovedExtensions: undefined,
        outsideRequiredRunner: 'unavailable',
      });
      expect(ids(steps)).to.not.include('fix-discovered');
      expect(ids(steps)).to.not.include('fix-extensions');
      expect(ids(steps)).to.not.include('fix-runner');
    });

    it('is unresolved while any compliance count is null', () => {
      expect(guideInputsResolved(inputs())).to.be.true;
      expect(guideInputsResolved(inputs({ discoveredNotOnboarded: null }))).to
        .be.false;
      expect(guideInputsResolved(inputs({ unapprovedExtensions: null }))).to.be
        .false;
      expect(guideInputsResolved(inputs({ outsideRequiredRunner: null }))).to.be
        .false;
    });
  });

  // The server caps a fingerprint at 128 characters. Rejects a fingerprint
  // built from the raw ids, which four UUIDs already push past the cap and
  // so made the skip a 422 that was silently lost.
  it('keeps the failing-flow fingerprint short and set-sensitive', () => {
    const uuid = (n: number) => `00000000-0000-4000-8000-00000000000${n}`;
    const failing = (ids: string[]) =>
      find(
        resolve({
          hasFlows: true,
          flowExecutions: ids.flatMap((id) =>
            runs(id, ['FAILED', 'FAILED', 'FAILED'])
          ),
        }),
        'fix-flow-failing'
      )!.fingerprint;
    const six = failing([1, 2, 3, 4, 5, 6].map(uuid));
    expect(six.length).to.be.at.most(128);
    expect(failing([uuid(1), uuid(2)])).to.not.equal(
      failing([uuid(1), uuid(3)])
    );
  });

  // A row the reader saw ticks instead of vanishing. Rejects a pinned fix
  // step that drops out of the list once its count reaches zero.
  it('keeps a pinned fix step, done, after its count reaches zero', () => {
    const before = resolve({
      managedAgents: [registeredAgent],
      totalAgentsCount: 1,
    });
    const pinned = new Map(
      before.filter((s) => s.id === 'fix-not-connected').map((s) => [s.id, s])
    );
    const after = retainPinnedSteps(
      resolve({ managedAgents: [connectedAgent], totalAgentsCount: 1 }),
      pinned
    );
    expect(after[0].id).to.equal('fix-not-connected');
    expect(after[0].done).to.be.true;
  });

  // Protects AC 18's second half: a skipped fix comes back when its count
  // changes. Rejects a skip keyed by id alone.
  it('lifts a skip when the fingerprint changes', () => {
    const skipped = { 'fix-discovered': '2' };
    expect(
      find(resolve({ discoveredNotOnboarded: 2 }, skipped), 'fix-discovered')
        ?.skipped
    ).to.be.true;
    expect(
      find(resolve({ discoveredNotOnboarded: 3 }, skipped), 'fix-discovered')
        ?.skipped
    ).to.be.false;
    expect(find(resolve({}, { 'setup-budget': '1' }), 'setup-budget')?.skipped)
      .to.be.true;
  });

  describe('external recommendation slot', () => {
    // v1 has no provider: nothing may appear from the slot.
    it('adds nothing while the slot is empty', () => {
      expect(ids(resolve())).to.not.include(RECOMMENDATION_STEP_ID);
    });

    it('appends a filled slot as the last grow step', () => {
      const steps = resolve({
        userManagementEnabled: true,
        recommendation: {
          title: 'Try an example',
          reason: 'An example reason.',
          href: '/console/example',
        },
      });
      const last = steps[steps.length - 1];
      expect(last.id).to.equal(RECOMMENDATION_STEP_ID);
      expect(last.kind).to.equal('grow');
      expect(last.label).to.equal('Try an example');
      expect(last.reason).to.equal('An example reason.');
      expect(last.target).to.deep.equal({ href: '/console/example' });
    });
  });
});
