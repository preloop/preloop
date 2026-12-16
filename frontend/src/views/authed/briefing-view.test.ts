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

import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import {
  mayRedirectToStart,
  pinsFitBeside,
  PINS_BESIDE_MIN_WIDTH,
  type BriefingView,
} from './briefing-view';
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
    setConsoleSession(null);
    localStorage.clear();
    invalidateApiCaches();
  });

  it('orders Needs you, Your plan, then the operator sections', async () => {
    const view = await mount();
    const order = [...view.shadowRoot!.querySelector('.stack')!.children].map(
      (el) => el.localName
    );
    expect(order).to.deep.equal(['inbox-needs-you', 'outcome-rail', 'div']);
    expect(
      [...view.shadowRoot!.querySelector('.lower')!.children].map(
        (el) => el.localName
      )
    ).to.deep.equal(['dashboard-view', 'pinned-views']);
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

  it('reserves no column, heading or gap for Pinned views without pins', async () => {
    const view = await mount();
    const root = view.shadowRoot!;
    const pins = root.querySelector('pinned-views')!;
    await pins.updateComplete;
    expect(pins.hidden).to.equal(true);
    expect(root.textContent).not.to.contain('Pinned views');
    const lower = root.querySelector<HTMLElement>('.lower')!;
    expect(
      getComputedStyle(lower).gridTemplateColumns.split(' ')
    ).to.have.length(1);
    expect(
      root.querySelector<HTMLElement>('dashboard-view')!.offsetWidth
    ).to.equal(lower.clientWidth);
  });

  it('puts pins below the sections unless they fit beside, and the last Unpin reclaims the width', async () => {
    setConsoleSession({
      enabled: true,
      permissions: [],
      cache: new ConsoleReadCache({
        scope: 'one',
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        accessRevision: '1',
      }),
    });
    localStorage.setItem(
      'preloop.console.pins:p:a:one',
      JSON.stringify([
        {
          list: 'inbox',
          name: 'Inbox: Decided',
          filters: { state: 'decided' },
        },
      ])
    );
    const view = await fixture<BriefingView>(
      html`<briefing-view style="display:block;width:1100px"></briefing-view>`
    );
    const root = view.shadowRoot!;
    const lower = root.querySelector<HTMLElement>('.lower')!;
    const pins = root.querySelector('pinned-views')!;
    await waitUntil(
      () => !pins.hidden && !!root.querySelector('dashboard-view')
    );
    const dashboard = root.querySelector<HTMLElement>('dashboard-view')!;
    // 1100 px is below the beside threshold: the pins sit under the sections.
    expect(pins.beside).to.equal(false);
    expect(dashboard.offsetWidth).to.equal(lower.clientWidth);
    expect(pins.offsetTop).to.be.at.least(
      dashboard.offsetTop + dashboard.offsetHeight
    );
    view.style.width = '1700px';
    await waitUntil(() => pins.beside);
    await view.updateComplete;
    expect(dashboard.offsetWidth).to.be.at.least(
      PINS_BESIDE_MIN_WIDTH - 18 * 16 - 16 - 1
    );
    expect(pins.offsetTop).to.equal(dashboard.offsetTop);
    pins.shadowRoot!.querySelector<HTMLButtonElement>('li button')!.click();
    await pins.updateComplete;
    expect(pins.hidden).to.equal(true);
    expect(dashboard.offsetWidth).to.equal(lower.clientWidth);
  });

  it('only puts pins beside a lower area that keeps the sections whole', () => {
    expect(pinsFitBeside(1150)).to.equal(false);
    expect(pinsFitBeside(PINS_BESIDE_MIN_WIDTH)).to.equal(true);
  });

  it('has no primary action and keeps Start something new for editors', async () => {
    const view = await mount();
    expect(
      view.shadowRoot!.querySelector('sl-button[variant="primary"]')
    ).to.equal(null);
    expect(
      view.shadowRoot!.querySelector('.head a.start')!.getAttribute('href')
    ).to.equal('/console/start');
  });

  it('shows no single-tab row and ages the sections own stamp', async () => {
    const view = await mount();
    const root = view.shadowRoot!;
    expect(root.querySelector('nav.tabs')).to.equal(null);
    expect(root.querySelector('.state')!.textContent).not.to.contain(
      'just now'
    );
    const updated = new Date(Date.now() - 5 * 60_000).toISOString();
    root.querySelector('dashboard-view')!.dispatchEvent(
      new CustomEvent('briefing-header', {
        detail: {
          updatedAt: updated,
          fleetMap: {
            timeRange: 'last-30',
            userId: 'u-1',
            instanceAdmin: false,
          },
        },
      })
    );
    await view.updateComplete;
    const stamp = root.querySelector(
      '.state relative-time-label'
    ) as HTMLElement & {
      timestamp: string;
    };
    expect(stamp.timestamp).to.equal(updated);
    expect(root.querySelector('.head fleet-map-launcher')).to.exist;
  });

  it('lets the sections keep Next steps only while no plan step shows', async () => {
    const view = await mount();
    const dashboard = view.shadowRoot!.querySelector(
      'dashboard-view'
    ) as HTMLElement & {
      planShown: boolean;
    };
    expect(dashboard.hasAttribute('plan-shown')).to.equal(true);
  });

  it('hands Next steps back to the sections when there is no plan', async () => {
    plan = { ...railPlan, kind: 'none', outcomes: [], rails: [] };
    const view = await mount();
    const dashboard = view.shadowRoot!.querySelector(
      'dashboard-view'
    ) as HTMLElement & {
      planShown: boolean;
    };
    await waitUntil(() => !view.shadowRoot!.querySelector('.slot[aria-busy]'));
    await view.updateComplete;
    expect(dashboard.hasAttribute('plan-shown')).to.equal(false);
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

  it('says so when the address names no outcome of the plan', async () => {
    const view = await mount();
    view.onAfterEnter({
      searchParams: new URLSearchParams('outcome=not-a-plan'),
    });
    await view.updateComplete;
    const note = view.shadowRoot!.querySelector('.unknown-outcome')!;
    expect(note.getAttribute('role')).to.equal('status');
    expect(note.textContent).to.contain('“not-a-plan” is not an outcome');
    view.onAfterEnter({ searchParams: new URLSearchParams('outcome=approve') });
    await view.updateComplete;
    expect(view.shadowRoot!.querySelector('.unknown-outcome')).to.equal(null);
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

  for (const enabled of [true, false]) {
    it(
      'limits personal sign-in to an active member in the new frame (enabled=' +
        enabled +
        ')',
      async () => {
        read = outcomes({ landing: 'member', can_edit: false });
        const cache = new ConsoleReadCache({
          scope: 'own',
          person: 'p',
          effectivePerson: 'p',
          account: 'acct',
          accessRevision: 'one',
        });
        setConsoleSession({ enabled, cache, permissions: [] });
        const fetch = window.fetch as sinon.SinonStub;
        fetch
          .withArgs(sinon.match(/agents\/connections\/setup/))
          .callsFake(async () =>
            json({
              member: 'self',
              sets: [],
              bound: null,
              slug: null,
              servers: [],
            })
          );
        fetch
          .withArgs(sinon.match(/agents\/connections[?]/))
          .callsFake(async () =>
            json({ items: [], total: 0, next_cursor: null })
          );
        const view = await mount();
        const root = view.shadowRoot!;
        await waitUntil(() => root.querySelector('member-home'));
        const launch = root.querySelector<HTMLButtonElement>('[data-connect]');
        expect(!!launch).to.equal(enabled);
        const dialog = () => root.querySelector('connect-agent');
        if (!enabled) {
          view.onAfterEnter({
            searchParams: new URLSearchParams('dialog=connect'),
          });
          await view.updateComplete;
          expect(dialog()).to.equal(null);
          return;
        }
        launch!.click();
        await waitUntil(() =>
          dialog()?.shadowRoot?.textContent?.includes(
            'Current inherited access'
          )
        );
        expect(
          dialog()!.shadowRoot!.querySelector('option[value=key]')
        ).to.equal(null);
        const reads = fetch
          .getCalls()
          .filter((c) => String(c.args[0]).includes('/agents/'));
        expect(reads.some((c) => String(c.args[0]).includes('own=true'))).to.be
          .true;
        expect(
          reads.every(
            (c) =>
              String(c.args[0]).includes('/agents/connections') &&
              (c.args[1]?.method ?? 'GET') === 'GET'
          )
        ).to.be.true;
        view.onAfterEnter({ searchParams: new URLSearchParams() });
        await view.updateComplete;
        expect(dialog()).to.equal(null);
        view.onAfterEnter({
          searchParams: new URLSearchParams('dialog=connect'),
        });
        await waitUntil(() => dialog());
        cache.dispose();
        await view.updateComplete;
        expect(dialog()).to.equal(null);
        expect(root.textContent).to.contain('Your access changed');
      }
    );
  }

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
