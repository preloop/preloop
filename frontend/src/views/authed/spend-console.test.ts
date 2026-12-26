import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../../utils/console-preferences';
import { Router } from '../../router';
import { fixture, html, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import './spend-console';
import { ConsoleReadCache } from '../../console-read-cache';
import {
  currentConsoleSession,
  setConsoleSession,
} from '../../console-session';
import { forgetPriceGapTargets } from '../../components/price-gap-fix';
import {
  type SpendConsole,
  fixPriceHref,
  lineRuns,
  niceStep,
  rangeLabel,
  readSelection,
  stateVariant,
} from './spend-console';
import type {
  SpendAttention,
  SpendGroup,
  SpendGroups,
  SpendSeries,
} from '../../spend-api';

const WINDOW = {
  range: 'period' as const,
  start: '2026-11-01T00:00:00Z',
  end: '2026-12-01T00:00:00Z',
  prior_start: '2026-10-01T00:00:00Z',
  label: 'November',
  closed: true,
};

function series(): SpendSeries {
  const points = Array.from({ length: 30 }, (_, i) => ({
    date: `2026-11-${String(i + 1).padStart(2, '0')}`,
    amount: i === 4 ? null : 10,
    cumulative: i === 4 ? null : 10 * (i + 1),
    requests: 3,
    unpriced: 0,
  }));
  return {
    window: WINDOW,
    points,
    total: 1284,
    unpriced_requests: 0,
    last_observed: '2026-11-30',
    limit: {
      policy_id: 'p1',
      period: 'monthly',
      limit_usd: 1500,
      threshold_usd: 1200,
      label: 'Monthly limit',
    },
    remaining_usd: 216,
    limit_note: null,
  };
}

function group(i: number, patch: Partial<SpendGroup> = {}): SpendGroup {
  return {
    key: `user-${i}`,
    label: `Person ${i}`,
    amount: 100 - i,
    share: 0.01,
    trend: 0.18,
    trend_note: null,
    state: 'Estimated',
    requests: 4,
    unpriced: 0,
    free: 0,
    ranked: true,
    note: null,
    ...patch,
  };
}

function groups(count: number, offset = 0): SpendGroups {
  return {
    window: WINDOW,
    dimension: 'person',
    total_usd: 1284,
    unpriced_requests: 0,
    groups: Array.from({ length: count }, (_, i) => group(offset + i)),
    offset,
    limit: 50,
    has_more: offset + count < 348,
  };
}

const ATTENTION: SpendAttention = {
  message: 'Budget warning at $1,200.00. One model needs a price.',
  budgets: [
    {
      policy_id: 'p1',
      label: 'Account, monthly',
      spent_usd: 1284,
      threshold_usd: 1200,
      limit_usd: 1500,
      level: 'warning',
      href: '/console/spend/budgets?policy=p1',
    },
  ],
  price_gaps: [
    {
      model_alias: 'example-model',
      ai_model_id: 'model-1',
      requests: 12,
      first_at: null,
      last_at: null,
      fix_href: '/console/models/model-1?pricing=edit',
    },
  ],
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('spend-console', () => {
  let fetchStub: sinon.SinonStub;
  let cache: ConsoleReadCache;
  let routes: Record<
    string,
    (url: URL, init?: RequestInit) => Response | Promise<Response>
  >;
  let previous: string;

  const calls = (path: string): URL[] =>
    fetchStub
      .getCalls()
      .map((c) => new URL(String(c.args[0]), location.origin))
      .filter((u) => u.pathname.endsWith(path));

  beforeEach(() => {
    cache = new ConsoleReadCache({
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
    history.replaceState({}, '', '/console/spend');
    routes = {
      '/cost/spend/series': () => json(series()),
      '/cost/spend/attention': () => json(ATTENTION),
      '/cost/spend/groups': (url) =>
        json(groups(50, Number(url.searchParams.get('offset') ?? 0))),
      '/cost/spend/groups/count': () =>
        json({ dimension: 'person', count: 348 }),
      '/cost/spend/work': () =>
        json({
          dimension: 'person',
          key: 'user-0',
          units: [
            {
              kind: 'run',
              id: 'run-1',
              label: 'PR reviewer',
              href: '/console/runs/run-1',
              cost_href: '/console/runs/run-1#cost',
              pull_request: 'example/project#42',
              pull_request_url: 'https://github.com/example/project/pull/42',
              flow_id: 'f1',
              flow_name: 'PR reviewer',
              amount: 1.5,
              requests: 3,
              unpriced: 0,
              retries: 1,
              last_at: null,
            },
          ],
          total: 1,
          offset: 0,
          limit: 20,
        }),
    };
    forgetPriceGapTargets();
    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = new URL(String(input), location.origin);
        const path = url.pathname.replace('/api/v1', '');
        const route = routes[path];
        return route ? route(url, init) : json({});
      }
    );
  });

  afterEach(() => {
    resetConsolePreferencesForTest();
    localStorage.removeItem('preloop.spend.chart');
    setConsoleSession(null);
    fetchStub.restore();
    history.replaceState({}, '', previous);
  });

  async function mount(canManageBudgets = true): Promise<SpendConsole> {
    const element = await fixture<SpendConsole>(
      html`<spend-console
        .canManageBudgets=${canManageBudgets}
      ></spend-console>`
    );
    await waitUntil(
      () => element.shadowRoot!.querySelectorAll('tr.group').length > 0,
      'groups render'
    );
    return element;
  }

  const text = (element: SpendConsole): string =>
    element.shadowRoot!.textContent!.replace(/\s+/g, ' ');

  // protects=per-person fees and vacant seats / fails_when=estimate included / no_claim=allocation to agents
  it('labels plan prices and keeps them separate from account limits', async () => {
    setNewConsoleForTest(true);
    routes['/cost/spend/series'] = () =>
      json({
        ...series(),
        total_cost: 1334,
        points: series().points.map((p) => ({ ...p, subscription_fees: 1 })),
        subscription_fees: {
          total: 50,
          currency: 'USD',
          unpriced: [{ reason: 'needs_price' }],
          other_currencies: [],
          by_user: [{ user_id: 'user-0', name: 'Member', amount: 25 }],
          unassigned: 25,
          by_subscription: [
            {
              plan_label: 'Claude Team',
              amount: 50,
              currency: 'USD',
              price_source: 'list',
            },
          ],
        },
      });
    const el = await mount();
    const root = el.shadowRoot!;
    expect(text(el)).to.include('Total cost');
    expect(text(el)).to.include('includes list prices');
    expect(text(el)).to.include('Unassigned seats');
    expect(root.querySelector('tr.group')?.textContent).to.include('$25.00');
    expect(root.querySelector('.fee-detail a')?.getAttribute('href')).to.equal(
      '/console/settings/account/subscriptions'
    );
    expect(root.querySelector('.fee-bar')).to.equal(null);
    root.querySelector<HTMLInputElement>('.fee-toggle input')!.click();
    await waitUntil(() => root.querySelector('rect.fee-bar'));
    expect(text(el)).to.include('Subscription fees (accrued)');
  });

  it('opens a linked pull request outside the period and groups on the server', async () => {
    const key = 'https://github.com/example/api/pull/42';
    history.replaceState(
      {},
      '',
      '/console/spend?group=pull_request&pr=' + encodeURIComponent(key)
    );
    const part = { count: 2, amount: 0.11 };
    const row = {
      key,
      repository: 'example/api',
      number: '42',
      amount: 0.11,
      state: 'merged',
      status: 'Estimated',
      share: 0.11 / 1284,
      covered: { requests: 0 },
    };
    routes['/cost/pull-requests'] = () =>
      json({
        rows: [{ ...row, key: key + '1', number: '421' }],
        total: 1,
        no_pull_request: { amount: 1283.89, share: 1283.89 / 1284 },
        sessions: 'left_out',
      });
    routes['/cost/pull-requests/summary'] = () =>
      json({
        per_pull_request: {
          mean: 1.84,
          counted: 8,
          of: 10,
          median: 1,
          p90: 3,
          left_out: { partial: 2 },
        },
        per_review: { mean: 0.11 },
        open: { count: 1, amount: 2 },
        closed: { count: 2, amount: 3 },
        sessions: 'left_out',
      });
    routes['/cost/pull-request'] = () =>
      json({
        ...row,
        amount_in_window: null,
        parts: { review: part, runs: { count: 0 }, sessions: { count: 0 } },
        contributors: [
          {
            kind: 'run',
            id: 'run-1',
            flow: 'Reviewer',
            amount: 0.07,
            posted: true,
          },
          {
            kind: 'run',
            id: 'run-2',
            flow: 'Reviewer',
            amount: 0.04,
            status: 'FAILED',
          },
        ],
        sessions: 'left_out',
      });
    const el = await fixture<SpendConsole>(
      html`<spend-console></spend-console>`
    );
    await waitUntil(() =>
      el.shadowRoot!.querySelector('select[aria-label="Group by"]')
    );
    const root = () =>
      el.shadowRoot!.querySelector('pull-request-spend')?.shadowRoot;
    await waitUntil(() =>
      root()?.textContent?.includes('No spend on this pull request')
    );
    for (const word of [
      'No pull request',
      'Other runs',
      'Sessions',
      'All time',
      '$1.84',
      'From 8 of 10',
      'Agent sessions are not in these figures',
    ])
      expect(root()!.textContent).to.contain(word);
    expect(calls('/cost/pull-requests')[0].searchParams.get('limit')).to.equal(
      '50'
    );
    expect(calls('/cost/spend/groups')).to.have.length(0);
  });

  it('reads anonymous totals without requesting names after losing project access', async () => {
    const session = currentConsoleSession()!;
    setConsoleSession({ ...session, permissions: ['view_cost'] });
    history.replaceState(
      {},
      '',
      '/console/spend?group=pull_request&pr=private'
    );
    routes['/cost/pull-requests/summary'] = () =>
      json({
        per_pull_request: {
          counted: 3,
          of: 4,
          mean: null,
          subtotal: 9.8,
          reason: 'too_few',
        },
        open: { count: 0 },
        closed: { count: 0 },
      });
    const el = await fixture<SpendConsole>(
      html`<spend-console></spend-console>`
    );
    const root = () =>
      el.shadowRoot!.querySelector('pull-request-spend')?.shadowRoot;
    await waitUntil(() => root()?.textContent?.includes('$9.80'));
    expect(root()!.textContent).to.contain('Pull request names need access');
    expect(calls('/cost/pull-requests')).to.have.length(0);
    expect(calls('/cost/pull-request')).to.have.length(0);
  });

  it('retries a timed out count without replacing the groups', async () => {
    routes['/cost/spend/groups/count'] = () => json({}, 504);
    const element = await mount();
    expect(text(element)).to.contain('Count unavailable');
    routes['/cost/spend/groups/count'] = () =>
      json({ dimension: 'person', count: 348 });
    const retry = [...element.shadowRoot!.querySelectorAll('button')].find(
      (b) => b.textContent?.trim() === 'Retry'
    )!;
    retry.click();
    await waitUntil(() => text(element).includes('of 348'));
    expect(calls('/cost/spend/groups')).to.have.length(1);
  });

  it('names what is pending instead of counting nothing', async () => {
    const rows = Promise.withResolvers<Response>();
    routes['/cost/spend/groups'] = () => rows.promise;
    routes['/cost/spend/groups/count'] = () =>
      json({ dimension: 'person', count: 10, named: 8 });
    const element = await fixture<SpendConsole>(
      html`<spend-console></spend-console>`
    );
    await waitUntil(() => element['count'] !== null);
    await element.updateComplete;
    expect(text(element)).to.contain('Loading people…');
    expect(text(element)).to.not.contain('0 of');
    rows.resolve(json(groups(10)));
    await waitUntil(() => text(element).includes('8 people · 1–10 of 10 rows'));
    expect(text(element)).to.not.contain('Loading people…');
  });

  it('holds the room the chart card had, so the groups do not move', async () => {
    const answer = Promise.withResolvers<Response>();
    const first = await mount();
    await waitUntil(() => first.shadowRoot!.querySelector('.headline .total'));
    const card = (el: SpendConsole) =>
      el.shadowRoot!.querySelector<HTMLElement>('.chart-card')!;
    const height = card(first).offsetHeight;
    first.remove();
    cache = new ConsoleReadCache({
      person: 'self',
      effectivePerson: 'self',
      scope: 'scope',
      accessRevision: '2',
      account: 'account',
    });
    setConsoleSession({ enabled: true, permissions: null, cache });
    routes['/cost/spend/series'] = () => answer.promise;
    const again = await mount();
    expect(again.shadowRoot!.querySelector('.headline .total')).to.equal(null);
    expect(card(again).offsetHeight).to.equal(height);
    answer.resolve(json(series()));
    await waitUntil(() => again.shadowRoot!.querySelector('.headline .total'));
    expect(card(again).offsetHeight).to.equal(height);
  });

  it('marks the list price of covered use until it is read', async () => {
    const price = Promise.withResolvers<Response>();
    routes['/cost/spend/series'] = () =>
      json({
        ...series(),
        volume: {
          requests: 100,
          tokens: 5000,
          subscription_requests: 80,
          subscription_tokens: 4000,
        },
      });
    routes['/cost/summary'] = () => price.promise;
    const element = await mount();
    const covered = (): string =>
      element.shadowRoot!.querySelector('[data-testid="covered-use"]')
        ?.textContent ?? '';
    await waitUntil(() => covered().includes('list price loading…'));
    price.resolve(
      json({
        subscription_usage: {
          request_count: 80,
          covered_requests: 80,
          api_equivalent_cost: 12.5,
        },
      })
    );
    await waitUntil(() => covered().includes('about $12.50 at list price'));
    expect(covered()).to.not.contain('loading');
  });

  it('says so when the list price could not be read', async () => {
    routes['/cost/spend/series'] = () =>
      json({
        ...series(),
        volume: {
          requests: 100,
          tokens: 5000,
          subscription_requests: 80,
          subscription_tokens: 4000,
        },
      });
    routes['/cost/summary'] = () => json({}, 504);
    const element = await mount();
    await waitUntil(() => text(element).includes('list price not available'));
  });

  it('reads series, notice, groups and count independently', async () => {
    await mount();
    for (const path of [
      '/cost/spend/series',
      '/cost/spend/attention',
      '/cost/spend/groups',
      '/cost/spend/groups/count',
    ])
      expect(calls(path), path).to.have.length(1);
  });

  it('paints skeleton slots before any answer', async () => {
    fetchStub.callsFake(() => new Promise<Response>(() => undefined));
    const element = await fixture<SpendConsole>(
      html`<spend-console></spend-console>`
    );
    expect(
      element.shadowRoot!.querySelectorAll('.skeleton').length
    ).to.be.above(3);
    expect(text(element)).to.contain('Spend over time');
  });

  /** The running total is the second view of the chart. */
  const total = async (element: SpendConsole): Promise<void> => {
    [...element.shadowRoot!.querySelectorAll('sl-button')]
      .find((button) => button.textContent!.trim() === 'Total so far')!
      .click();
    await element.updateComplete;
  };

  it('draws a bar per day first, without the limit of the whole period', async () => {
    const element = await mount();
    const root = element.shadowRoot!;
    const spent = series().points.filter((point) => point.amount);
    expect(root.querySelectorAll('rect.bar')).to.have.length(spent.length);
    expect(root.querySelector('polyline.line')).to.not.exist;
    expect(root.querySelector('.limit')).to.not.exist;
    expect(root.querySelector('.graph')!.getAttribute('aria-label')).to.match(
      /^Spend per day/
    );
    await total(element);
    expect(root.querySelectorAll('rect.bar')).to.have.length(0);
    expect(root.querySelector('polyline.line')).to.exist;
    // The choice is kept for the next visit.
    element.remove();
    const next = await mount();
    expect(next.shadowRoot!.querySelector('polyline.line')).to.exist;
  });

  it('opens the breakdown of one day from the list and from a bar', async () => {
    const go = sinon.stub(Router, 'go');
    try {
      const element = await mount();
      const day = series().points.find((point) => point.amount)!.date;
      const until = new Date(day.slice(0, 10) + 'T00:00:00Z');
      until.setUTCDate(until.getUTCDate() + 1);
      const list =
        element.shadowRoot!.querySelector<HTMLSelectElement>('select.days')!;
      list.value = day;
      list.dispatchEvent(new Event('change'));
      const graph = element.shadowRoot!.querySelector<HTMLElement>('.graph')!;
      graph.dispatchEvent(new KeyboardEvent('keydown', { key: 'Home' }));
      graph.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter' }));
      expect(go.callCount).to.equal(2);
      for (const call of go.getCalls()) {
        const url = new URL(String(call.args[0]), location.origin);
        expect(url.pathname).to.equal('/console/spend/breakdowns');
        expect(url.searchParams.get('start_date')).to.equal(
          day.slice(0, 10) + 'T00:00:00Z'
        );
        expect(url.searchParams.get('end_date')).to.equal(until.toISOString());
      }
    } finally {
      go.restore();
    }
  });

  it('shows the estimate, the remaining amount and the matched limit', async () => {
    const element = await mount();
    const page = text(element);
    expect(page).to.contain('$1,284.00 est.');
    expect(page).to.contain('$216.00 left · Monthly limit $1,500.00');
    await total(element);
    expect(element.shadowRoot!.querySelector('.limit')).to.exist;
  });

  it('labels a missing limit and draws no limit line', async () => {
    routes['/cost/spend/series'] = () =>
      json({
        ...series(),
        limit: null,
        remaining_usd: null,
        limit_note: 'No account limit covers this period.',
      });
    const element = await mount();
    await total(element);
    expect(text(element)).to.contain('No account limit covers this period.');
    expect(element.shadowRoot!.querySelector('.limit')).to.not.exist;
  });

  it('breaks the line on missing intervals and offers a text table', async () => {
    const element = await mount();
    await total(element);
    // Day 5 has no value: two runs of the line.
    expect(
      element.shadowRoot!.querySelectorAll('polyline.line')
    ).to.have.length(2);
    const amounts = element.shadowRoot!.querySelector('details.amounts')!;
    expect(amounts.querySelector('summary')!.textContent).to.contain(
      'Daily amounts'
    );
    expect(amounts.querySelectorAll('tbody tr')).to.have.length(29);
  });

  it('keeps the point in small axis amounts', async () => {
    const small = series();
    routes['/cost/spend/series'] = () =>
      json({
        ...small,
        total: 0.01,
        limit: null,
        remaining_usd: null,
        points: small.points.map((point) => ({
          ...point,
          amount: 0,
          cumulative: 0.01,
        })),
      });
    const element = await mount();
    await total(element);
    expect(
      [...element.shadowRoot!.querySelectorAll('.axis')].map((label) =>
        label.textContent!.trim()
      )
    ).to.deep.equal(['$0', '$0.0050', '$0.01']);
  });

  it('reads exact amounts by keyboard on the chart', async () => {
    const element = await mount();
    const graph = element.shadowRoot!.querySelector<HTMLElement>('.graph')!;
    graph.focus();
    graph.dispatchEvent(new KeyboardEvent('keydown', { key: 'Home' }));
    await element.updateComplete;
    expect(element.shadowRoot!.querySelector('.tip')!.textContent).to.contain(
      '$10.00 that day'
    );
    graph.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
    await element.updateComplete;
    expect(element.shadowRoot!.querySelector('.tip')).to.not.exist;
  });

  it('puts budgets above the chart and missing prices below it', async () => {
    const element = await mount();
    const strips = element.shadowRoot!.querySelectorAll('.strip');
    expect(strips).to.have.length(1);
    expect(strips[0].textContent).to.contain('Budget warning at $1,200.00.');
    expect(strips[0].textContent).to.not.contain('price');
    const missing = element.shadowRoot!.querySelector('.missing-prices')!;
    const chart = element.shadowRoot!.querySelector(
      '[aria-label="Spend over time"]'
    )!;
    expect(
      Boolean(
        chart.compareDocumentPosition(missing) &
        Node.DOCUMENT_POSITION_FOLLOWING
      )
    ).to.equal(true);
    expect(missing.querySelector('a')!.getAttribute('href')).to.equal(
      '/console/spend/pricing?show=missing'
    );
    // Nothing here says prices can be entered, so the link does not either.
    expect(missing.querySelector('a')!.textContent!.trim()).to.equal(
      'See which'
    );
    const buttons = strips[0].querySelectorAll('sl-button');
    expect(buttons).to.have.length(1);
    (buttons[0] as HTMLElement).click();
    await element.updateComplete;
    const dialog = element.shadowRoot!.querySelector(
      'sl-dialog[label="Review"]'
    )!;
    expect(dialog.hasAttribute('open')).to.be.true;
    expect(
      [...dialog.querySelectorAll('a')].some(
        (a) => a.textContent === 'Open budget'
      )
    ).to.be.true;
  });

  it('says what the limit counted when that is not the estimate', async () => {
    const note =
      'The limit has counted $0.00: it uses the price known when each request ran.';
    const base = routes['/cost/spend/series'];
    routes['/cost/spend/series'] = async (...args: any[]) => {
      const body = await (await (base as any)(...args)).json();
      return json({
        ...body,
        remaining_usd: 400,
        limit_note: note,
        limit: {
          policy_id: 'b',
          period: 'monthly',
          limit_usd: 400,
          threshold_usd: null,
          label: 'Monthly limit',
        },
      });
    };
    const element = await mount();
    await waitUntil(() =>
      element
        .shadowRoot!.querySelector('.headline')!
        .textContent!.includes('$400.00 left · Monthly limit $400.00. ' + note)
    );
  });

  it('shows no strip for a missing price alone', async () => {
    routes['/cost/spend/attention'] = () =>
      json({
        ...ATTENTION,
        message: 'One model needs a price.',
        budgets: [],
        can_set_prices: true,
      });
    const element = await mount();
    await waitUntil(() => element.shadowRoot!.querySelector('.missing-prices'));
    expect(
      element
        .shadowRoot!.querySelector('.missing-prices a')!
        .textContent!.trim()
    ).to.equal('Set missing prices');
    expect(element.shadowRoot!.querySelector('.strip') === null).to.equal(true);
  });

  it('only opens Apply to past usage when another page mounts it for that', async () => {
    const element = await fixture<SpendConsole>(
      html`<spend-console
        repriceOnly
        .canManageBudgets=${true}
      ></spend-console>`
    );
    expect(calls('/cost/spend/series')).to.have.length(0);
    expect(calls('/cost/spend/attention')).to.have.length(0);
    expect(element.shadowRoot!.querySelector('.card') === null).to.equal(true);
    element.openReprice('2026-11-03');
    await element.updateComplete;
    expect(
      element
        .shadowRoot!.querySelector('sl-dialog[label="Apply to past usage"]')!
        .hasAttribute('open')
    ).to.equal(true);
  });

  it('shows no strip when nothing needs attention', async () => {
    routes['/cost/spend/attention'] = () =>
      json({ message: null, budgets: [], price_gaps: [] });
    const element = await mount();
    expect(element.shadowRoot!.querySelector('.strip')).to.not.exist;
  });

  it('pages hundreds of people with a visible range and total', async () => {
    const element = await mount();
    await waitUntil(() => text(element).includes('of 348 people'));
    expect(text(element)).to.contain('1–50 of 348 people');
    element
      .shadowRoot!.querySelector<HTMLButtonElement>(
        'button[aria-label="Next page"]'
      )!
      .click();
    await waitUntil(() => text(element).includes('51–100 of 348 people'));
    expect(new URLSearchParams(location.search).get('page')).to.equal('2');
    expect(
      calls('/cost/spend/groups').at(-1)!.searchParams.get('offset')
    ).to.equal('50');
  });

  it('groups by agent and keeps the choice in the URL', async () => {
    const element = await mount();
    const select = element.shadowRoot!.querySelector<HTMLSelectElement>(
      'select[aria-label="Group by"]'
    )!;
    select.value = 'agent';
    select.dispatchEvent(new Event('change'));
    await element.updateComplete;
    expect(new URLSearchParams(location.search).get('group')).to.equal('agent');
    expect(
      calls('/cost/spend/groups').at(-1)!.searchParams.get('dimension')
    ).to.equal('agent');
    expect(
      calls('/cost/spend/groups/count').at(-1)!.searchParams.get('dimension')
    ).to.equal('agent');
  });

  it('sorts from the narrow toggle as well as the header', async () => {
    const element = await mount();
    const toggle =
      element.shadowRoot!.querySelector<HTMLButtonElement>(
        'button.sort-toggle'
      )!;
    expect(toggle.textContent!.trim()).to.equal('Highest first');
    toggle.click();
    await element.updateComplete;
    expect(toggle.textContent!.trim()).to.equal('A to Z');
    expect(new URLSearchParams(location.search).get('sort')).to.equal('name');
    expect(
      calls('/cost/spend/groups').at(-1)!.searchParams.get('sort')
    ).to.equal('name');
  });

  it('restores the selection from the URL', async () => {
    history.replaceState(
      {},
      '',
      '/console/spend?month=2026-11&group=model&q=gpt&page=3'
    );
    await mount();
    const last = calls('/cost/spend/groups').at(-1)!;
    expect(last.searchParams.get('month')).to.equal('2026-11');
    expect(last.searchParams.get('dimension')).to.equal('model');
    expect(last.searchParams.get('search')).to.equal('gpt');
    expect(last.searchParams.get('offset')).to.equal('100');
  });

  it('draws the period select of the chart like the Group by select', async () => {
    const element = await mount();
    const look = (label: string) =>
      getComputedStyle(
        element.shadowRoot!.querySelector(`[aria-label="${label}"]`)!
      );
    const period = look('Period');
    const by = look('Group by');
    expect(period.appearance).to.equal('none');
    for (const property of [
      'height',
      'fontSize',
      'borderTopColor',
      'borderTopLeftRadius',
      'backgroundImage',
    ] as const) {
      expect(period[property], property).to.equal(by[property]);
    }
  });

  const WEEK = 'start_date=2026-03-02T00:00:00Z&end_date=2026-03-09T00:00:00Z';

  it('reads the exact dates a link names, in every region', async () => {
    history.replaceState({}, '', '/console/spend?' + WEEK);
    const element = await mount();
    for (const path of ['series', 'attention', 'groups', 'groups/count']) {
      const params = calls('/cost/spend/' + path).at(-1)!.searchParams;
      expect(params.get('start'), path).to.equal('2026-03-02T00:00:00Z');
      expect(params.get('end'), path).to.equal('2026-03-09T00:00:00Z');
      expect(params.has('range'), path).to.equal(false);
    }
    const period = element.shadowRoot!.querySelector<HTMLSelectElement>(
      '[aria-label=Period]'
    )!;
    expect(period.selectedOptions[0].textContent!.trim()).to.equal(
      '2 Mar 2026 to 8 Mar 2026'
    );
    // Grouping another way keeps the dates; choosing a period drops them.
    const by = element.shadowRoot!.querySelector<HTMLSelectElement>(
      '[aria-label="Group by"]'
    )!;
    by.value = 'agent';
    by.dispatchEvent(new Event('change'));
    await waitUntil(
      () =>
        calls('/cost/spend/groups').at(-1)!.searchParams.get('dimension') ===
        'agent'
    );
    expect(
      calls('/cost/spend/groups').at(-1)!.searchParams.get('start')
    ).to.equal('2026-03-02T00:00:00Z');
    period.value = '7d';
    period.dispatchEvent(new Event('change'));
    await waitUntil(
      () =>
        calls('/cost/spend/series').at(-1)!.searchParams.get('range') === '7d'
    );
    expect(location.search).to.equal('?range=7d&group=agent');
  });

  it('keeps flow runs apart from agents and links to them by flow', async () => {
    history.replaceState({}, '', '/console/spend?range=7d&group=agent&q=x');
    routes['/cost/spend/groups'] = () =>
      json({
        ...groups(0),
        dimension: 'agent',
        groups: [
          group(0, { key: 'a1', label: 'Build agent' }),
          group(1, { key: 'flow_runs', label: 'Flow runs', note: 'Runs.' }),
        ],
      });
    routes['/cost/spend/groups/count'] = () =>
      json({ dimension: 'agent', count: 2, named: 1 });
    const element = await mount();
    await waitUntil(() => text(element).includes('1 agent ·'));
    const link = [...element.shadowRoot!.querySelectorAll('tbody a')].find(
      (a) => a.textContent?.includes('by flow')
    ) as HTMLAnchorElement;
    const params = new URL(link.href, location.origin).searchParams;
    expect(params.get('group')).to.equal('flow');
    expect(params.get('range')).to.equal('7d');
    expect(params.has('q')).to.equal(false);
  });

  it('says when the dates in a link cannot be used', async () => {
    history.replaceState(
      {},
      '',
      '/console/spend?start_date=2026-03-09&end_date=2026-03-02'
    );
    const element = await mount();
    expect(text(element)).to.contain(
      'The dates in this link are not valid, so they were not used.'
    );
    expect(
      calls('/cost/spend/series').at(-1)!.searchParams.has('start')
    ).to.equal(false);
  });

  for (const name of ['flow', 'flow_id'])
    it(`shows only the flow a ${name} link names, with its work open`, async () => {
      routes['/cost/spend/groups'] = () =>
        json({
          ...groups(0),
          dimension: 'flow',
          groups: [
            group(1, { key: 'flow-10', label: 'Other' }),
            group(2, { key: 'flow-1', label: 'PR reviewer' }),
          ],
        });
      history.replaceState({}, '', `/console/spend?${name}=flow-1`);
      const element = await mount();
      const query = calls('/cost/spend/groups').at(-1)!.searchParams;
      expect(query.get('dimension')).to.equal('flow');
      expect(query.get('search')).to.equal('flow-1');
      expect(element.shadowRoot!.querySelectorAll('tr.group').length).to.equal(
        1
      );
      expect(text(element)).to.contain('Only PR reviewer');
      expect(text(element)).to.contain('Whole account');
      await waitUntil(() => calls('/cost/spend/work').length === 1);
      expect(calls('/cost/spend/work')[0].searchParams.get('key')).to.equal(
        'flow-1'
      );
      const all = [
        ...element.shadowRoot!.querySelectorAll<HTMLButtonElement>('button'),
      ].find((b) => b.textContent!.includes('Show all flows'))!;
      all.click();
      await waitUntil(
        () => element.shadowRoot!.querySelectorAll('tr.group').length === 2
      );
      expect(location.search).to.equal('?group=flow');
    });

  it('says when the linked flow has no spend in the period', async () => {
    routes['/cost/spend/groups'] = () => json({ ...groups(0), groups: [] });
    history.replaceState({}, '', '/console/spend?flow=flow-1');
    const element = await fixture<SpendConsole>(
      html`<spend-console></spend-console>`
    );
    await waitUntil(() =>
      text(element).includes('This flow has no spend in this period.')
    );
  });

  it('writes two-line rows: name with state, then amount, share and trend', async () => {
    const element = await mount();
    const row = element.shadowRoot!.querySelector('tr.group')!;
    expect(
      row.querySelector('.narrow-line')!.textContent!.replace(/\s+/g, ' ')
    ).to.contain('$100.00 est. Share 1.00% ▲ 18%');
    expect(row.querySelector('sl-badge')!.textContent).to.equal('Estimated');
  });

  it('never ranks unknown amounts as free', async () => {
    routes['/cost/spend/groups'] = () =>
      json({
        ...groups(0),
        groups: [
          group(1),
          group(2, {
            key: 'm',
            amount: null,
            share: null,
            trend: null,
            trend_note: 'No rate in this period.',
            state: 'Unpriced',
            ranked: false,
            note: 'No rate for these requests, so they are not ranked.',
          }),
        ],
        has_more: false,
      });
    const element = await mount();
    const rows = element.shadowRoot!.querySelectorAll('tr.group');
    expect(rows[1].textContent).to.contain('Unpriced');
    expect(rows[1].textContent).to.contain('not ranked');
    expect(rows[1].querySelector('sl-badge')!.getAttribute('variant')).to.equal(
      'warning'
    );
  });

  it('opens a group to its runs with links to the run and its cost', async () => {
    const element = await mount();
    element
      .shadowRoot!.querySelector<HTMLButtonElement>('tr.group .name button')!
      .click();
    await waitUntil(() => element.shadowRoot!.querySelector('tr.work li'));
    const work = element.shadowRoot!.querySelector('tr.work')!;
    const links = [...work.querySelectorAll('a')].map(
      (a) => new URL(a.href).pathname + new URL(a.href).hash
    );
    expect(links).to.include('/example/project/pull/42');
    expect(work.querySelector('a[target="_blank"]')?.textContent).to.equal(
      'example/project#42'
    );
    expect(links).to.include('/console/runs/run-1');
    expect(links).to.include('/console/runs/run-1#cost');
    expect(work.textContent!.replace(/\s+/g, ' ')).to.contain(
      '3 requests · 1 retry'
    );
    expect(calls('/cost/spend/work')[0].searchParams.get('key')).to.equal(
      'user-0'
    );
  });

  it('retries only the failed region', async () => {
    let fail = true;
    routes['/cost/spend/groups'] = () =>
      fail ? json({ detail: 'x' }, 500) : json(groups(3));
    const element = await fixture<SpendConsole>(
      html`<spend-console></spend-console>`
    );
    await waitUntil(() => text(element).includes('Could not load Spend.'));
    const seriesCalls = calls('/cost/spend/series').length;
    fail = false;
    const retry = [...element.shadowRoot!.querySelectorAll('sl-button')].find(
      (b) => b.textContent!.trim() === 'Retry'
    ) as HTMLElement;
    retry.click();
    await waitUntil(
      () => element.shadowRoot!.querySelectorAll('tr.group').length === 3
    );
    expect(calls('/cost/spend/series').length).to.equal(seriesCalls);
  });

  it('explains lost access', async () => {
    routes['/cost/spend/groups'] = () => json({ detail: 'no' }, 403);
    const element = await fixture<SpendConsole>(
      html`<spend-console></spend-console>`
    );
    await waitUntil(() =>
      text(element).includes('An admin can grant the required access.')
    );
  });

  describe('scoped reads inside a console session', () => {
    const denied = (): Response =>
      json({ detail: 'Permission denied: view_cost required' }, 403);
    const spendReads = (): number =>
      fetchStub
        .getCalls()
        .filter((c) =>
          new URL(String(c.args[0]), location.origin).pathname.includes(
            '/cost/spend/'
          )
        ).length;
    const later = (ms: number, reply: () => Response) => () =>
      new Promise<Response>((resolve) =>
        setTimeout(() => resolve(reply()), ms)
      );

    async function settled(element: SpendConsole): Promise<void> {
      await waitUntil(
        () => text(element).includes('An admin can grant the required access.'),
        'denied state'
      );
      await new Promise((resolve) => setTimeout(resolve, 150));
      await element.updateComplete;
    }

    function expectDenied(element: SpendConsole): void {
      const root = element.shadowRoot!;
      expect(root.querySelectorAll('[role="alert"]').length).to.equal(1);
      expect(root.querySelector('tr.group')).to.equal(null);
      expect(root.querySelector('[aria-busy="true"]')).to.equal(null);
      expect(root.querySelector('.strip')).to.equal(null);
      const back = root.querySelector('[role="alert"] sl-button');
      expect(back!.getAttribute('href')).to.equal('/console');
    }

    it('requires a resolved account before starting a report', async () => {
      setConsoleSession(null);
      const element = await fixture<SpendConsole>(
        html`<spend-console></spend-console>`
      );
      expectDenied(element);
      expect(spendReads()).to.equal(0);
    });

    it('forgets a warmed page when the scope no longer matches', async () => {
      const first = await mount();
      first.remove();
      routes['/cost/spend/groups/count'] = () => json({}, 409);
      const again = await fixture<SpendConsole>(
        html`<spend-console></spend-console>`
      );
      await waitUntil(() => cache.disposed);
      await again.updateComplete;
      expectDenied(again);
    });

    it('ignores a cached group from an older projection', async () => {
      history.replaceState({}, '', '/console/spend?group=flow');
      const filters = {
        range: '',
        month: '',
        dimension: 'flow',
        search: '',
        sort: 'amount',
        offset: 0,
      };
      await cache.read({ resource: 'spend.groups', filters }, async () => ({
        ...groups(1),
        dimension: 'flow',
        groups: [group(0, { key: 'old', label: 'Old group' })],
      })).refresh;
      routes['/cost/spend/groups'] = () =>
        new Promise<Response>(() => undefined);
      const element = await fixture<SpendConsole>(
        html`<spend-console></spend-console>`
      );
      expect(element.shadowRoot!.querySelector('tr.group')).to.equal(null);
    });

    it('clears open work and its links on a scope change', async () => {
      const element = await mount();
      element
        .shadowRoot!.querySelector<HTMLButtonElement>('tr.group .name button')!
        .click();
      await waitUntil(() => element.shadowRoot!.querySelector('tr.work a'));
      setConsoleSession(null);
      await element.updateComplete;
      expect(element.shadowRoot!.querySelector('tr.work a')).to.equal(null);
      expect(element.shadowRoot!.querySelector('tr.group')).to.equal(null);
    });

    it('sends no Spend read when the known profile already lacks view_cost', async () => {
      setConsoleSession({ enabled: true, permissions: ['view_agents'], cache });
      for (let visit = 0; visit < 2; visit++) {
        const element = await fixture<SpendConsole>(
          html`<spend-console></spend-console>`
        );
        await settled(element);
        expectDenied(element);
        element.remove();
      }
      expect(spendReads()).to.equal(0);
      expect(cache.disposed).to.equal(false);
    });

    it('still reads Spend when the profile grants view_cost', async () => {
      setConsoleSession({ enabled: true, permissions: ['view_cost'], cache });
      const element = await fixture<SpendConsole>(
        html`<spend-console></spend-console>`
      );
      await waitUntil(() => spendReads() >= 3, 'spend reads');
      expect(text(element)).not.to.contain(
        'An admin can grant the required access.'
      );
    });

    it('settles on one denied state when every read is refused', async () => {
      for (const path of [
        '/cost/spend/series',
        '/cost/spend/attention',
        '/cost/spend/groups',
        '/cost/spend/groups/count',
      ])
        routes[path] = denied;
      const element = await fixture<SpendConsole>(
        html`<spend-console></spend-console>`
      );
      await settled(element);
      expectDenied(element);
      expect(spendReads()).to.equal(4);
      expect(cache.disposed).to.be.true;
    });

    it('settles on the denied state when one read is refused before the rest answer', async () => {
      routes['/cost/spend/groups'] = denied;
      routes['/cost/spend/series'] = later(60, () => json(series()));
      routes['/cost/spend/attention'] = later(60, () => json(ATTENTION));
      const element = await fixture<SpendConsole>(
        html`<spend-console></spend-console>`
      );
      await settled(element);
      expectDenied(element);
      expect(text(element)).not.to.include('Spend over time');
    });

    it('clears warm rows when access is lost on a refresh', async () => {
      const element = await mount();
      element.remove();
      routes['/cost/spend/groups'] = later(40, denied);
      const again = await fixture<SpendConsole>(
        html`<spend-console></spend-console>`
      );
      expect(again.shadowRoot!.querySelectorAll('tr.group').length).to.be.above(
        0
      );
      await settled(again);
      expectDenied(again);
      const reads = spendReads();
      await new Promise((resolve) => setTimeout(resolve, 150));
      expect(spendReads()).to.equal(reads);
    });
  });

  it('shows the empty state with Open Models', async () => {
    routes['/cost/spend/groups'] = () =>
      json({ ...groups(0), has_more: false });
    const element = await fixture<SpendConsole>(
      html`<spend-console></spend-console>`
    );
    await waitUntil(() =>
      text(element).includes('Metered calls will show what each run costs.')
    );
    expect(text(element)).to.contain('Open Models');
    expect(
      element.shadowRoot!.querySelector('table[aria-label^="Spend by"]') ===
        null
    ).to.be.true;
  });

  it('opens Apply to past usage on return from Models and applies the bound preview', async () => {
    history.replaceState(
      {},
      '',
      '/console/spend?group=model&q=sample&reprice=2026-11-03&reprice_model=example-model#work'
    );
    const bodies: Record<string, unknown>[] = [];
    routes['/cost/reprice/reviewed'] = (_url, init) => {
      const body = JSON.parse(String(init!.body));
      bodies.push(body);
      return json({
        rows_examined: 10,
        rows_updated: body.dry_run ? 0 : 4,
        rows_skipped: 6,
        cost_before: 1,
        cost_after: 3,
        dry_run: body.dry_run,
        preview_token: body.dry_run ? 'token-1' : null,
      });
    };
    const element = await mount();
    const dialog = element.shadowRoot!.querySelector(
      'sl-dialog[label="Apply to past usage"]'
    )!;
    expect(dialog.hasAttribute('open')).to.be.true;
    expect(dialog.textContent).to.contain(
      'Past estimates can be recalculated without changing budget counters.'
    );
    const primary = () =>
      dialog.querySelector<HTMLElement>('sl-button[variant="primary"]')!;
    // The dry run only reads, so it runs as the review opens.
    await waitUntil(() => dialog.querySelector('dl.facts'));
    expect(dialog.textContent).to.contain('Before');
    expect(primary().textContent!.trim()).to.equal('Apply to past usage');
    primary().click();
    await waitUntil(() =>
      dialog.textContent!.replace(/\s+/g, ' ').includes('4 estimates updated')
    );
    expect(bodies[0]).to.include({
      dry_run: true,
      only_unpriced: true,
      reviewed: true,
    });
    expect(location.search).to.contain('group=model');
    expect(location.search).to.contain('q=sample');
    expect(location.hash).to.equal('#work');
    expect(bodies[0].start_date).to.equal('2026-11-03T00:00:00Z');
    expect(bodies[1]).to.include({ dry_run: false, preview_token: 'token-1' });
    expect(new URLSearchParams(location.search).has('reprice')).to.be.false;
  });

  it('keeps the review on a same-scope shell refresh and clears it on a scope change', async () => {
    const cache = new ConsoleReadCache({
      person: 'self',
      effectivePerson: 'self',
      scope: 'scope',
      accessRevision: '1',
      account: 'account',
    });
    setConsoleSession({ enabled: true, permissions: null, cache });
    try {
      history.replaceState({}, '', '/console/spend?reprice=2026-11-03');
      routes['/cost/reprice/reviewed'] = () => {
        setConsoleSession({ enabled: true, permissions: null, cache });
        return json({
          dry_run: true,
          preview_token: 't',
          rows_examined: 1,
          rows_updated: 1,
          cost_before: 0,
          cost_after: 1,
          rows_skipped: 0,
        });
      };
      const element = await mount();
      await waitUntil(
        () => !!element.shadowRoot!.querySelector('sl-dialog[open] dl.facts')
      );
      cache.dispose();
      await element.updateComplete;
      expect(element.shadowRoot!.querySelector('sl-dialog[open] dl.facts')).not
        .to.exist;
    } finally {
      setConsoleSession(null);
    }
  });

  it('asks for a new review when the preview went stale', async () => {
    history.replaceState({}, '', '/console/spend?reprice=2026-11-03');
    routes['/cost/reprice/reviewed'] = (_url, init) =>
      JSON.parse(String(init!.body)).dry_run
        ? json({
            rows_examined: 1,
            rows_updated: 1,
            rows_skipped: 0,
            cost_before: 0,
            cost_after: 1,
            dry_run: true,
            preview_token: 't',
          })
        : json({ detail: 'Review the change again.' }, 409);
    const element = await mount();
    const dialog = element.shadowRoot!.querySelector(
      'sl-dialog[label="Apply to past usage"]'
    )!;
    const primary = () =>
      dialog.querySelector<HTMLElement>('sl-button[variant="primary"]')!;
    await waitUntil(
      () => primary().textContent!.trim() === 'Apply to past usage'
    );
    primary().click();
    await waitUntil(() =>
      dialog.textContent!.includes('Review the change again.')
    );
    expect(primary().textContent!.trim()).to.equal('Review');
  });

  it('refuses a window over 92 days before calling the server', async () => {
    history.replaceState({}, '', '/console/spend?reprice=2026-01-01');
    const days: number[] = [];
    let called = false;
    routes['/cost/reprice/reviewed'] = (_url, init) => {
      const body = JSON.parse(String(init!.body));
      days.push(
        (Date.parse(body.end_date) - Date.parse(body.start_date)) / 86_400_000
      );
      called = true;
      return json({ dry_run: true, preview_token: 't' });
    };
    const element = await mount();
    // The default window holds exactly 92 days, inclusive.
    await waitUntil(() => days.length === 1);
    expect(days[0]).to.equal(92);
    called = false;
    const dialog = element.shadowRoot!.querySelector(
      'sl-dialog[label="Apply to past usage"]'
    )!;
    const until =
      dialog.querySelectorAll<HTMLInputElement>('input[type="date"]')[1];
    until.value = '2026-06-01';
    until.dispatchEvent(new Event('change'));
    await element.updateComplete;
    dialog.querySelector<HTMLElement>('sl-button[variant="primary"]')!.click();
    await element.updateComplete;
    expect(dialog.textContent).to.contain('Pick at most 92 days');
    expect(called).to.be.false;
  });

  it('shows no totals or apply action for an entirely excluded account window', async () => {
    history.replaceState({}, '', '/console/spend?reprice=2026-11-03');
    routes['/cost/reprice/reviewed'] = () =>
      json({
        dry_run: true,
        preview_token: 't',
        rows_examined: 5,
        rows_updated: 0,
        cost_before: 0,
        cost_after: 0,
        rows_skipped: 5,
      });
    const element = await mount();
    const dialog = element.shadowRoot!.querySelector(
      'sl-dialog[label="Apply to past usage"]'
    )!;
    await waitUntil(() =>
      dialog.textContent!.includes('No eligible estimates')
    );
    expect(dialog.textContent).to.contain('All models');
    expect(dialog.querySelector('dl, sl-button[variant=primary]')).not.to.exist;
  });

  it('keeps reprice read-only without budget access', async () => {
    history.replaceState({}, '', '/console/spend?reprice=2026-11-03');
    const element = await mount(false);
    const dialog = element.shadowRoot!.querySelector(
      'sl-dialog[label="Apply to past usage"]'
    )!;
    expect(dialog.textContent).to.contain('An admin with budget access');
    expect(dialog.querySelector('sl-button[variant="primary"]')).to.not.exist;
  });
});

describe('spend-console helpers', () => {
  it('picks round axis steps', () => {
    expect(niceStep(1000, 3)).to.equal(500);
    expect(niceStep(1284, 3)).to.equal(500);
    expect(niceStep(60, 3)).to.equal(20);
    expect(niceStep(0, 3)).to.equal(1);
  });

  it('splits a series at missing values', () => {
    expect(lineRuns([1, 2, null, 3, null, null, 4, 5])).to.deep.equal([
      { start: 0, values: [1, 2] },
      { start: 3, values: [3] },
      { start: 6, values: [4, 5] },
    ]);
  });

  it('writes the visible range with a lagging count', () => {
    expect(rangeLabel(0, 50, 348, 'people')).to.equal('1–50 of 348 people');
    expect(rangeLabel(50, 50, null, 'people')).to.equal('Rows 51–100');
    expect(rangeLabel(0, 0, 0, 'people')).to.equal('0 of 0 people');
    expect(rangeLabel(0, 4, { count: 4, named: 2 }, 'agents')).to.equal(
      '2 agents · 1–4 of 4 rows'
    );
  });

  it('defaults to person and the budget period, and preserves aliases', () => {
    const s = readSelection('?tab=issues&group=nope&page=x');
    expect(s.dimension).to.equal('person');
    expect(s.range).to.equal(undefined);
    expect(s.offset).to.equal(0);
  });

  it('understands the ranges other pages name', () => {
    expect(readSelection('?range=last-7').range).to.equal('7d');
    expect(readSelection('?range=last-90').dates).to.have.keys('start', 'end');
    expect(readSelection('?range=all')).to.include({
      range: '1y',
      notice: 'Spend shows at most one year.',
    });
    expect(
      readSelection('?start=2026-03-02&end=2026-03-09').dates
    ).to.deep.equal({
      start: '2026-03-02T00:00:00Z',
      end: '2026-03-09T00:00:00Z',
    });
    expect(
      readSelection('?start_date=2024-01-01&end_date=2026-03-09').notice
    ).to.contain('more than a year');
    // A link that groups by something else is not narrowed to the flow.
    expect(readSelection('?flow=f1&group=person').only).to.equal(undefined);
  });

  it('never colours an unpriced group as settled', () => {
    expect(stateVariant('Unpriced')).to.equal('warning');
    expect(stateVariant('Partial')).to.equal('warning');
    expect(stateVariant('Actual')).to.equal('success');
  });

  it('adds a safe return link to Fix price', () => {
    const href = fixPriceHref(
      {
        model_alias: 'a',
        ai_model_id: 'm',
        requests: 1,
        first_at: null,
        last_at: null,
        fix_href: '/console/models/m?pricing=edit',
      },
      '/console/spend?group=model'
    );
    const url = new URL(href, location.origin);
    expect(url.searchParams.get('back')).to.equal('/console/spend?group=model');
    expect(url.searchParams.get('pricing')).to.equal('edit');
  });
});
