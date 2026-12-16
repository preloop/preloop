import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
import type { ConsolePlan } from '../../console-plan-api';
import { Router } from '../../router';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';

// The operator sections are their own slice; a stand-in keeps this test on
// the order and the plan.
if (!customElements.get('dashboard-view'))
  customElements.define(
    'dashboard-view',
    class extends HTMLElement {
      connectedCallback(): void {
        this.textContent = 'Operator sections';
      }
    }
  );

import { mayRedirectToStart, type BriefingView } from './briefing-view';
import './briefing-view';

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const outcomes = (extra: Record<string, unknown> = {}) => ({
  revision: 'r'.repeat(64),
  choices: [],
  can_edit: true,
  landing: 'briefing',
  welcome_dismissed: false,
  legacy_intent: null,
  plan: false,
  ...extra,
});

const railPlan: ConsolePlan = {
  outcomes: ['approve'],
  can_edit: true,
  kind: 'rail',
  rails: [
    {
      outcome: 'approve',
      steps: [
        { key: 'server', state: 'todo', evidence: '', href: null, facts: {} },
        { key: 'rule', state: 'todo', evidence: '', href: null, facts: {} },
        { key: 'connect', state: 'todo', evidence: '', href: null, facts: {} },
        {
          key: 'decision',
          state: 'waiting',
          evidence: '',
          href: null,
          facts: {},
        },
      ],
      progress: { verified: 0, skipped: 0, total: 4 },
    },
  ],
  team: null,
  personal: null,
};

describe('Home in the new frame', () => {
  let read: Record<string, unknown>;
  let plan: ConsolePlan;
  let go: sinon.SinonStub;

  const mount = async (): Promise<BriefingView> => {
    const view = await fixture<BriefingView>(
      html`<briefing-view></briefing-view>`
    );
    await waitUntil(() => !view.shadowRoot!.querySelector('.slot[aria-busy]'));
    await view.updateComplete;
    return view;
  };

  beforeEach(async () => {
    await loadShoelaceTokens();
    localStorage.setItem('accessToken', 'test-only');
    read = outcomes();
    plan = railPlan;
    go = sinon.stub(Router, 'go');
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/console/outcomes')) return json(read);
      if (url.pathname.endsWith('/console/plan')) return json(plan);
      if (url.pathname.includes('/console/inbox'))
        return json({ items: [], next_cursor: null, waiting: 0, by_kind: {} });
      return json({ organization_name: 'Example Co' });
    });
  });

  afterEach(() => {
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
  });

  it('orders Needs you, Your plan, then the operator sections', async () => {
    const view = await mount();
    const order = [...view.shadowRoot!.querySelector('.stack')!.children].map(
      (el) => el.localName
    );
    expect(order).to.deep.equal([
      'inbox-needs-you',
      'outcome-rail',
      'dashboard-view',
    ]);
    expect(view.shadowRoot!.querySelector('h1')!.textContent).to.equal('Home');
  });

  it('keeps operator sections in place while checking an empty plan', async () => {
    let finish!: (value: Response) => void;
    const pending = new Promise<Response>((resolve) => (finish = resolve));
    (window.fetch as sinon.SinonStub)
      .withArgs(sinon.match(/console\/plan$/))
      .returns(pending);
    const view = await fixture<BriefingView>(
      html`<briefing-view></briefing-view>`
    );
    const root = view.shadowRoot!;
    await waitUntil(
      () =>
        !root
          .querySelector('inbox-needs-you')!
          .shadowRoot!.querySelector('[aria-busy]')
    );
    expect(root.querySelector('.slot[aria-busy]')).to.exist;
    const top = () => root.querySelector('dashboard-view')!.offsetTop;
    const before = top();
    finish(json({ ...railPlan, kind: 'none', outcomes: [], rails: [] }));
    await waitUntil(() => !root.querySelector('.slot[aria-busy]'));
    expect(top()).to.equal(before);
  });

  it('keeps Pinned views beside the sections, outside the six rows', async () => {
    const view = await mount();
    const home = view.shadowRoot!.querySelector('.home')!;
    expect([...home.children].map((el) => el.localName)).to.deep.equal([
      'div',
      'pinned-views',
    ]);
    expect(view.shadowRoot!.querySelector('.stack pinned-views')).to.equal(
      null
    );
  });

  it('has no primary action and keeps Start something new for editors', async () => {
    const view = await mount();
    expect(
      view.shadowRoot!.querySelector('sl-button[variant="primary"]')
    ).to.equal(null);
    expect(
      view.shadowRoot!.querySelector('a.start')!.getAttribute('href')
    ).to.equal('/console/start');
  });

  it('shows the team plan card for a team plan', async () => {
    plan = {
      ...railPlan,
      kind: 'team',
      rails: [],
      team: {
        steps: [
          {
            key: 'team',
            state: 'todo',
            evidence: '',
            href: null,
            facts: {},
            revision: 1,
            owner: { id: 'u', name: 'Jane Doe' },
          },
        ],
        progress: { verified: 0, skipped: 0, total: 1 },
        next: { key: 'team', owner: { id: 'u', name: 'Jane Doe' } },
        rails: [],
      },
    };
    const view = await mount();
    const card = view.shadowRoot!.querySelector('plan-card')!;
    await card.updateComplete;
    expect(card.shadowRoot!.querySelector('.summary')!.textContent).to.equal(
      '0 verified · 0 skipped · Bring the team next · Jane Doe'
    );
  });

  it('continues a chosen outcome and returns to the card on query-only moves', async () => {
    plan = {
      ...railPlan,
      kind: 'team',
      team: {
        steps: railPlan.rails[0].steps,
        progress: railPlan.rails[0].progress,
        next: null,
        rails: ['approve'],
      },
    };
    const view = await mount();
    expect(view.shadowRoot!.querySelector('plan-card')).to.exist;
    view.onAfterEnter({ searchParams: new URLSearchParams('outcome=approve') });
    await view.updateComplete;
    expect(
      view.shadowRoot!.querySelector('outcome-rail')?.rail?.outcome
    ).to.equal('approve');
    expect(view.shadowRoot!.querySelector('a[href="/console/plan"]')).to.exist;
    expect(view.shadowRoot!.querySelector('plan-card')).not.to.exist;
    view.onAfterEnter({ searchParams: new URLSearchParams() });
    await view.updateComplete;
    expect(view.shadowRoot!.querySelector('plan-card')).to.exist;
  });

  it('gives an invited member the personal Home', async () => {
    read = outcomes({ landing: 'member', can_edit: false });
    plan = {
      ...railPlan,
      can_edit: false,
      kind: 'personal',
      rails: [],
      personal: {
        steps: [
          {
            key: 'connect',
            state: 'todo',
            evidence: '',
            href: null,
            facts: {},
          },
        ],
        progress: { verified: 0, skipped: 0, total: 1 },
      },
    };
    const view = await mount();
    await waitUntil(() => view.shadowRoot!.querySelector('member-home'));
    expect(view.shadowRoot!.querySelector('a.start')).to.equal(null);
    expect(view.shadowRoot!.querySelector('dashboard-view')).to.equal(null);
    expect(go.called).to.be.false;
  });

  it('sends a new owner to Start only from a bare Home link', () => {
    const at = (pathname: string, search = '', hash = '') => ({
      pathname,
      search,
      hash,
    });
    expect(mayRedirectToStart('start', at('/console'))).to.be.true;
    expect(mayRedirectToStart('start', at('/console', '?tab=map'))).to.be.false;
    expect(mayRedirectToStart('start', at('/console', '', '#usage'))).to.be
      .false;
    expect(mayRedirectToStart('briefing', at('/console'))).to.be.false;
    expect(mayRedirectToStart('member', at('/console'))).to.be.false;
  });

  it('keeps Home when the outcome read fails', async () => {
    sinon.restore();
    go = sinon.stub(Router, 'go');
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/console/plan')) return json(railPlan);
      return json({ detail: 'down' }, 500);
    });
    const view = await mount();
    expect(go.called).to.be.false;
    expect(view.shadowRoot!.querySelector('h1')!.textContent).to.equal('Home');
  });
});
