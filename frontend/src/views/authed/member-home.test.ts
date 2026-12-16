import { expect, fixture, html } from '@open-wc/testing';
import sinon from 'sinon';
import type { ConsolePlan, PlanStep } from '../../console-plan-api';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import { missingSignIns, type MemberHome } from './member-home';
import './member-home';

function step(
  key: string,
  state: PlanStep['state'],
  provider?: string
): PlanStep {
  return {
    key,
    state,
    evidence: 'Calls use your own sign-in.',
    href: '/console/tools',
    facts: provider ? { provider } : {},
  };
}

function plan(
  steps: PlanStep[],
  team: ConsolePlan['team'] = null
): ConsolePlan {
  return {
    outcomes: ['team'],
    can_edit: false,
    kind: 'personal',
    rails: [],
    team,
    personal: {
      steps,
      progress: {
        verified: steps.filter((s) => s.state === 'done').length,
        skipped: 0,
        total: steps.length,
      },
    },
  };
}

describe('Member Home', () => {
  beforeEach(async () => {
    await loadShoelaceTokens();
    localStorage.clear();
    // Needs you reads the routed Inbox; nothing is waiting here.
    sinon.stub(window, 'fetch').resolves(
      new Response(
        JSON.stringify({
          items: [],
          next_cursor: null,
          waiting: 0,
          by_kind: {},
        }),
        {
          headers: { 'Content-Type': 'application/json' },
        }
      )
    );
  });
  afterEach(() => sinon.restore());

  it('lists the own connection and one sign-in per provider', async () => {
    const view = await fixture<MemberHome>(
      html`<member-home
        .plan=${plan([
          step('connect', 'todo'),
          step('sign_in:a', 'done', 'Billing'),
          step('sign_in:b', 'todo', 'Support'),
        ])}
      ></member-home>`
    );
    const rail = view.shadowRoot!.querySelector('outcome-rail')!;
    await rail.updateComplete;
    const names = [...rail.shadowRoot!.querySelectorAll('.step')].map(
      (row) => row.querySelector(':scope > div > div:first-child')!.textContent
    );
    expect(names).to.deep.equal([
      'Connect an agent',
      'Sign in to Billing',
      'Sign in to Support',
    ]);
    const allows = view
      .shadowRoot!.querySelector('.allows')!
      .textContent!.replace(/\s+/g, ' ');
    expect(allows).to.contain('Cannot tell yet');
    expect(allows).to.contain('verify your access to Support');
    expect(allows).to.contain('Calls to Billing use your own sign-in');
  });

  it('keeps Needs you first and offers no account setup', async () => {
    const view = await fixture<MemberHome>(
      html`<member-home .plan=${plan([step('connect', 'done')])}></member-home>`
    );
    expect(view.shadowRoot!.firstElementChild!.localName).to.equal(
      'inbox-needs-you'
    );
    expect(view.shadowRoot!.textContent).not.to.contain('Start something new');
    expect(view.shadowRoot!.querySelector('plan-card')).to.equal(null);
    expect(
      view.shadowRoot!.querySelector('sl-button[variant="primary"]')
    ).to.equal(null);
  });

  it('shows only the team steps handed to this member', async () => {
    const assigned = {
      steps: [
        {
          ...step('agents', 'todo'),
          owner: { id: 'me', name: 'Me' },
          revision: 2,
        },
      ],
      progress: { verified: 0, skipped: 0, total: 1 },
      next: { key: 'agents', owner: { id: 'me', name: 'Me' } },
      rails: [],
    };
    const view = await fixture<MemberHome>(
      html`<member-home
        .plan=${plan([step('connect', 'done')], assigned)}
      ></member-home>`
    );
    expect(view.shadowRoot!.querySelector('plan-card')).to.exist;
  });

  it('lists only providers still missing a sign-in', () => {
    expect(
      missingSignIns([
        step('connect', 'todo'),
        step('sign_in:a', 'done', 'Billing'),
        step('sign_in:b', 'todo', 'Support'),
      ])
    ).to.deep.equal(['Support']);
  });
});
