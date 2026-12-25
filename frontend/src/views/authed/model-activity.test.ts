import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import '../../setup-tests';
import { invalidateApiCaches } from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import './settings/ai-model-detail-view';
import type { AIModelDetailView } from './settings/ai-model-detail-view';
import type { ModelPriceHistory } from './model-history';

const grants = [
  'view_ai_models',
  'view_runtime_sessions',
  'view_others_work',
  'view_flows',
];
const token_usage = {
  total_tokens: 79,
  prompt_tokens: 58,
  completion_tokens: 21,
};
const model = {
  id: 'model',
  name: 'Review model',
  provider_name: 'custom',
  model_identifier: 'demo',
  model_kind: 'llm',
};
const session = {
  id: 'session',
  title: 'Release notes',
  terminal_location: { multiplexer: 'herdr', tab_label: 'Checks' },
  token_usage,
  cost_is_known: true,
  estimated_cost: 12.34,
};
const request = {
  api_usage_id: 'request',
  endpoint: '/chat',
  method: 'POST',
  runtime_session_id: 'session',
  token_usage,
  estimated_cost: 6.17,
  outcome: 'success',
  timestamp: '2026-01-03T00:00:00Z',
  excerpt:
    'request.content: Keep $25 in the example. request.response.usage.cost: 25 response.usage.cost: 6.17 response.usage.cost_details.upstream_inference_cost: 5.19 response.usage.total_tokens: 79',
};
const day = { date: '2026-01-03', request_count: 2, estimated_cost: 16.78 };
const summary = {
  ai_model_id: model.id,
  model_name: model.name,
  total_requests: 2,
  successful_requests: 2,
  failed_requests: 0,
  unpriced_requests: 0,
  review_runs: 2,
  cost_per_review: 8.39,
  estimated_cost: 16.78,
  token_usage,
  requests_by_day: [day],
  usage_by_session: [],
};
const amounts = /12\.34|6\.17|5\.19|16\.78|8\.39|35\.67/;
const text = (el: Element): string => el.shadowRoot!.textContent ?? '';
const tables = (el: Element): Element[] =>
  Array.from(el.shadowRoot!.querySelectorAll('console-windowed-list'));
function rendered(el: Element): string {
  return [el, ...tables(el)]
    .map((node) => node.shadowRoot!.innerHTML)
    .join(' ');
}
type Reply = (params: URLSearchParams) => unknown;
function page(
  items: object[],
  flags: { cost_withheld?: boolean } = {}
): (params: URLSearchParams) => object {
  return (params) => ({
    total: items.length,
    items: params.get('limit') === '0' ? [] : items,
    ...flags,
  });
}

describe('New model detail spend', () => {
  let original: string;
  let cache: ConsoleReadCache;
  let sessions: Reply;
  let requests: Reply;
  let usage: Reply;
  let permissions: string[];
  let previewWithheld: boolean;

  beforeEach(() => {
    original = location.href;
    localStorage.setItem('accessToken', 'local-fixture');
    invalidateApiCaches();
    setNewConsoleForTest(true);
    cache = new ConsoleReadCache({
      person: 'reader',
      effectivePerson: 'reader',
      account: 'account',
      scope: 'account',
      accessRevision: 'one',
    });
    permissions = [...grants, 'view_cost'];
    setConsoleSession({ enabled: true, permissions, cache });
    sessions = page([{ ...session, cost_withheld: false }]);
    requests = page([request], { cost_withheld: false });
    usage = () => ({ ...summary, cost_withheld: false });
    previewWithheld = false;
    sinon.stub(unifiedWebSocketManager, 'connect').resolves();
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(window, 'fetch').callsFake(async (input) => {
      const { pathname, searchParams } = new URL(
        String(input),
        location.origin
      );
      const get = async (): Promise<unknown> => {
        if (pathname.endsWith('/me'))
          return { id: 'reader', account_id: 'account', permissions };
        if (pathname.endsWith('/features')) return { features: {} };
        if (pathname.endsWith('/ai-models/model')) return model;
        if (pathname.endsWith('/pricing'))
          return {
            ai_model_id: model.id,
            source: 'model_config',
            price: { input_per_1m: 3 },
            currency: 'USD',
          };
        if (pathname.endsWith('/summary')) return usage(searchParams);
        if (pathname.endsWith('/interactions')) return requests(searchParams);
        if (pathname.endsWith('/runtime-sessions'))
          return sessions(searchParams);
        if (pathname.endsWith('/used-by')) return { agents: [], flows: [] };
        if (pathname.endsWith('/reprice/reviewed'))
          return {
            dry_run: true,
            preview_token: 'preview',
            rows_examined: 7,
            rows_updated: 4,
            rows_skipped: 3,
            cost_before: 6.17,
            cost_after: 12.34,
            cost_withheld: previewWithheld,
          };
        return [];
      };
      return Response.json(await get());
    });
  });
  afterEach(() => {
    history.replaceState(null, '', original);
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    sinon.restore();
    localStorage.removeItem('accessToken');
    invalidateApiCaches();
  });

  async function mount(tab: string): Promise<AIModelDetailView> {
    history.replaceState(null, '', '/console/models/model?tab=' + tab);
    const el = await fixture<AIModelDetailView>(
      html`<ai-model-detail-view modelId="model"></ai-model-detail-view>`
    );
    await waitUntil(() =>
      tab === 'activity'
        ? tables(el).length === 2 &&
          tables(el).every((t) => text(t).includes('79'))
        : text(el).includes(tab === 'usage' ? '2 review runs' : 'Open case')
    );
    return el;
  }

  for (const tab of ['activity', 'pricing', 'usage']) {
    it(
      'does not render legacy numbers without the grant on ' + tab,
      async () => {
        permissions.splice(permissions.indexOf('view_cost'), 1);
        usage = () => summary;
        requests = page([request]);
        sessions = page([session]);
        const el = await mount(tab);
        if (tab === 'activity') {
          const [first, second] = tables(el);
          expect(text(first))
            .to.include('Checks · Release notes')
            .and.include('Open in window');
          second
            .shadowRoot!.querySelector<HTMLButtonElement>(
              'button[aria-expanded]'
            )!
            .click();
          await waitUntil(() => text(second).includes('Keep $25'));
          expect(text(second))
            .to.include('request.response.usage.cost: 25')
            .and.include('response.usage.total_tokens: 79');
        } else if (tab === 'pricing') {
          expect(text(el).replace(/\s+/g, ' '))
            .to.include('$3.00')
            .and.include('2 reviews');
        } else expect(text(el)).to.include('2 req').and.include('79');
        expect(rendered(el)).not.to.match(amounts);
        expect(rendered(el)).to.include('Withheld');
      }
    );
  }

  it('distinguishes known zero from absent, unknown and unpriced activity', async () => {
    sessions = page(
      [
        session,
        { ...session, id: 'zero', estimated_cost: 0 },
        { ...session, id: 'missing', cost_is_known: undefined },
        { ...session, id: 'unknown', cost_is_known: false },
        { ...session, id: 'null', estimated_cost: null },
      ],
      { cost_withheld: false }
    );
    requests = page(
      [
        request,
        { ...request, api_usage_id: 'zero', estimated_cost: 0 },
        { ...request, api_usage_id: 'absent', estimated_cost: undefined },
        { ...request, api_usage_id: 'unknown', cost_is_known: false },
        { ...request, api_usage_id: 'gap', unpriced: true },
      ],
      { cost_withheld: false }
    );
    const el = await mount('activity');
    for (const [i, t] of tables(el).entries()) {
      const costs = Array.from(
        t.shadowRoot!.querySelectorAll('tr.data td:nth-child(3)'),
        (td) => td.textContent?.split('·').pop()?.trim()
      );
      expect(costs).to.deep.equal([
        i ? '$6.17 est.' : '$12.34 est.',
        '$0.00 est.',
        'Unknown',
        'Unknown',
        i ? 'Unpriced' : 'Unknown',
      ]);
    }
  });

  it('keeps daily coverage and review runs without inventing a total or an exact tooltip', async () => {
    usage = () => ({
      ...summary,
      cost_withheld: false,
      unpriced_requests: 1,
      estimated_cost: 6.17,
      cost_per_review: null,
      requests_by_day: [
        { ...day, request_count: 1, estimated_cost: 0 },
        { ...day, date: '2026-01-04', request_count: 1, estimated_cost: null },
      ],
    });
    const el = await mount('usage');
    expect(rendered(el)).not.to.match(amounts);
    expect(text(el).match(/\$0\.00/g)).to.have.length(1);
    expect(text(el))
      .to.include('Unknown')
      .and.include('1 unpriced')
      .and.include('2 review runs');
    expect(el.shadowRoot!.querySelectorAll('[title="$0.00"]')).to.have.length(
      1
    );
  });

  it('honors an independent recent request veto even with a priced summary', async () => {
    requests = page([
      { ...request, cost_withheld: true, estimated_cost: null },
    ]);
    const el = await mount('pricing');
    expect(text(el)).to.include('Withheld').and.include('Review usage');
    expect(rendered(el)).not.to.match(amounts);
    expect(text(el)).not.to.include('$0.00');
  });

  it('clears both tables and the open excerpt on a later page veto', async () => {
    requests = (p) =>
      p.has('offset') && p.get('offset') === '1'
        ? {
            items: [{ ...request, api_usage_id: 'next', estimated_cost: null }],
            total: 2,
            cost_withheld: true,
          }
        : {
            ...page([request], { cost_withheld: false })(p),
            total: 2,
          };
    const el = await mount('activity');
    const [first, second] = tables(el);
    await waitUntil(
      () => text(first).includes('$12.34') && text(second).includes('$6.17')
    );
    second
      .shadowRoot!.querySelector<HTMLButtonElement>('button[aria-expanded]')!
      .click();
    await waitUntil(() => text(second).includes('5.19'));
    second.shadowRoot!.querySelector<HTMLButtonElement>('button.more')!.click();
    await waitUntil(
      () => second.shadowRoot!.querySelectorAll('tr.data').length === 2
    );
    expect(text(second)).to.include('Keep $25');
    expect(rendered(el)).not.to.match(amounts);
    expect(text(first)).to.include('Withheld');
  });

  it('keeps measured zero and exact authorized review and day amounts', async () => {
    usage = () => ({
      ...summary,
      cost_withheld: false,
      estimated_cost: 0,
      cost_per_review: 0,
      requests_by_day: [{ ...day, estimated_cost: 0 }],
    });
    const el = await mount('usage');
    expect(text(el).match(/\$0\.00/g)).to.have.length(3);
    expect(el.shadowRoot!.querySelectorAll('[title="$0.00"]')).to.have.length(
      2
    );
  });

  it('names covered requests by where their cost came from', async () => {
    const zero = { ...request, estimated_cost: 0 };
    requests = page(
      [
        { ...zero, rate_source: 'subscription' },
        { ...zero, api_usage_id: 'free', rate_source: 'model_config' },
      ],
      { cost_withheld: false }
    );
    const el = await mount('activity');
    const costs = Array.from(
      tables(el)[1].shadowRoot!.querySelectorAll('tr.data td:nth-child(3)'),
      (td) => td.textContent?.split('·').pop()?.trim()
    );
    expect(costs).to.deep.equal(['Covered by subscription', '$0.00 est.']);
  });

  for (const [total, zero, words] of [
    [0, 'covered', 'Covered by subscription'],
    [0, 'unclear', 'Not shown here'],
    // Next to paid use, a zero may also be a model price of zero.
    [2, 'covered', 'Not shown here'],
  ] as const)
    it(`never states a zero as the cost of covered use (${total}, ${zero})`, async () => {
      usage = () => ({
        ...summary,
        cost_withheld: false,
        estimated_cost: total,
        zero_cost: zero,
        requests_by_day: [{ ...day, estimated_cost: 0 }],
      });
      const el = await mount('usage');
      expect(text(el)).to.include(words);
      expect(text(el)).not.to.include('$0.00');
      expect(text(el).includes('$2.00')).to.equal(total === 2);
    });

  it('keeps unmarked account decisions unknown even on a granted profile', async () => {
    usage = () => summary;
    requests = page([request]);
    sessions = page([session]);
    const el = await mount('pricing');
    expect(text(el)).to.include('Unknown').and.include('Open case');
    expect(rendered(el)).not.to.match(amounts);
  });

  it('ignores a price and exact title from a retired or failed summary read', async () => {
    await cache.read(
      { resource: 'model.usage', filters: { id: model.id }, range: 'last-30' },
      async () => summary
    ).refresh;
    usage = () => {
      throw new TypeError('Offline');
    };
    history.replaceState(null, '', '/console/models/model?tab=usage');
    const el = await fixture<AIModelDetailView>(
      html`<ai-model-detail-view modelId="model"></ai-model-detail-view>`
    );
    await waitUntil(() => text(el).includes('Could not load usage'));
    expect(rendered(el)).not.to.match(amounts);
    expect(text(el)).not.to.include('2 review runs');
  });

  it('removes earlier activity on a private search count veto and discards a late page', async () => {
    const el = await mount('activity');
    await waitUntil(() => rendered(el).includes('$6.17'));
    const input = el.shadowRoot!.querySelector<HTMLInputElement>(
      'sl-input[label="Search captured requests"]'
    )!;
    let finish!: () => void;
    const gate = new Promise<void>((resolve) => {
      finish = resolve;
    });
    let pending = false;
    requests = async (params) => {
      if (params.get('query') !== 'private phrase')
        return page([request], { cost_withheld: false })(params);
      if (params.get('limit') === '0')
        return { items: [], total: 1, cost_withheld: true };
      pending = true;
      await gate;
      return page([{ ...request, flow_name: 'Private result' }], {
        cost_withheld: false,
      })(params);
    };
    input.value = 'private phrase';
    input.dispatchEvent(new Event('sl-input'));
    await waitUntil(() => pending && rendered(el).includes('Withheld'));
    expect(rendered(el)).not.to.match(amounts);
    finish();
    await waitUntil(() => rendered(el).includes('Private result'));
    expect(rendered(el)).not.to.match(amounts);
    const query = {
      resource: 'model.activity',
      filters: { model: model.id, kind: 'interactions', projection: 3 },
      range: 'last-30',
      cursor: null,
    };
    expect(JSON.stringify(cache.peek(query))).not.to.include('Private result');
    expect(location.search).not.to.include('private');
  });

  it('drops a pending private search on an access revision change', async () => {
    const el = await mount('activity');
    const input = el.shadowRoot!.querySelector<HTMLInputElement>(
      'sl-input[label="Search captured requests"]'
    )!;
    let finish!: () => void;
    const gate = new Promise<void>((resolve) => {
      finish = resolve;
    });
    let pending = false;
    requests = async (params) => {
      if (params.has('query')) {
        pending = true;
        await gate;
      }
      return page([{ ...request, flow_name: 'Late result' }], {
        cost_withheld: false,
      })(params);
    };
    input.value = 'temporary';
    input.dispatchEvent(new Event('sl-input'));
    await waitUntil(() => pending);
    const replacement = new ConsoleReadCache({
      ...cache.scope,
      accessRevision: 'two',
    });
    setConsoleSession({
      enabled: true,
      permissions: grants,
      cache: replacement,
    });
    finish();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(cache.disposed).to.be.true;
    expect(text(el)).to.include('cannot view');
    expect(rendered(el)).not.to.match(amounts);
    expect(rendered(el)).not.to.match(/Late result|temporary/);
  });

  for (const veto of [true, false]) {
    it(
      'keeps the reviewed count without previous amounts or delta after ' +
        (veto ? 'a preview veto' : 'a detail veto'),
      async () => {
        previewWithheld = veto;
        const el = await fixture<ModelPriceHistory>(
          html`<model-price-history
            since="2026-01-01T00:00:00Z"
          ></model-price-history>`
        );
        el.shadowRoot!.querySelector<HTMLElement>('sl-button')!.click();
        await waitUntil(() => text(el).includes('4 of 7'));
        if (!veto) {
          expect(text(el)).to.include('$12.34');
          el.hideCost = true;
          await el.updateComplete;
          el.hideCost = false;
          await el.updateComplete;
        }
        expect(rendered(el)).not.to.match(amounts);
        expect(text(el))
          .to.include('withheld')
          .and.include('Apply to past usage');
      }
    );
  }

  it('keeps money out of saved usage and activity, including earlier projections', async () => {
    const range = 'last-30';
    const old = {
      resource: 'model.activity',
      filters: { model: model.id, kind: 'runtime-sessions', projection: 2 },
      range,
      cursor: null,
    };
    await cache.read(old, async () => ({
      items: [{ id: 'previous', name: 'Previous', cost: 35.67 }],
      nextCursor: null,
    })).refresh;
    const el = await mount('activity');
    await waitUntil(() => rendered(el).includes('$12.34'));
    const saved = cache.peek({
      ...old,
      filters: { ...old.filters, projection: 3 },
    });
    expect(saved).to.exist;
    expect(JSON.stringify(saved)).not.to.match(amounts);
    const recent = cache.peek({
      ...old,
      filters: { ...old.filters, kind: 'interactions', projection: 3 },
    });
    expect(JSON.stringify(recent)).not.to.match(/Keep|excerpt|6\.17/);
    const totals = cache.peek({
      resource: 'model.usage',
      filters: { id: model.id, projection: 2 },
      range,
    });
    expect(JSON.stringify(totals))
      .to.include('total_requests')
      .and.not.match(amounts);
  });

  it('does not reuse priced facts on a same-model refresh or repopulate them after disposal', async () => {
    const el = await mount('usage');
    await waitUntil(() => text(el).includes('$8.39'));
    let finish!: () => void;
    const gate = new Promise<void>((resolve) => {
      finish = resolve;
    });
    usage = async () => {
      await gate;
      return { ...summary, cost_withheld: false };
    };
    el.onBeforeEnter({ params: { modelId: model.id }, search: '?tab=usage' });
    await el.updateComplete;
    expect(text(el)).to.include('2 review runs');
    expect(rendered(el)).not.to.match(amounts);
    cache.dispose();
    finish();
    await el.updateComplete;
    expect(rendered(el)).not.to.match(amounts);
    expect(text(el)).to.include('cannot view');
  });
});
