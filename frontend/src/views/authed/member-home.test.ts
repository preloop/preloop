import { expect, fixture, html } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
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
    expect(
      rail.shadowRoot!.querySelector('.step a')!.getAttribute('href')
    ).to.equal('/console?dialog=connect');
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

  it('offers to ask for a server only to someone who cannot connect one', async () => {
    const empty = plan([step('connect', 'todo')]);
    empty.personal!.samples = [];
    const open = async (permissions: string[]) => {
      setConsoleSession({
        enabled: true,
        permissions,
        cache: new ConsoleReadCache({
          account: 'account',
          person: 'person',
          effectivePerson: 'person',
          scope: 'account',
          accessRevision: '1',
        }),
      });
      const view = await fixture<MemberHome>(
        html`<member-home .plan=${empty}></member-home>`
      );
      return view.shadowRoot!.querySelector(
        '.allows a[href="/console/tools?dialog=ask"]'
      );
    };
    try {
      expect(await open(['view_mcp_servers'])).to.exist;
      expect(await open(['view_mcp_servers', 'create_mcp_servers'])).to.be.null;
      expect(await open([])).to.be.null;
    } finally {
      setConsoleSession(null);
    }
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

  it('names the effective role and sets, and shows all four evaluated outcomes', async () => {
    const body = plan([step('connect', 'todo')]);
    Object.assign(body.personal!, {
      role: {
        label: 'member',
        extra: ['Reviewer'],
        enforced: true,
        owner: false,
      },
      sets: ['Service tools', 'Support'],
      samples: ['allowed', 'approval_required', 'blocked', 'indeterminate'].map(
        (outcome) => ({
          outcome,
          tool_name: 'read_ticket',
          server_name: 'Help desk',
          identity: 'member',
          rule: null,
          workflow: null,
        })
      ),
      first_call: { href: '/console/approval/example', status: 'Refused' },
    });
    const view = await fixture<MemberHome>(
      html`<member-home .plan=${body}></member-home>`
    );
    const root = view.shadowRoot!;
    expect(root.querySelector('.identity')?.textContent).to.contain(
      'Member · Reviewer'
    );
    expect(root.querySelector('.identity')?.textContent).to.contain(
      'Service tools and Support'
    );
    expect(
      [...root.querySelectorAll('sl-badge')].map((badge) => badge.textContent)
    ).to.eql(['Allowed', 'Held', 'Refused', 'Cannot tell yet']);
    expect(root.querySelector('a')?.getAttribute('href')).to.equal(
      '/console/approval/example'
    );
    expect(root.textContent).to.contain('Your own sign-in');
  });

  it('settles an expired attempt with a single targeted passive Home read', async () => {
    localStorage.setItem('accessToken', 'inert');
    const pending = step('sign_in:b', 'todo', 'Support');
    Object.assign(pending.facts, {
      server_id: 'b',
      auth_type: 'oauth',
      member_connection_state: 'connecting',
    });
    const fetch = window.fetch as sinon.SinonStub;
    const target = fetch
      .withArgs('/api/v1/upstream-connections?server_id=b')
      .callsFake(async () =>
        Response.json([
          {
            server_id: 'b',
            name: 'Support',
            auth_type: 'oauth',
            can_administer: true,
            state: 'reconnect_required',
            sign_in_error: 'expired',
          },
        ])
      );
    const clock = sinon.useFakeTimers({
      toFake: ['setTimeout', 'clearTimeout'],
    });
    try {
      const view = await fixture<MemberHome>(
        html`<member-home .plan=${plan([pending])}></member-home>`
      );
      const rail = view.shadowRoot!.querySelector('outcome-rail')!;
      await rail.updateComplete;
      rail
        .shadowRoot!.querySelector<HTMLButtonElement>('.step button')!
        .click();
      await clock.tickAsync(100);
      expect(target.callCount).to.equal(0);
      await clock.tickAsync(30000);
      const root = view.shadowRoot!.querySelector(
        'upstream-connections'
      )!.shadowRoot!;
      expect(root.textContent).to.include('Request expired');
      expect(root.textContent).to.include('Retry');
      await clock.tickAsync(60000);
      expect(target.callCount).to.equal(1);
      expect(target.firstCall.args[1].cache).to.equal('no-store');
      expect(
        fetch
          .getCalls()
          .filter((c) => String(c.args[0]).includes('upstream-connections'))
      ).to.have.length(1);
    } finally {
      clock.restore();
      localStorage.clear();
    }
  });

  it('opens only the missing provider without the administrative connection list', async () => {
    const missing = step('sign_in:b', 'todo', 'Support');
    Object.assign(missing.facts, {
      server_id: 'b',
      auth_type: 'bearer',
      member_connection_state: 'reconnect_required',
    });
    const body = plan([step('sign_in:a', 'done', 'Billing'), missing]);
    const view = await fixture<MemberHome>(
      html`<member-home .plan=${body}></member-home>`
    );
    const rail = view.shadowRoot!.querySelector('outcome-rail')!;
    await rail.updateComplete;
    rail.shadowRoot!.querySelector<HTMLButtonElement>('.step button')!.click();
    await view.updateComplete;
    const provider = view.shadowRoot!.querySelector('upstream-connections')!;
    expect(provider.personal?.server_id).to.equal('b');
    expect(provider.personal?.name).to.equal('Support');
    expect(provider.shadowRoot?.textContent).to.contain('Needs sign-in');
    expect(
      (window.fetch as sinon.SinonStub)
        .getCalls()
        .some((call) => String(call.args[0]).includes('/upstream-connections'))
    ).to.be.false;
  });
});
