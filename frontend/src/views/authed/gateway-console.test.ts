import { fixture, html, expect, waitUntil } from '@open-wc/testing';
import { render } from 'lit';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';

import { ConsoleReadCache } from '../../console-read-cache';
import {
  beginConsoleSession,
  setConsoleSession,
  settleConsoleSession,
} from '../../console-session';
import './gateway-console';
import {
  type GatewayConsole,
  readTrafficFilters,
  requestName,
  resultChip,
} from './gateway-console';
import { BRIEFING_RANGES } from '../../console-briefing-api';
import type { TrafficRequest } from '../../spend-api';
import { rollingRange } from '../../utils/briefing-format';
import { forgetPriceGapTargets } from '../../components/price-gap-fix';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';

/** A server price gap for `alias`, as GET /console/price-gaps lists it. */
function serverGap(
  alias: string,
  editor: string | null,
  cause = 'unknown_price'
) {
  return {
    id: `price:${alias}`,
    model_alias: alias,
    requests: 1,
    first_at: '2026-12-15T00:00:00+00:00',
    last_at: '2026-12-15T01:00:00+00:00',
    providers: ['example-provider'],
    cause,
    ai_model_id: editor,
    model_name: null,
    current_alias: alias,
    fingerprint: 'f'.repeat(64),
    editor: { available: editor !== null, ai_model_id: editor },
    historical: { available: false, reason: 'use_editor' },
    dismissed: false,
  };
}

/** The links a price-gap-fix resolved to, once the server answered. */
async function fixLinks(root: ParentNode): Promise<HTMLAnchorElement[]> {
  const fixes = [...root.querySelectorAll('price-gap-fix')];
  await waitUntil(
    () => fixes.every((f) => !f.shadowRoot?.querySelector('[aria-busy]')),
    'price targets resolve'
  );
  return fixes.flatMap((f) => [...f.shadowRoot!.querySelectorAll('a')]);
}

function row(patch: Partial<TrafficRequest> = {}): TrafficRequest {
  return {
    api_usage_id: 'usage-00000001',
    ai_model_id: 'model-1',
    timestamp: new Date(Date.now() - 12 * 60_000).toISOString(),
    status_code: 200,
    error_class: null,
    provider_name: 'example',
    model_alias: 'example-model',
    flow_id: null,
    flow_name: null,
    flow_execution_id: null,
    runtime_session_id: null,
    runtime_principal_type: null,
    runtime_principal_name: null,
    api_key_id: null,
    api_key_name: null,
    estimated_cost: 0.04,
    rate_source: 'catalog',
    unpriced: false,
    ...patch,
  };
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const COVERAGE = {
  period_start: '2026-12-15T00:00:00Z',
  period_end: '2026-12-16T00:00:00Z',
  requests: 20418,
  failed: 40,
  rate_limited: 12,
  unpriced: 3,
  unpriced_models: 1,
  priced: 20000,
  actual: 0,
  free: 0,
  price_gaps: [
    {
      model_alias: 'needs-rate',
      ai_model_id: 'model-2',
      requests: 3,
      first_at: null,
      last_at: null,
      fix_href: '/console/models/model-2?pricing=edit',
    },
  ],
  headline: 'Traffic includes one model with no price.',
};

describe('gateway-console', () => {
  let fetchStub: sinon.SinonStub;
  let previous: string;
  let items: TrafficRequest[];
  let exportStatus = 200;
  let reportable = 20418;

  const searches = (): URL[] =>
    fetchStub
      .getCalls()
      .map((c) => new URL(String(c.args[0]), location.origin))
      .filter((u) => u.pathname.endsWith('/gateway-usage/requests'));
  const counts = (): URL[] =>
    fetchStub
      .getCalls()
      .map((c) => new URL(String(c.args[0]), location.origin))
      .filter((u) => u.pathname.endsWith('/gateway-usage/requests/count'));

  function scope(
    account: string,
    permissions = ['view_cost']
  ): ConsoleReadCache {
    const cache = new ConsoleReadCache({
      person: 'reader',
      effectivePerson: 'reader',
      account,
      scope: 'report',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, permissions, cache });
    return cache;
  }

  beforeEach(() => {
    scope('first');
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    previous = location.href;
    history.replaceState({}, '', '/console/spend/gateway');
    exportStatus = 200;
    reportable = 20418;
    items = [
      row({
        api_usage_id: 'run-row',
        flow_execution_id: 'run-1',
        flow_name: 'PR reviewer',
      }),
      row({
        api_usage_id: 'agent-row',
        runtime_session_id: 'session-1',
        runtime_principal_name: 'Preloop agent',
      }),
      row({
        api_usage_id: 'unpriced-row',
        unpriced: true,
        estimated_cost: 0,
        ai_model_id: 'model-2',
        model_alias: 'needs-rate',
      }),
      row({
        api_usage_id: 'limited-row',
        status_code: 429,
        estimated_cost: 0,
        rate_source: null,
      }),
    ];
    forgetPriceGapTargets();
    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/console/price-gaps'))
        return json({
          items: [
            serverGap('needs-rate', 'model-2'),
            serverGap('example-model', null, 'id_absent'),
          ],
        });
      if (url.pathname.endsWith('/gateway-usage/coverage'))
        return json(COVERAGE);
      if (url.pathname.endsWith('/gateway-usage/export'))
        return exportStatus === 200
          ? new Response('id,timestamp\n1,a\n2,b\n', { status: 200 })
          : json({ detail: 'too big' }, exportStatus);
      if (url.pathname.endsWith('/gateway-usage/requests/count'))
        return json({ count: reportable });
      if (url.pathname.endsWith('/gateway-usage/requests'))
        return json({
          period_start: '2026-12-15T00:00:00Z',
          period_end: '2026-12-16T00:00:00Z',
          has_more: true,
          limit: 50,
          offset: Number(url.searchParams.get('offset') ?? 0),
          items,
        });
      return json({});
    });
  });

  afterEach(() => {
    setConsoleSession(null);
    fetchStub.restore();
    history.replaceState({}, '', previous);
  });

  async function mount(): Promise<GatewayConsole> {
    const element = await fixture<GatewayConsole>(
      html`<gateway-console></gateway-console>`
    );
    await waitUntil(
      () =>
        element.shadowRoot!.querySelectorAll('tbody tr').length ===
          items.length && !element.shadowRoot!.querySelector('.skeleton')
    );
    return element;
  }

  const text = (element: GatewayConsole): string =>
    element.shadowRoot!.textContent!.replace(/\s+/g, ' ');

  describe('shared traffic cache', () => {
    it('does not reuse a page or count from the previous projection', async () => {
      const cache = scope('first');
      const filters = {
        range: '24h',
        q: '',
        model: '',
        result: '',
        provider: '',
        key: '',
      };
      await cache.read(
        { resource: 'traffic.page', filters: { ...filters, offset: 0 } },
        async () => ({ items: [row({ runtime_principal_name: 'Old row' })] })
      ).refresh;
      await cache.read({ resource: 'traffic.count', filters }, async () => 8765)
        .refresh;
      fetchStub.callsFake(() => new Promise<Response>(() => undefined));
      const element = await fixture<GatewayConsole>(
        html`<gateway-console></gateway-console>`
      );
      expect(text(element)).not.to.contain('Old row');
      expect(text(element)).not.to.contain('8,765');
      expect(element.shadowRoot!.querySelector('tbody tr a')).to.equal(null);
    });

    it('drops the table and export review on account change', async () => {
      scope('first');
      const element = await mount();
      element.openExport();
      await element.updateComplete;
      scope('second');
      await element.updateComplete;
      expect(element.shadowRoot!.querySelector('tbody tr a')).to.equal(null);
      expect(element.shadowRoot!.querySelector('sl-dialog[open]')).to.equal(
        null
      );
      expect(element.headline).to.equal('');
      expect(text(element)).not.to.contain('20,418');
    });

    it('does not start a report if the shell cannot resolve its scope', async () => {
      setConsoleSession(null);
      beginConsoleSession();
      try {
        const element = await fixture<GatewayConsole>(
          html`<gateway-console></gateway-console>`
        );
        expect(searches()).to.have.length(0);
        settleConsoleSession();
        await waitUntil(() => text(element).includes('An admin can grant'));
        expect(searches()).to.have.length(0);
        expect(counts()).to.have.length(0);
      } finally {
        settleConsoleSession();
      }
    });

    it('ignores a refresh that finishes after the account changes', async () => {
      let finish!: (response: Response) => void;
      const late = new Promise<Response>((resolve) => (finish = resolve));
      fetchStub.callsFake(() => late);
      const element = await fixture<GatewayConsole>(
        html`<gateway-console></gateway-console>`
      );
      await waitUntil(() => searches().length === 1);
      scope('second');
      finish(json({ items, count: 4, headline: 'Previous account' }));
      await new Promise((resolve) => setTimeout(resolve, 0));
      await element.updateComplete;
      expect(text(element)).to.contain('An admin can grant');
      expect(element.headline).to.equal('');
      expect(element.shadowRoot!.querySelector('tbody tr')).to.equal(null);
    });

    it('rejects a known restricted scope before starting any read', async () => {
      scope('first', []);
      const element = await fixture<GatewayConsole>(
        html`<gateway-console></gateway-console>`
      );
      expect(searches()).to.have.length(0);
      expect(counts()).to.have.length(0);
      expect(text(element)).to.contain('An admin can grant');
    });

    it('clears warm results when only the count loses access', async () => {
      const cache = scope('first');
      const first = await mount();
      first.remove();
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        if (String(input).includes('/requests/count'))
          return json({ detail: 'Refused' }, 403);
        return new Promise<Response>(() => undefined);
      });
      const again = await fixture<GatewayConsole>(
        html`<gateway-console></gateway-console>`
      );
      await waitUntil(() => cache.disposed);
      await again.updateComplete;
      expect(again.shadowRoot!.querySelector('tbody tr a')).to.equal(null);
      expect(text(again)).to.contain('An admin can grant');
    });
  });

  it('starts at 24 hours and reads the count on its own', async () => {
    await mount();
    const page = searches()[0];
    const start = Date.parse(page.searchParams.get('start_date')!);
    const end = Date.parse(page.searchParams.get('end_date')!);
    expect(Math.round((end - start) / 3_600_000)).to.equal(24);
    expect(counts()).to.have.length(1);
    expect(counts()[0].searchParams.get('start_date')).to.equal(
      page.searchParams.get('start_date')
    );
  });

  it('searches requests by name and keeps the text in the URL', async () => {
    const element = await mount();
    const input = element.shadowRoot!.querySelector<HTMLInputElement>(
      'input[type="search"]'
    )!;
    input.value = 'reviewer';
    input.dispatchEvent(new Event('input'));
    await waitUntil(
      () => searches().at(-1)!.searchParams.get('search') === 'reviewer'
    );
    expect(new URLSearchParams(location.search).get('q')).to.equal('reviewer');
    expect(counts().at(-1)!.searchParams.get('search')).to.equal('reviewer');
  });

  it('shows the live matched count beside the page', async () => {
    const element = await mount();
    await waitUntil(() => text(element).includes('1–4 of 20,418 results'));
  });

  it('keeps request, result and model in priority order', async () => {
    const element = await mount();
    const heads = [...element.shadowRoot!.querySelectorAll('th')].map((th) =>
      th.textContent!.trim()
    );
    expect(heads).to.deep.equal([
      'Request',
      'Result',
      'Model',
      'Time',
      'Key',
      'Rate',
      'Cost',
    ]);
  });

  it('opens the run or session behind a request', async () => {
    const element = await mount();
    const links = [
      ...element.shadowRoot!.querySelectorAll('td.request > a'),
    ].map((a) => new URL((a as HTMLAnchorElement).href).pathname);
    expect(links).to.deep.equal([
      '/console/runs/run-1',
      '/console/sessions/session-1',
    ]);
  });

  it('puts Fix price beside a missing rate and no charge on a rate limit', async () => {
    const element = await mount();
    const rows = element.shadowRoot!.querySelectorAll('tbody tr');
    const [fix] = await fixLinks(rows[2].querySelector('td.col-cost')!);
    expect(fix.textContent).to.equal('Fix price');
    const url = new URL(fix.href);
    expect(url.pathname).to.equal('/console/models/model-2');
    expect(url.searchParams.get('back')).to.equal('/console/spend/gateway');
    expect(rows[2].querySelector('sl-badge')!.textContent).to.equal('Unpriced');
    expect(rows[3].querySelector('sl-badge')!.textContent).to.equal(
      'Rate limited'
    );
    expect(rows[3].querySelector('td.col-cost')!.textContent).to.contain(
      'No charge'
    );
  });

  it('shows time, cost and model once as request columns disappear', async () => {
    const original = { width: innerWidth, height: innerHeight };
    try {
      await loadShoelaceTokens();
      items[1].estimated_cost = 0;
      items.push(
        row({
          api_usage_id: 'unknown',
          estimated_cost: null,
          rate_source: null,
        })
      );
      const element = await mount();
      const rows =
        element.shadowRoot!.querySelectorAll<HTMLTableRowElement>('tbody tr');
      const costs = ['$0.04 est.', '$0.00 est.', null, 'No charge', '—'];
      for (const width of [767, 768, 820, 1023, 1024]) {
        await setViewport({ width, height: 900 });
        rows.forEach((tr, i) => {
          const label = `row ${i} at ${width}px`;
          const visible = tr.innerText.replace(/\s+/g, ' ');
          const request = tr.cells[0].innerText.replace(/\s+/g, ' ');
          const checkFact = (fact: string, inRequest: boolean): void => {
            expect(
              visible.split(fact).length - 1,
              `${label}: ${fact}`
            ).to.equal(1);
            expect(request.includes(fact), label).to.equal(inRequest);
          };
          checkFact(items[i].model_alias!, width < 768);
          checkFact('12m ago', width < 1024);
          const cost = costs[i];
          if (cost !== null) checkFact(cost, width < 1024);
        });
      }
    } finally {
      await setViewport(original);
    }
  });

  it('keeps a long model alias readable without scrolling away from prices', async () => {
    const original = { width: innerWidth, height: innerHeight };
    try {
      await loadShoelaceTokens();
      const alias = 'm'.repeat(239);
      items[0].model_alias = alias;
      items[0].estimated_cost = 12_345_678.91;
      items[1].timestamp = new Date(Date.now() - 24 * 3_600_000).toISOString();
      const element = await mount();
      const root = element.shadowRoot!;
      const card = root.querySelector<HTMLElement>('.card.table')!;
      const model = root.querySelector<HTMLButtonElement>('.col-model button')!;
      for (const width of [390, 820, 1280, 1440]) {
        await setViewport({ width, height: 900 });
        // Leave room for the wide shell's sidebar and page insets.
        element.style.width = width >= 1280 ? `${width - 232 - 64}px` : '';
        const label = `model at ${width}px`;
        if (width < 768) {
          expect(
            root.querySelector<HTMLElement>('td.request')!.innerText
          ).to.contain(alias);
        } else {
          model.focus();
          expect(model.matches(':focus'), label).to.be.true;
          expect(model.innerText, label).to.equal(alias);
          const text = document.createRange();
          text.selectNodeContents(model);
          const bounds = text.getBoundingClientRect();
          expect(bounds.width, label).to.be.at.most(model.clientWidth + 1);
          expect(bounds.height, label).to.be.at.most(model.clientHeight + 1);
          model.blur();
        }
        expect(card.scrollWidth, label).to.equal(card.clientWidth);
      }
    } finally {
      await setViewport(original);
    }
  });

  it('keeps one reachable Fix price per unpriced row across breakpoints', async () => {
    const original = { width: innerWidth, height: innerHeight };
    try {
      await loadShoelaceTokens();
      const element = await mount();
      const rows = element.shadowRoot!.querySelectorAll('tbody tr');
      const links = await fixLinks(rows[2]);
      for (const width of [390, 767, 768, 820, 1023, 1024, 1280, 1440]) {
        await setViewport({ width, height: 900 });
        const visible = links.filter((link) => link.getClientRects().length);
        expect(visible, `Fix price at ${width}px`).to.have.length(1);
        const [link] = visible;
        expect(link.textContent).to.equal('Fix price');
        expect(link.pathname).to.equal('/console/models/model-2');
        const rect = link.getBoundingClientRect();
        expect(rect.left).to.be.at.least(0);
        expect(rect.right).to.be.at.most(width);
        link.focus();
        expect(link.matches(':focus')).to.be.true;
      }
      expect(rows[3].querySelector('price-gap-fix')).to.equal(null);
    } finally {
      await setViewport(original);
    }
  });

  it('filters by state and keeps it in the URL', async () => {
    const element = await mount();
    const select = element.shadowRoot!.querySelector<HTMLSelectElement>(
      'select[aria-label="State"]'
    )!;
    select.value = 'rate_limited';
    select.dispatchEvent(new Event('change'));
    await element.updateComplete;
    expect(new URLSearchParams(location.search).get('result')).to.equal(
      'rate_limited'
    );
    expect(searches().at(-1)!.searchParams.get('result')).to.equal(
      'rate_limited'
    );
  });

  it('filters by model from a row and removes the filter again', async () => {
    const element = await mount();
    element
      .shadowRoot!.querySelector<HTMLButtonElement>('td.col-model button')!
      .click();
    await element.updateComplete;
    expect(searches().at(-1)!.searchParams.get('model_alias')).to.equal(
      'example-model'
    );
    expect(text(element)).to.contain('Model example-model');
    const remove =
      element.shadowRoot!.querySelector<HTMLElement>('.scope sl-button')!;
    remove.click();
    await element.updateComplete;
    expect(searches().at(-1)!.searchParams.has('model_alias')).to.be.false;
  });

  it('restores filters from the URL', () => {
    const f = readTrafficFilters('?range=7d&result=failed&q=x&page=2&model=m');
    expect(f).to.include({
      range: '7d',
      result: 'failed',
      query: 'x',
      offset: 50,
      model: 'm',
    });
    expect(readTrafficFilters('?range=bogus').range).to.equal('24h');
  });

  it('opens the period and agent a Breakdowns link names', async () => {
    const asOf = '2026-12-15T10:05:00.000Z';
    items = [row({ runtime_principal_name: 'Writer' })];
    history.replaceState(
      {},
      '',
      `/console/spend/gateway?range=last-30&as_of=${asOf}&tab=agents&agent=agent-7`
    );
    const element = await mount();
    const query = searches().at(-1)!.searchParams;
    expect(query.get('agent_id')).to.equal('agent-7');
    expect(query.get('end_date')).to.equal(asOf);
    expect(query.get('start_date')).to.equal('2026-11-15T10:05:00.000Z');
    expect(counts().at(-1)!.searchParams.get('agent_id')).to.equal('agent-7');
    const range = element.shadowRoot!.querySelector<HTMLSelectElement>(
      'select[aria-label="Range"]'
    )!;
    expect(range.value).to.equal('30d');

    const remove = element.shadowRoot!.querySelector<HTMLElement>(
      '[aria-label="Remove Agent Writer"]'
    )!;
    remove.click();
    await element.updateComplete;
    expect(searches().at(-1)!.searchParams.has('agent_id')).to.equal(false);
    expect(new URLSearchParams(location.search).has('agent')).to.equal(false);
  });

  it('keeps exact and calendar dates of a link until a range is chosen', async () => {
    const start = '2026-11-01T00:00:00Z';
    const end = '2026-12-01T00:00:00Z';
    history.replaceState(
      {},
      '',
      `/console/spend/gateway?start_date=${start}&end_date=${end}&flow=flow-1`
    );
    const element = await mount();
    const query = searches().at(-1)!.searchParams;
    expect(query.get('start_date')).to.equal(start);
    expect(query.get('end_date')).to.equal(end);
    expect(query.get('flow_id')).to.equal('flow-1');
    const range = element.shadowRoot!.querySelector<HTMLSelectElement>(
      'select[aria-label="Range"]'
    )!;
    expect(range.selectedOptions[0].textContent).to.contain('2026-11-01');
    range.value = '7d';
    range.dispatchEvent(new Event('change'));
    await element.updateComplete;
    expect(location.search).to.contain('range=7d');
    expect(location.search).not.to.contain('start_date');

    expect(readTrafficFilters('?range=this-month').period).not.to.equal(null);
    expect(readTrafficFilters('?range=nonsense').range).to.equal('24h');
  });

  it('knows every period of Home, so its links keep the period', () => {
    for (const range of BRIEFING_RANGES)
      expect(
        readTrafficFilters(`?range=${rollingRange(range)}`).range,
        range
      ).to.equal(rollingRange(range));
  });

  it('names the price gap in the side card with its fix and Spend', async () => {
    const element = await mount();
    await waitUntil(() => text(element).includes('Check missing prices'));
    const side = element.shadowRoot!.querySelector('aside')!;
    const labels = [
      ...side.querySelectorAll('a'),
      ...(await fixLinks(side)),
    ].map((a) => a.textContent!.trim());
    expect(labels).to.include('Fix price · needs-rate');
    expect(labels).to.include('Apply to past usage');
    expect(labels).to.include('Spend');
  });

  it('reports its headline to the header', async () => {
    const heard: string[] = [];
    document.addEventListener('traffic-headline', (e) =>
      heard.push((e as CustomEvent<string>).detail)
    );
    await mount();
    await waitUntil(() => heard.length > 0);
    expect(heard[0]).to.equal('Traffic includes one model with no price.');
  });

  it('discloses key and rate and explains export scope under filters', async () => {
    history.replaceState({}, '', '/console/gateway?model=example');
    const element = await mount();
    const details =
      element.shadowRoot!.querySelector<HTMLDetailsElement>('.rate-details')!;
    details.querySelector('summary')!.click();
    expect(details.open).to.equal(true);
    expect(details.textContent).to.contain('Rate ·');
    expect(details.textContent).to.contain('Key ·');
    element.openExport();
    await element.updateComplete;
    expect(text(element)).to.contain(
      'Search, state, model, provider, key, agent and flow filters do not apply.'
    );
  });

  it('previews the account export independently of the visible request count', async () => {
    reportable = 4;
    const element = await mount();
    element.openExport();
    await element.updateComplete;
    const dialog = element.shadowRoot!.querySelector(
      'sl-dialog[label="Export usage"]'
    )!;
    const words = dialog.textContent!.replace(/\s+/g, ' ');
    expect(words).to.contain('10,000 account requests');
    expect(words).to.contain('Usage row ID, Time, Model alias');
    expect(words).to.contain(
      'Message content and key material are never included.'
    );
    dialog.querySelector<HTMLElement>('sl-button[variant="primary"]')!.click();
    await waitUntil(() => dialog.textContent!.includes('Downloaded 2 rows'));
    expect(dialog.textContent).to.contain('20,418 requests');
  });

  it('asks to reduce the range when the export is too large', async () => {
    exportStatus = 413;
    const element = await mount();
    element.openExport();
    await element.updateComplete;
    const dialog = element.shadowRoot!.querySelector(
      'sl-dialog[label="Export usage"]'
    )!;
    dialog.querySelector<HTMLElement>('sl-button[variant="primary"]')!.click();
    await waitUntil(() =>
      dialog.textContent!.includes('Reduce the date range.')
    );
  });

  it('shows the empty state with Open Models', async () => {
    items = [];
    const element = await fixture<GatewayConsole>(
      html`<gateway-console></gateway-console>`
    );
    await waitUntil(() =>
      text(element).includes('Model requests and limits will appear here.')
    );
    expect(element.shadowRoot!.querySelector('table') === null).to.be.true;
  });

  it('retries after an error and explains lost access', async () => {
    let status = 500;
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/gateway-usage/requests'))
        return status === 200
          ? json({ has_more: false, limit: 50, offset: 0, items })
          : json({ detail: 'x' }, status);
      if (url.pathname.endsWith('/requests/count')) return json({ count: 4 });
      return json(COVERAGE);
    });
    const element = await fixture<GatewayConsole>(
      html`<gateway-console></gateway-console>`
    );
    await waitUntil(() =>
      text(element).includes('Could not load Gateway traffic.')
    );
    status = 200;
    (
      element.shadowRoot!.querySelector('.error sl-button') as HTMLElement
    ).click();
    await waitUntil(
      () => element.shadowRoot!.querySelectorAll('tbody tr').length === 4
    );

    status = 403;
    const denied = await fixture<GatewayConsole>(
      html`<gateway-console></gateway-console>`
    );
    await waitUntil(() =>
      text(denied).includes('An admin can grant the required access.')
    );
  });
});

describe('Gateway traffic metadata', () => {
  it('distinguishes usage, gateway and upstream IDs in the account CSV', () => {
    const element = document.createElement('gateway-console');
    element['filters'] = readTrafficFilters('?result=failed');
    const root = document.createElement('div');
    render(element.render(), root);
    const text = root
      .querySelector('sl-dialog')!
      .textContent!.replace(/\s+/g, ' ');
    expect(text).to.include(
      'Usage row ID, Time, Model alias, Provider, Upstream provider, ' +
        'Upstream request ID, Status, Input tokens, Output tokens, Total tokens, ' +
        'Estimated cost, Upstream parameters, Gateway request ID, ' +
        'Private review, Credential reference, Transport attempts'
    );
    expect(text)
      .to.include('X-Preloop-Gateway-Request-Id')
      .and.include('gateway_request_id')
      .and.include('upstream_request_id')
      .and.include('private_review=True')
      .and.include('transport_attempts=0')
      .and.include('before dispatch')
      .and.include('upstream_parameters')
      .and.include('store')
      .and.include('missing flag is unknown')
      .and.include('Older exports')
      .and.include('filters do not apply');
  });

  it('shows a failed request without offering a filter for a missing alias', () => {
    const element = document.createElement('gateway-console');
    const root = document.createElement('tbody');
    for (const model_alias of [null, '', '  ']) {
      render(
        element['renderRow'](
          row({
            status_code: 403,
            ai_model_id: null,
            model_alias,
            provider_name: null,
            rate_source: null,
            estimated_cost: null,
          })
        ),
        root
      );
      expect(root.textContent)
        .to.include('Failed')
        .and.include('Unknown model');
      expect(root.querySelector('a, button, price-gap-fix')).to.be.null;
      expect(root.querySelector('.col-cost')?.textContent?.trim()).to.equal(
        '—'
      );
    }
    render(element['renderRow'](row({ estimated_cost: null })), root);
    expect(
      root.querySelector('button[title="Only this model"]')?.textContent
    ).to.include('example-model');
  });
});

describe('gateway-console helpers', () => {
  it('reads a rate limit as no failure and an unpriced success as Unpriced', () => {
    expect(resultChip(row({ status_code: 429 })).label).to.equal(
      'Rate limited'
    );
    expect(resultChip(row({ status_code: 502 })).label).to.equal('Failed');
    expect(resultChip(row({ unpriced: true })).label).to.equal('Unpriced');
    expect(resultChip(row()).label).to.equal('Allowed');
  });

  it('names a lone request by its id', () => {
    expect(requestName(row()).label).to.equal('Request usage-00');
    expect(requestName(row()).href).to.equal(null);
  });
});
