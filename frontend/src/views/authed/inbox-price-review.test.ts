import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import { formatLocalDateTime } from '../../utils/date';
import type { InboxView } from './inbox-view';
import './inbox-view';

const group = {
  model_alias: 'Sample model',
  provider_name: 'Example provider',
  ai_model_id: 'historical-only',
  request_count: 4,
  estimated_cost: 0,
  zero_priced_request_count: 2,
  unpriced_request_count: 0,
};

const summary = {
  period_start: '2026-03-05T00:00:00Z',
  period_end: '2026-03-12T00:00:00Z',
  total_requests: 4,
  estimated_cost: 0,
  unpriced_requests: 0,
  usage_by_model: [group],
};

function json(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), { status });
}

describe('Recorded $0 costs in New Inbox', () => {
  let cache: ConsoleReadCache;
  let usage: () => Response | Promise<Response>;
  let dismissed: () => Response | Promise<Response>;
  let reads: URL[];
  let unexpected: string[];

  beforeEach(() => {
    cache = new ConsoleReadCache({
      account: 'account',
      scope: 'self',
      person: 'member',
      effectivePerson: 'member',
      accessRevision: '1',
    });
    usage = () => json(summary);
    dismissed = () => json({ items: [], total: 0 });
    reads = [];
    unexpected = [];
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon
      .stub(Storage.prototype, 'getItem')
      .withArgs('accessToken')
      .returns('synthetic');
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      const path = url.pathname;
      if ((init?.method ?? 'GET') !== 'GET' || path.includes('/ai-models')) {
        unexpected.push(path);
        throw new Error('Unexpected request');
      }
      if (path.endsWith('/gateway-usage/summary')) {
        reads.push(url);
        return usage();
      }
      if (path.endsWith('/attention/dismissals')) {
        reads.push(url);
        return dismissed();
      }
      if (path.endsWith('/inbox/count'))
        return json({ waiting: 0, decided: 0, mine: 0, by_kind: {} });
      return json({ items: [], next_cursor: null, total: 0 });
    });
  });

  afterEach(() => {
    setConsoleSession(null);
    sinon.restore();
    expect(unexpected).to.be.empty;
  });

  async function mountList(
    search = '',
    permissions = ['view_cost'],
    enabled = true
  ): Promise<InboxView> {
    setConsoleSession({ enabled, permissions, cache });
    const view = await fixture<InboxView>(
      html`<inbox-view
        .location=${{ pathname: '/console/inbox', search }}
      ></inbox-view>`
    );
    await waitUntil(() => view.shadowRoot!.querySelector('.empty'));
    return view;
  }

  const review = (view: InboxView) =>
    view.shadowRoot!.querySelector('.price-review');
  const words = (view: InboxView) =>
    review(view)?.textContent?.replace(/\s+/g, ' ') ?? '';

  // The list can already be empty while costs or shared dismissals are pending.
  async function mount(
    ...args: Parameters<typeof mountList>
  ): Promise<InboxView> {
    const view = await mountList(...args);
    await waitUntil(
      () => review(view)?.getAttribute('aria-busy') !== 'true',
      'recorded cost review finished'
    );
    return view;
  }

  async function finishLateRead(
    view: InboxView,
    finish: (response: Response) => void,
    data: unknown
  ): Promise<void> {
    const response = json(data);
    const parsed = sinon.spy(response, 'json');
    finish(response);
    await waitUntil(() => parsed.calledOnce, 'late response consumed');
    await parsed.firstCall.returnValue;
    await view.updateComplete;
  }

  it('shows only qualifying requests outside the routed count, with no model actions', async () => {
    const before = Date.now();
    const view = await mount();
    const text = words(view);
    expect(text).to.include('2 requests');
    expect(text).to.include('$0');
    expect(text).to.include('Sample model');
    expect(text).to.include('Example provider');
    expect(text).to.include('HTTP 499');
    expect(text).to.match(/subscription/i);
    expect(text).to.include(formatLocalDateTime(summary.period_start));
    expect(text).to.include(formatLocalDateTime(summary.period_end));
    expect(review(view)!.innerHTML).not.to.include('historical-only');
    expect(
      review(view)!.querySelectorAll('button, sl-button, a')
    ).to.have.length(1);
    expect(review(view)!.querySelector('a')!.getAttribute('href')).to.equal(
      '/console/spend?panel=pricing'
    );
    expect(view.shadowRoot!.querySelector('.state')!.textContent).to.include(
      'Nothing is waiting'
    );
    expect(view.shadowRoot!.querySelector('article')).to.equal(null);
    expect(reads).to.have.length(2);
    const query = reads.find((url) =>
      url.pathname.endsWith('/summary')
    )!.searchParams;
    expect([...query.keys()].sort()).to.deep.equal([
      'breakdown',
      'include_breakdown',
      'start_date',
    ]);
    expect(query.get('breakdown')).to.equal('models');
    expect(query.get('include_breakdown')).to.equal('true');
    const start = Date.parse(query.get('start_date')!);
    expect(start + 30 * 86400000).to.be.within(before, Date.now());
  });

  it('keeps bounded, mixed coverage distinct from missing prices on Limits and prices', async () => {
    usage = () =>
      json({
        ...summary,
        total_requests: 10,
        estimated_cost: 1,
        unpriced_requests: 1,
        usage_by_model: [
          { ...group, estimated_cost: 1, unpriced_request_count: 1 },
          {
            ...group,
            model_alias: 'Unpriced only',
            zero_priced_request_count: 0,
          },
        ],
      });
    const view = await mount('?kind=limits');
    expect(words(view)).to.include('2 requests');
    expect(words(view)).to.include('1 unpriced');
    expect(words(view)).to.include('Partial');
    expect(words(view)).to.include('8 of 10 requests');
    expect(words(view)).to.include('20 of the busiest model groups');
    expect(words(view)).not.to.include('Unpriced only');
    expect(reads).to.have.length(2);
  });

  it('does not infer a price from an empty period or a zero subtotal', async () => {
    usage = () => json({ ...summary, total_requests: 0, usage_by_model: [] });
    const view = await mount();
    expect(review(view)).to.equal(null);
    usage = () =>
      json({
        ...summary,
        usage_by_model: [{ ...group, zero_priced_request_count: 0 }],
      });
    view.remove();
    expect(review(await mount())).to.equal(null);
    expect(reads.filter((r) => r.pathname.endsWith('/summary'))).to.have.length(
      2
    );
  });

  it('honours the shared fingerprint and reopens only for a changed group', async () => {
    dismissed = () =>
      json({
        items: [
          {
            item_id: 'pricing:zero-priced',
            fingerprint: 'zero:Sample model',
            snooze_until: null,
          },
        ],
        total: 1,
      });
    const view = await mount();
    expect(reads).to.have.length(2);
    expect(review(view)).to.equal(null);
    view.remove();
    usage = () =>
      json({
        ...summary,
        usage_by_model: [{ ...group, model_alias: 'Other model' }],
      });
    const again = await mount();
    // The last answer, no question, stands until the fresh one arrives.
    await waitUntil(() => words(again).includes('Other model'));
    expect(reads).to.have.length(4);
  });

  it('never asks outside New, without cost access or in an unrelated filter', async () => {
    (await mount('', ['view_cost'], false)).remove();
    (await mount('', [])).remove();
    for (const search of [
      '?state=decided',
      '?kind=failures',
      '?range=7d',
      '?q=sample',
    ]) {
      const view = await mount(search);
      expect(review(view)).to.equal(null);
      view.remove();
    }
    expect(reads).to.be.empty;
  });

  it('removes visible evidence when access ends', async () => {
    const view = await mount();
    expect(words(view)).to.include('Sample model');
    cache.dispose();
    await view.updateComplete;
    expect(review(view)).to.equal(null);
  });

  it('discards a late reply when the viewer changes', async () => {
    let finish!: (value: Response) => void;
    usage = () => new Promise((resolve) => (finish = resolve));
    const view = await mountList();
    await waitUntil(
      () => typeof finish === 'function',
      'usage summary requested'
    );
    expect(review(view)?.getAttribute('aria-busy')).to.equal('true');
    setConsoleSession(null);
    await finishLateRead(view, finish, summary);
    expect(view.shadowRoot!.textContent).not.to.include('Sample model');
    expect(review(view)).to.equal(null);
    expect(reads).to.have.length(1);
  });

  it('drops a late dismissal list when the filtered view has changed', async () => {
    let finish!: (value: Response) => void;
    dismissed = () => new Promise((resolve) => (finish = resolve));
    const view = await mountList();
    await waitUntil(
      () => typeof finish === 'function',
      'shared dismissals requested'
    );
    expect(reads).to.have.length(2);
    expect(review(view)?.getAttribute('aria-busy')).to.equal('true');
    view.location = { pathname: '/console/inbox', search: '?range=7d' };
    await view.updateComplete;
    await finishLateRead(view, finish, { items: [], total: 0 });
    expect(review(view)).to.equal(null);
    expect(reads).to.have.length(2);
  });

  it('keeps withheld costs, invalid windows and larger populations out of the question', async () => {
    for (const patch of [
      { estimated_cost: null },
      { usage_by_model: [{ ...group, estimated_cost: null }] },
      { period_start: summary.period_end },
      {
        total_requests: 84,
        usage_by_model: Array.from({ length: 21 }, () => group),
      },
    ]) {
      usage = () => json({ ...summary, ...patch });
      const view = await mount();
      expect(words(view)).to.include('Could not check');
      expect(words(view)).not.to.include('Sample model');
      view.remove();
    }
  });

  it('retains the bounded groups and their qualifying counts in a single review', async () => {
    const groups = Array.from({ length: 20 }, (_, i) => ({
      ...group,
      model_alias: 'Sample ' + i,
      zero_priced_request_count: 1,
    }));
    usage = () =>
      json({ ...summary, total_requests: 84, usage_by_model: groups });
    const view = await mount();
    expect(words(view)).to.include('20 requests recorded $0');
    expect(words(view)).to.include('Partial');
    expect(review(view)!.querySelectorAll('li')).to.have.length(20);
    expect(review(view)!.querySelectorAll('details li')).to.have.length(17);
    expect(reads).to.have.length(2);
  });

  it('withholds unchecked counts and refuses partial or failed dismissal reads', async () => {
    usage = () =>
      json({
        ...summary,
        usage_by_model: [{ ...group, zero_priced_request_count: null }],
      });
    const unchecked = await mount();
    expect(words(unchecked)).to.include('Could not check');
    unchecked.remove();
    usage = () => json(summary);
    for (const reply of [json({ items: [], total: 1 }), json({}, 503)]) {
      dismissed = () => reply;
      const view = await mount();
      expect(words(view)).to.include('Could not check');
      expect(review(view)!.querySelector('a')).to.equal(null);
      expect(words(view)).not.to.include('Sample model');
      view.remove();
    }
  });

  it('never exposes evidence on a denied or failed summary', async () => {
    usage = () => json({}, 403);
    const denied = await mount();
    expect(review(denied)).to.equal(null);
    denied.remove();
    usage = () => json({}, 500);
    const failed = await mount();
    expect(words(failed)).to.include('Could not check');
    expect(words(failed)).not.to.include('Sample model');
  });
});
