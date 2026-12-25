/**
 * Spend and Gateway traffic in both frames: the new console mounts the
 * rebuilt bodies with one primary action and gives each older section a
 * page of its own; the old frame renders exactly as before.
 */
import { fixture, html, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import {
  beginConsoleSession,
  setConsoleSession,
  settleConsoleSession,
} from '../../console-session';
import { ConsoleReadCache } from '../../console-read-cache';
import './cost-view';
import './api-usage-view';
import type { CostView } from './cost-view';
import type { ApiUsageView } from './api-usage-view';

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('Spend and Gateway traffic frames', () => {
  let fetchStub: sinon.SinonStub;
  let previous: string;

  beforeEach(() => {
    const cache = new ConsoleReadCache({
      person: 'self',
      effectivePerson: 'self',
      scope: 'scope',
      accessRevision: '1',
      account: 'account',
    });
    setConsoleSession({ enabled: true, permissions: null, cache });
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    previous = location.href;
    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/auth/users/me'))
        return json({ permissions: ['view_cost', 'manage_budgets'] });
      // Every other read fails quietly: the frame is what is under test.
      return json({ detail: 'not in this test' }, 500);
    });
  });

  afterEach(() => {
    setConsoleSession(null);
    fetchStub.restore();
    resetConsolePreferencesForTest();
    history.replaceState({}, '', previous);
  });

  it('mounts the new Spend body with Set a budget on the new console', async () => {
    history.replaceState({}, '', '/console/spend');
    setNewConsoleForTest(true);
    const element = await fixture<CostView>(html`<cost-view></cost-view>`);
    const root = element.shadowRoot!;
    expect(root.querySelector('spend-console')).to.not.equal(null);
    const primary = root.querySelectorAll(
      'view-header sl-button[variant="primary"]'
    );
    expect(primary.length).to.equal(1);
    expect(primary[0].textContent!.trim()).to.equal('Set a budget');
    // One page, not the older one repeated under it.
    expect(root.querySelector('details') === null).to.equal(true);
    expect(root.querySelector('.toolbar') === null).to.equal(true);
    expect(
      fetchStub
        .getCalls()
        .some((call) => String(call.args[0]).includes('/cost/summary'))
    ).to.equal(false);
  });

  for (const [from, to, title] of [
    ['/console/spend?panel=pricing', '/console/spend/pricing', 'Pricing'],
    [
      '/console/cost/spend?panel=pricing&range=last-7',
      '/console/spend/pricing?range=last-7',
      'Pricing',
    ],
    [
      '/console/spend?tab=models#panel-pricing',
      '/console/spend/pricing?tab=models#panel-pricing',
      'Pricing',
    ],
    [
      '/console/spend?tab=issues',
      '/console/spend/breakdowns?tab=issues',
      'Breakdowns',
    ],
    [
      '/console/spend?provider=openai',
      '/console/spend/breakdowns?provider=openai',
      'Breakdowns',
    ],
    [
      '/console/spend?panel=imports',
      '/console/spend/imports',
      'Imports and reconciliation',
    ],
    ['/console/spend?panel=budgets', '/console/spend/budgets', 'Budgets'],
  ])
    it(`opens ${from} on the page that part became`, async () => {
      history.replaceState({}, '', from);
      setNewConsoleForTest(true);
      const element = await fixture<CostView>(html`<cost-view></cost-view>`);
      expect(location.pathname + location.search + location.hash).to.equal(to);
      const root = element.shadowRoot!;
      expect(
        root.querySelector('view-header')!.getAttribute('headerText')
      ).to.equal(title);
      expect(
        root.querySelector('spend-console:not([repriceOnly])') === null
      ).to.equal(true);
    });

  it('shows Spend again when the same view returns from one of its parts', async () => {
    history.replaceState({}, '', '/console/spend?panel=pricing');
    setNewConsoleForTest(true);
    const element = await fixture<CostView>(html`<cost-view></cost-view>`);
    history.replaceState({}, '', '/console/spend');
    element.onAfterEnter();
    await element.updateComplete;
    const root = element.shadowRoot!;
    expect(root.querySelector('spend-pricing-models') === null).to.equal(true);
    expect(root.querySelector('spend-console') === null).to.equal(false);
  });

  it('reads the rows of a breakdown beside the totals', async () => {
    const totals = Promise.withResolvers<Response>();
    const asked: string[] = [];
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/auth/users/me'))
        return json({ permissions: ['view_cost', 'manage_budgets'] });
      if (!url.pathname.endsWith('/cost/summary'))
        return json({ detail: 'not in this test' }, 500);
      const projection = url.searchParams.get('projection') ?? '';
      asked.push(projection);
      if (projection === 'headline') return totals.promise;
      return json({ ...summary, attribution: [] });
    });
    const summary = {
      period_start: '2026-12-01T00:00:00Z',
      period_end: '2026-12-24T00:00:00Z',
      total_requests: 3,
      successful_requests: 3,
      failed_requests: 0,
      estimated_cost: 1.5,
      token_usage: { total_tokens: 30 },
      requests_by_day: [],
      usage_by_model: [],
      usage_by_flow: [],
      usage_by_session: [],
    };
    history.replaceState({}, '', '/console/spend/breakdowns');
    setNewConsoleForTest(true);
    const element = await fixture<CostView>(html`<cost-view></cost-view>`);
    const root = element.shadowRoot!;
    await waitUntil(() => asked.includes('attribution'));
    expect(asked).to.include('headline');
    // An early answer waits for the totals it belongs to.
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(root.querySelector('sl-tab-panel')).to.equal(null);
    expect(root.querySelector('[aria-busy="true"]')).to.not.equal(null);
    // The table stands with its headers before any row is known.
    const pending = root.querySelector('[data-section="agents"]')!;
    const table = pending.querySelector('data-table')!;
    await waitUntil(() => table.querySelector('tr.skeleton-row'));
    expect(table.querySelector('thead')!.textContent).to.contain('Agent');
    expect(table.querySelectorAll('tr.skeleton-row')).to.have.length(8);
    expect(pending.textContent).to.contain('Loading agents…');
    totals.resolve(json(summary));
    await waitUntil(() => root.querySelector('sl-tab-panel[name="agents"]'));
    await waitUntil(
      () => !root.querySelector('[data-section="agents"][aria-busy="true"]')
    );
    expect(asked.filter((name) => name === 'attribution').length).to.equal(1);
  });

  it('settles a denied direct link on one message, not a loading page', async () => {
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/auth/users/me'))
        return json({ permissions: ['view_agents'] });
      if (url.pathname.includes('/cost/spend/'))
        return json({ detail: 'Permission denied: view_cost required' }, 403);
      return json({ detail: 'not in this test' }, 500);
    });
    history.replaceState({}, '', '/console/spend');
    setNewConsoleForTest(true);
    const cache = new ConsoleReadCache({
      person: 'self',
      effectivePerson: 'self',
      scope: 'scope',
      accessRevision: '1',
      account: 'account',
    });
    setConsoleSession({ enabled: true, permissions: null, cache });
    try {
      const element = await fixture<CostView>(html`<cost-view></cost-view>`);
      const body = element.shadowRoot!.querySelector('spend-console')!;
      await waitUntil(
        () =>
          body.shadowRoot!.textContent!.includes(
            'An admin can grant the required access.'
          ),
        'denied message'
      );
      await element.updateComplete;
      const status = element.shadowRoot!.querySelector('[data-console-status]');
      expect(status!.textContent).not.to.equal('Loading updates.');
      expect(body.shadowRoot!.querySelector('tr.group')).to.equal(null);
    } finally {
      setConsoleSession(null);
    }
  });

  it('waits for the frame on cold entry before starting old breakdowns', async () => {
    history.replaceState({}, '', '/console/spend');
    setNewConsoleForTest(false);
    beginConsoleSession();
    try {
      const element = await fixture<CostView>(html`<cost-view></cost-view>`);
      setNewConsoleForTest(true);
      settleConsoleSession();
      await waitUntil(() => element.shadowRoot!.querySelector('spend-console'));
      expect(element.shadowRoot!.querySelector('.toolbar') === null).to.equal(
        true
      );
    } finally {
      settleConsoleSession();
    }
  });

  it('keeps the old Spend page on the old frame', async () => {
    history.replaceState({}, '', '/console/cost/spend');
    setNewConsoleForTest(false);
    const element = await fixture<CostView>(html`<cost-view></cost-view>`);
    expect(element.shadowRoot!.querySelector('spend-console')).to.equal(null);
    expect(element.shadowRoot!.querySelector('spend-pricing-models')).to.equal(
      null
    );
  });

  it('mounts Gateway traffic with Export usage on the new console', async () => {
    history.replaceState({}, '', '/console/spend/gateway');
    setNewConsoleForTest(true);
    const element = await fixture<ApiUsageView>(
      html`<api-usage-view></api-usage-view>`
    );
    const root = element.shadowRoot!;
    const traffic = root.querySelector('gateway-console');
    expect(traffic).to.not.equal(null);
    const primary = root.querySelectorAll(
      'view-header sl-button[variant="primary"]'
    );
    expect(primary.length).to.equal(1);
    expect(primary[0].textContent!.trim()).to.equal('Export usage');
    (primary[0] as HTMLElement).click();
    await (traffic as HTMLElement & { updateComplete: Promise<unknown> })
      .updateComplete;
    const dialog = traffic!.shadowRoot!.querySelector(
      'sl-dialog[label="Export usage"]'
    )!;
    expect(dialog.hasAttribute('open')).to.be.true;
  });

  it('shows the traffic headline in the header', async () => {
    history.replaceState({}, '', '/console/spend/gateway');
    setNewConsoleForTest(true);
    const element = await fixture<ApiUsageView>(
      html`<api-usage-view></api-usage-view>`
    );
    element.shadowRoot!.querySelector('gateway-console')!.dispatchEvent(
      new CustomEvent('traffic-headline', {
        detail: 'Traffic includes one model with no price.',
        bubbles: true,
        composed: true,
      })
    );
    await element.updateComplete;
    await waitUntil(
      () =>
        element
          .shadowRoot!.querySelector('view-header')!
          .getAttribute('description') ===
        'Traffic includes one model with no price.'
    );
  });

  it('keeps the old Gateway traffic page on the old frame', async () => {
    history.replaceState({}, '', '/console/cost/gateway');
    setNewConsoleForTest(false);
    const element = await fixture<ApiUsageView>(
      html`<api-usage-view></api-usage-view>`
    );
    expect(element.shadowRoot!.querySelector('gateway-console')).to.equal(null);
  });
});

describe('Fix price handoff from Models', () => {
  let previous: string;
  beforeEach(() => {
    previous = location.href;
  });
  afterEach(() => {
    resetConsolePreferencesForTest();
    history.replaceState({}, '', previous);
  });

  type Handoff = {
    spendHandoff(since: string | null, alias: string): string | null;
  };

  async function view(): Promise<Handoff> {
    await import('./settings/ai-model-detail-view');
    return document.createElement('ai-model-detail-view') as unknown as Handoff;
  }

  it('returns to the same Spend selection with Apply to past usage open', async () => {
    setNewConsoleForTest(true);
    history.replaceState(
      {},
      '',
      '/console/models/m1?pricing=edit&back=' +
        encodeURIComponent('/console/spend?group=model&month=2026-11')
    );
    const href = (await view()).spendHandoff(
      '2026-11-03T00:00:00.000Z',
      'example-model'
    )!;
    const url = new URL(href, location.origin);
    expect(url.pathname).to.equal('/console/spend');
    expect(url.searchParams.get('group')).to.equal('model');
    expect(url.searchParams.get('month')).to.equal('2026-11');
    expect(url.searchParams.get('reprice')).to.equal('2026-11-03');
    expect(url.searchParams.get('reprice_model')).to.equal('example-model');
  });

  it('stays on Models without a Spend return, a past date or the new console', async () => {
    setNewConsoleForTest(true);
    history.replaceState(
      {},
      '',
      '/console/models/m1?pricing=edit&back=%2Fconsole%2Fai-models'
    );
    const element = await view();
    expect(element.spendHandoff('2026-11-03T00:00:00Z', 'a')).to.equal(null);
    history.replaceState({}, '', '/console/models/m1?back=%2Fconsole%2Fspend');
    expect(element.spendHandoff(null, 'a')).to.equal(null);
    expect(element.spendHandoff('2026-11-03T00:00:00Z', 'a')).to.not.equal(
      null
    );
    history.replaceState(
      {},
      '',
      '/console/models/m1?back=https%3A%2F%2Fexample.com%2Fconsole%2Fspend'
    );
    expect(element.spendHandoff('2026-11-03T00:00:00Z', 'a')).to.equal(null);
    setNewConsoleForTest(false);
    history.replaceState({}, '', '/console/models/m1?back=%2Fconsole%2Fspend');
    expect(element.spendHandoff('2026-11-03T00:00:00Z', 'a')).to.equal(null);
  });
});
