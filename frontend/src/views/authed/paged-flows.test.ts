import { skipTime } from '../../test-helpers/skip-time';
import { applyRun, runEvent } from './paged-flows';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../../utils/console-preferences';
import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import {
  resetInputModalityForTests,
  trackInputModality,
} from '../../utils/input-modality';
import { setConsoleSession } from '../../console-session';
import { flowListSession, backToFlows } from './flows-route';
import { Router } from '../../router';
import { invalidateApiCaches } from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { consoleRouteLoaders } from '../../components/console-route-loaders';
import type { ConsoleWindowedList } from '../../components/console-windowed-list';
import type { ConsoleRouteSkeleton } from '../../components/console-route-skeleton';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import type { FlowsView } from './flows-view';
import './flows-view';

const flow = (i: number) => ({
  id: 'flow-' + i,
  name: 'Review ' + i,
  is_enabled: true,
  trigger_event_source: 'webhook',
  execution_stats: { total_execs: i },
  prompt: 'not a list field',
});
function response(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'X-Total-Count': '500', 'Content-Type': 'application/json' },
  });
}
const list = (view: FlowsView): ConsoleWindowedList | null =>
  view.shadowRoot!.querySelector('flow-windowed-list');
const shape = (view: FlowsView): ConsoleRouteSkeleton =>
  view.shadowRoot!.querySelector('console-route-skeleton')!;
const mount = (
  cache: ConsoleReadCache,
  permissions: string[] | null = null
): Promise<FlowsView> =>
  fixture<FlowsView>(
    html`<flows-view
      .consoleSession=${{ enabled: true, cache, permissions, transitioned: true }}
    ></flows-view>`
  );

describe('Flows shared list behind the personal switch', () => {
  let originalUrl: string;
  let cache: ConsoleReadCache;
  let fetchStub: sinon.SinonStub;
  let page: () => Promise<Response>;
  let write: () => Promise<Response>;
  let load: sinon.SinonStub;

  beforeEach(async () => {
    originalUrl = location.href;
    await loadShoelaceTokens();
    localStorage.setItem('accessToken', 'test-only');
    // These cases read the flat table of a large account, as a person who
    // chose it sees it. The default for one who never chose is tested apart.
    localStorage.setItem('preloop.console.flows.group', 'none');
    cache = new ConsoleReadCache({
      person: 'operator',
      effectivePerson: 'member',
      scope: 'own',
      account: 'one',
      accessRevision: '1',
    });
    page = async () => response(Array.from({ length: 50 }, (_, i) => flow(i)));
    write = async () => response({ is_enabled: false });
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    load = sinon.stub(consoleRouteLoaders, 'flow-view').resolves();
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      if (init?.method === 'PUT') return write();
      if (url.pathname.endsWith('/presets/summary'))
        return response([
          {
            id: 'sample',
            name: 'Review changes',
            description: 'Review pull requests',
          },
        ]);
      if (!url.pathname.endsWith('/flows/summary')) return response([]);
      if (url.searchParams.get('limit') === '0') return response([]);
      if (url.searchParams.get('limit') === '1') return response([flow(0)]);
      return page();
    });
  });
  afterEach(() => {
    resetConsolePreferencesForTest();
    history.replaceState(null, '', originalUrl);
    setConsoleSession(null);
    sinon.restore();
    cache.dispose();
    localStorage.clear();
    invalidateApiCaches();
  });

  it('names the browser tab Flows and keeps it through grouping, filters and failures', async () => {
    history.replaceState(null, '', '/console/flows');
    document.title = 'Inbox';
    const view = await mount(cache);
    await waitUntil(() => !!list(view));
    await nextFrame();
    expect(document.title).to.match(/^Flows\b/);
    const internals = view as unknown as {
      setGrouping(value: string): void;
      filters: Record<string, unknown>;
    };
    internals.setGrouping('state');
    await view.updateComplete;
    await nextFrame();
    expect(document.title).to.match(/^Flows\b/);
    internals.setGrouping('');
    internals.filters = { ...internals.filters, search: 'review' };
    await view.updateComplete;
    expect(document.title).to.match(/^Flows\b/);
    // Away and back: another page names the tab, a late Flows render does not
    // take it back, and returning to Flows names it again.
    view.remove();
    history.replaceState(null, '', '/console/inbox');
    document.title = 'Inbox';
    view.requestUpdate();
    await nextFrame();
    expect(document.title).to.equal('Inbox');
    history.replaceState(null, '', '/console/flows');
    page = async () => response({}, 503);
    const failed = await mount(cache);
    await nextFrame();
    await failed.updateComplete;
    expect(document.title).to.match(/^Flows\b/);
  });

  it('retires usage sorting and columns on a cost permission change', async () => {
    setConsoleSession({
      enabled: true,
      cache,
      permissions: ['view_flows', 'view_cost'],
    });
    const view = await fixture<FlowsView>(html`<flows-view></flows-view>`);
    await waitUntil(() => !!list(view));
    view.table.setSorting([
      { id: 'cost', desc: true },
      { id: 'runs', desc: true },
    ]);
    await view.updateComplete;
    expect(view.table.headers.map((h) => h.column.id)).to.include('cost');
    const restricted = new ConsoleReadCache({
      ...cache.scope,
      accessRevision: '2',
    });
    fetchStub.resetHistory();
    setConsoleSession({
      enabled: true,
      cache: restricted,
      permissions: ['view_flows'],
    });
    view.requestUpdate();
    await view.updateComplete;
    await waitUntil(() => fetchStub.called);
    const permitted = view.table.pickerColumns.map((column) => column.id);
    expect(permitted).to.include('runs');
    expect(permitted).not.to.include('cost');
    expect(permitted).not.to.include('tokens');
    expect(
      view.shadowRoot!.querySelector(
        'option[value*="cost"],option[value*="tokens"]'
      )
    ).to.equal(null);
    const sorts = fetchStub
      .getCalls()
      .flatMap((c) =>
        new URL(String(c.args[0]), location.origin).searchParams.getAll('sort')
      );
    expect(sorts).to.include('-runs');
    expect(sorts.join(',')).not.to.match(/cost|tokens/);
  });

  it('recovers only the refused usage sort and keeps the remaining order', async () => {
    history.replaceState(
      null,
      '',
      '/console/flows?sort=-cost,tokens,-runs&keep=1#row'
    );
    page = async () => {
      page = async () =>
        response([
          {
            ...flow(1),
            execution_stats: {
              since: '2026-01-01',
              runs: 5,
              cost: null,
              token_usage: null,
            },
          },
        ]);
      return response({ detail: 'Cost access required' }, 403);
    };
    const view = await mount(cache, ['view_flows', 'view_cost']);
    await waitUntil(() => cache.disposed || view.rows.length > 0);
    expect(cache.disposed).to.equal(false);
    expect(view.rows[0]).to.include({ runs: 5, cost: null, tokenUsage: null });
    const columns = view.table.pickerColumns.map((column) => column.id);
    expect(columns).not.to.include('tokens');
    expect(columns).not.to.include('cost');
    const sorts = fetchStub
      .getCalls()
      .map((c) => new URL(String(c.args[0]), location.origin))
      .filter((url) => url.pathname.endsWith('/flows/summary'))
      .map((url) => url.searchParams.getAll('sort'));
    expect(sorts).to.deep.equal([['-cost', 'tokens', '-runs'], ['-runs']]);
    expect(location.search).to.contain('keep=1');
    expect(location.search).not.to.match(/tokens|cost/);
    expect(location.hash).to.equal('#row');
    page = async () => response({}, 403);
    await view.refreshExecutions();
    await waitUntil(() => cache.disposed);
  });

  it('keeps restricted usage out of the paged row source', async () => {
    page = async () =>
      response([
        {
          ...flow(1),
          execution_stats: {
            since: '2026-01-01',
            runs: 5,
            cost: 9,
            token_usage: { total_tokens: 70 },
          },
        },
      ]);
    const view = await mount(cache, ['view_flows']);
    await waitUntil(() => view.rows.length > 0);
    const stats = view.rows[0].source.execution_stats;
    expect(stats?.runs).to.equal(5);
    expect(stats?.cost).to.not.exist;
    expect(stats?.token_usage).to.not.exist;
  });

  it('reads status, type and range from the address and writes them back', async () => {
    history.replaceState(
      null,
      '',
      '/console/flows?status=paused,bogus&range=7d&keep=1#row-3'
    );
    const view = await mount(cache);
    const state = view as unknown as {
      filters: { statuses: string[]; presets: string[] };
      range: string;
    };
    await waitUntil(() =>
      fetchStub
        .getCalls()
        .some((call) => String(call.args[0]).includes('/flows/summary'))
    );
    expect(state.filters.statuses).to.deep.equal(['paused']);
    expect(state.range).to.equal('week');
    const summary = fetchStub
      .getCalls()
      .map((call) => new URL(String(call.args[0]), location.origin))
      .find((url) => url.pathname.endsWith('/flows/summary'))!;
    expect(summary.searchParams.getAll('status').join(',')).to.contain(
      'paused'
    );
    // The unknown value leaves the address; others and the anchor stay.
    await view.updateComplete;
    const first = new URLSearchParams(location.search);
    expect(first.get('status')).to.equal('paused');
    expect(first.get('range')).to.equal('7d');
    expect(first.get('keep')).to.equal('1');
    expect(location.hash).to.equal('#row-3');

    state.filters = { ...state.filters, statuses: ['failing', 'draft'] };
    state.range = 'month';
    await view.updateComplete;
    const params = new URLSearchParams(location.search);
    expect(params.get('status')).to.equal('failing,draft');
    expect(params.has('range')).to.equal(false);
    expect(params.get('keep')).to.equal('1');
    expect(location.hash).to.equal('#row-3');

    state.filters = { ...state.filters, statuses: [], presets: ['custom'] };
    await view.updateComplete;
    const last = new URLSearchParams(location.search);
    expect([...last.keys()].sort()).to.deep.equal(['keep', 'type']);
    expect(last.get('type')).to.equal('custom');
  });

  it('keeps a pinned sort and view when reloading the canonical filter address', async () => {
    setNewConsoleForTest(true);
    history.replaceState(
      null,
      '',
      '/console/flows?group=none&view=cards&sort=-runs,flow&range=week&preset=custom#saved'
    );
    const first = await mount(cache);
    await first.updateComplete;
    const canonical = new URL(location.href);
    expect(canonical.searchParams.get('range')).to.equal('7d');
    expect(canonical.searchParams.get('type')).to.equal('custom');
    expect(canonical.searchParams.has('preset')).to.be.false;
    expect(canonical.hash).to.equal('#saved');
    first.remove();
    const view = await mount(cache);
    const state = view as unknown as {
      currentView: string;
      query: { sort: string[] };
      filters: { presets: string[] };
      groupBy: string;
    };
    expect(state.currentView).to.equal('cards');
    expect(state.query.sort).to.deep.equal(['-runs', 'flow']);
    expect(state.groupBy).to.equal('');
    expect(state.filters.presets).to.deep.equal(['custom']);
    state.filters = { ...state.filters, presets: [] };
    await view.updateComplete;
    expect(new URL(location.href).searchParams.has('type')).to.be.false;
  });

  it('distinguishes an empty account from a list still loading', async () => {
    page = async () => response([]);
    const view = await mount(cache);
    await waitUntil(
      () => view.shadowRoot!.querySelector('h2')?.textContent === 'No flows yet'
    );
    expect(list(view)).to.equal(null);
    expect(view.shadowRoot!.textContent).to.contain(
      'Flows run agents when an event happens.'
    );
  });

  it('opens Pause without selecting a target or sending a write', async () => {
    page = async () =>
      response([{ ...flow(0), trigger_event_source: 'manual' }]);
    const view = await mount(cache, ['view_flows', 'edit_flows']);
    await waitUntil(() => !!list(view)?.rows.length);
    const request = new AbortController();
    await view.openConsoleForm({ id: 'flow.pause', signal: request.signal });
    const dialog = view.shadowRoot!.querySelector('sl-dialog')!;
    await waitUntil(() => dialog.querySelector('sl-option'));
    expect(dialog.querySelector('sl-option')!.textContent).to.contain('Manual');
    expect(dialog.open).to.be.true;
    expect(dialog.querySelector('sl-select')!.value).to.equal('');
    expect(
      dialog
        .querySelector('sl-button[variant=primary]')!
        .hasAttribute('disabled')
    ).to.be.true;
    expect(fetchStub.getCalls().some((c) => c.args[1]?.method === 'PUT')).to.be
      .false;
    request.abort();
    await view.updateComplete;
    expect(dialog.isConnected).to.be.false;
  });

  it('keeps the keyboard ring when the Flows list replaces its loading title', async () => {
    trackInputModality();
    try {
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter' }));
      const view = await mount(cache);
      const root = shape(view).shadowRoot!;
      await waitUntil(() => root.activeElement?.localName === 'h1');
      expect(getComputedStyle(root.activeElement!).outlineStyle).to.equal(
        'solid'
      );
    } finally {
      resetInputModalityForTests();
    }
  });

  for (const width of [360, 390, 820, 1280, 1440]) {
    it(`reserves the final slots on a delayed read at ${width}px`, async () => {
      await setViewport({ width, height: 800 });
      // The list and the preset filter load independently. Exercise the order
      // where rows paint first and the page status still tracks the presets.
      let finishPresets!: (value: Response) => void;
      const presets = new Promise<Response>((resolve) => {
        finishPresets = resolve;
      });
      fetchStub
        .withArgs(sinon.match(/\/flows\/presets\/summary$/))
        .returns(presets);
      let finish!: (value: Response) => void;
      page = () =>
        new Promise((resolve) => {
          finish = resolve;
        });
      const view = await mount(cache);
      await nextFrame();
      const root = shape(view).shadowRoot!;
      const placeholders = list(view)!.shadowRoot!;
      const box = (element: Element): number[] => {
        const { x, y, width, height } = element.getBoundingClientRect();
        return [x, y, width, height];
      };
      const geometry = (body: ShadowRoot): number[][] => [
        ...['h1', 'nav'].map((selector) => box(root.querySelector(selector)!)),
        // The words replace a placeholder of about their width.
        box(root.querySelector('.count')!).filter((_, i) => i % 2),
        ...['tr.data', 'tr.data:nth-child(2)', 'td.name', 'td.action'].map(
          (selector) => box(body.querySelector(selector)!)
        ),
      ];
      const initial = geometry(placeholders);
      expect(root.querySelector('nav')!.querySelectorAll('a')).to.have.length(
        4
      );
      // The rows bring the total with them, so nothing else asks for it.
      expect(root.querySelector('.count[data-skeleton-count]')).to.exist;
      expect(root.querySelector('sl-spinner')).to.equal(null);
      expect(placeholders.querySelector('[data-skeleton-row]')).to.exist;
      const reads = fetchStub.args.map(
        (args) => new URL(args[0], location.origin)
      );
      expect(
        reads.some(
          (url) =>
            url.pathname.endsWith('/flows') &&
            url.searchParams.get('limit') === '0'
        )
      ).to.equal(false);
      const summary = reads.find(
        (url) => url.pathname === '/api/v1/flows/summary'
      )!;
      expect(summary.searchParams.get('skip')).to.equal('0');
      expect(summary.searchParams.get('limit')).to.equal('50');
      expect(summary.searchParams.get('sort')).to.equal('-last_run');
      expect(summary.searchParams.get('stats_since')).to.be.a('string');
      const heading = root.querySelector('h1')!;
      expect(root.activeElement).to.equal(heading);
      expect(getComputedStyle(heading).outlineStyle).to.equal('none');
      finish(response(Array.from({ length: 50 }, (_, i) => flow(i))));
      await waitUntil(() => !!list(view)?.shadowRoot?.querySelector('tbody a'));
      await nextFrame();
      expect(geometry(list(view)!.shadowRoot!)).to.deep.equal(initial);
      expect(root.querySelector('.count')!.textContent).to.contain('500');
      expect(shape(view).busy).to.be.false;
      const status = view.shadowRoot!.querySelector('[data-console-status]')!;
      expect(status.textContent).to.equal('Loading updates.');
      finishPresets(response([]));
      await waitUntil(() => status.textContent !== 'Loading updates.');
      expect(status.textContent).to.equal('Page ready.');
      expect(
        JSON.stringify(
          cache.peek({
            resource: 'flows',
            sort: '-last_run',
            range: 'month',
            filters: { query: '', presets: [], statuses: [] },
          })?.value
        )
      ).not.to.include('not a list field');
    });
  }

  for (const width of [390, 1440]) {
    it(`anchors the open actions menu to its row at ${width}px`, async () => {
      await setViewport({ width, height: 900 });
      const view = await mount(cache);
      await waitUntil(() => !!list(view)?.rows.length);
      const root = list(view)!.shadowRoot!;
      const trigger = root.querySelector<HTMLButtonElement>('.action button')!;
      const menu = root.querySelector('sl-menu')!;
      const opened = new Promise((resolve) =>
        trigger
          .closest('sl-dropdown')!
          .addEventListener('sl-after-show', resolve, { once: true })
      );
      trigger.click();
      await opened;
      const button = trigger.getBoundingClientRect();
      const panel = menu.getBoundingClientRect();
      expect(panel.right).to.be.closeTo(button.right, 1);
      expect(
        Math.min(
          Math.abs(panel.top - button.bottom),
          Math.abs(button.top - panel.bottom)
        )
      ).to.be.closeTo(8, 1);
    });
  }

  it('warms only the detail module on focus or hover and makes a paused row pending before restoring a refusal', async () => {
    const view = await mount(cache);
    await waitUntil(() => !!list(view)?.rows.length);
    const root = list(view)!.shadowRoot!;
    const link = root.querySelector<HTMLAnchorElement>('.name a')!;
    link.dispatchEvent(new PointerEvent('pointerenter'));
    link.dispatchEvent(new PointerEvent('pointerdown'));
    expect(link.classList.contains('pending')).to.be.true;
    link.dispatchEvent(new PointerEvent('pointercancel'));
    expect(link.classList.contains('pending')).to.be.false;
    link.focus();
    await nextFrame();
    expect(load.calledOnce).to.be.true;
    // Module only: no per-row data read.
    expect(fetchStub.args.some((args) => String(args[0]).includes('limit=1')))
      .to.be.false;
    expect(fetchStub.args.some((args) => args[1]?.method === 'PUT')).to.be
      .false;
    let finish!: (value: Response) => void;
    write = () =>
      new Promise((resolve) => {
        finish = resolve;
      });
    root.querySelector<HTMLButtonElement>('.action button')!.click();
    await nextFrame();
    const button = root.querySelector<HTMLButtonElement>('.action button')!;
    const pause = root.querySelector<HTMLElement>('sl-menu-item[value=pause]')!;
    pause.click();
    pause.click();
    await nextFrame();
    expect(root.querySelector('.data')!.textContent).to.include('Pausing');
    expect(pause.hasAttribute('disabled')).to.equal(true);
    expect(
      fetchStub.args.filter((args) => args[1]?.method === 'PUT')
    ).to.have.length(1);
    finish(response({ detail: 'This flow changed.' }, 422));
    await waitUntil(() => !!view.shadowRoot!.querySelector('[role=alert]'));
    expect(root.activeElement).to.equal(button);
    expect(root.querySelector('.data')!.textContent).to.include('Enabled');
    expect(view.shadowRoot!.textContent).to.include('This flow changed.');
  });

  it('renews the account total behind a filter, seldom for live activity', async () => {
    history.replaceState(null, '', '/console/flows?status=paused');
    const totals = () =>
      fetchStub.args.filter(([url]) => /\/flows\?limit=0$/.test(String(url)))
        .length;
    const el = await mount(cache);
    await waitUntil(() => list(el)?.rows.length && totals() === 1);
    const { pager } = el['paged']!;
    await waitUntil(() => pager.countConfirmed);
    await pager.revalidate();
    expect(totals()).to.equal(1);
    skipTime(5 * 60_000);
    await pager.revalidate();
    await waitUntil(() => totals() === 2);
    // A change made here, such as a delete, moves the total at once.
    el['paged']!.invalidate();
    await waitUntil(() => totals() === 3);
  });

  it('gives a page and its count one cutoff, renewed by a later refresh', async () => {
    history.replaceState(null, '', '/console/flows?status=paused');
    const real = Date.now.bind(Date);
    let ahead = 0;
    // No two reads of the clock agree.
    sinon.stub(Date, 'now').callsFake(() => real() + ++ahead);
    const cutoffs = () =>
      fetchStub.args
        .map(([url]) => new URL(String(url), location.origin))
        .filter((url) => url.pathname === '/api/v1/flows/summary')
        .map((url) => url.searchParams.get('stats_since'));
    const el = await mount(cache);
    // The names, the full page and the count.
    await waitUntil(() => list(el)?.rows.length && cutoffs().length === 3);
    expect(new Set(cutoffs())).to.have.length(1);
    ahead += 60_000;
    el['paged']!.invalidate();
    await waitUntil(() => cutoffs().length === 5);
    expect(new Set(cutoffs().slice(3))).to.have.length(1);
    expect(cutoffs()[3]).not.to.equal(cutoffs()[0]);
  });

  it('uses the receipt, invalidates Home and revalidates the visible list', async () => {
    await cache.read({ resource: 'home' }, async () => 1).refresh;
    const view = await mount(cache);
    await waitUntil(() => !!list(view)?.rows.length);
    const root = list(view)!.shadowRoot!;
    root.querySelector<HTMLButtonElement>('.action button')!.click();
    await nextFrame();
    page = async () => response([{ ...flow(0), is_enabled: false }]);
    root.querySelector<HTMLElement>('sl-menu-item[value=pause]')!.click();
    await waitUntil(() => !!root.querySelector('sl-menu-item[value=resume]'));
    expect(cache.peek({ resource: 'home' })).to.equal(undefined);
    expect(
      fetchStub.args.filter(
        ([url]) =>
          url.includes('limit=50') && !url.includes('include_usage=false')
      )
    ).to.have.length(2);
  });

  it('shows a cached hit during refresh, reports its age on transient failure and purges the mounted view on logout', async () => {
    const first = await mount(cache);
    await waitUntil(() => !!list(first)?.rows.length);
    first.remove();
    let finish!: (value: Response) => void;
    page = () =>
      new Promise((resolve) => {
        finish = resolve;
      });
    const back = await mount(cache);
    expect(list(back)?.rows[0].name).to.equal('Review 0');
    expect(shape(back).busy).to.be.false;
    finish(response({}, 503));
    await waitUntil(() => !!back.shadowRoot!.querySelector('[role=alert]'));
    expect(back.shadowRoot!.textContent).to.include('Showing results saved');
    expect(list(back)?.rows[0].id).to.equal('flow-0');
    // Sign-out (not a token refresh) drops the list and its access.
    invalidateApiCaches();
    window.dispatchEvent(new CustomEvent('auth-change'));
    await nextFrame();
    expect(list(back)).to.equal(null);
    expect(back.shadowRoot!.textContent).to.include(
      'Access to flows is unavailable'
    );
  });

  it('returns to a pointer-opened row when focus was still on the heading', async () => {
    const session = { enabled: true, cache, permissions: null };
    setConsoleSession(session);
    const first = await mount(cache);
    await waitUntil(() => !!list(first)?.rows.length);
    const link = list(first)!.shadowRoot!.querySelector<HTMLAnchorElement>(
      '[data-id="flow-2"] .name a'
    )!;
    link.addEventListener('click', (event) => event.preventDefault());
    link.click();
    first.remove();
    const state = history.state;
    const goBack = sinon.stub(history, 'back');
    history.replaceState({ preloopInAppDepth: 1 }, '');
    backToFlows(new MouseEvent('click', { ctrlKey: true }), 'flow-2');
    backToFlows(new MouseEvent('click'), 'another');
    expect(goBack.called).to.equal(false);
    backToFlows(new MouseEvent('click'), 'flow-2');
    expect(goBack.calledOnce).to.equal(true);
    history.replaceState(state, '');
    const back = await fixture<FlowsView>(
      html`<flows-view .consoleSession=${flowListSession()}></flows-view>`
    );
    await waitUntil(() =>
      list(back)?.shadowRoot?.activeElement?.textContent?.includes('Review 2')
    );
  });

  it('restores the outer phone scroll as well as the table on Back', async () => {
    await setViewport({ width: 390, height: 844 });
    history.replaceState(null, '', '/console/flows');
    const mountPage = () =>
      fixture<HTMLElement>(html`
        <main style="height: 450px; overflow-y: auto">
          <flows-view
            .consoleSession=${{ enabled: true, cache, permissions: null, transitioned: true }}
          ></flows-view>
        </main>
      `);
    const main = await mountPage();
    const first = main.querySelector<FlowsView>('flows-view')!;
    await waitUntil(() => !!list(first)?.rows.length);
    const link = list(first)!.shadowRoot!.querySelector<HTMLAnchorElement>(
      '[data-id="flow-2"] .name a'
    )!;
    link.addEventListener('click', (event) => event.preventDefault());
    main.scrollTop = 191;
    expect(main.scrollTop).to.equal(191);
    link.click();
    main.remove();
    const back = await mountPage();
    const restored = back.querySelector<FlowsView>('flows-view')!;
    await waitUntil(() =>
      list(restored)?.shadowRoot?.activeElement?.textContent?.includes(
        'Review 2'
      )
    );
    await nextFrame();
    expect(back.scrollTop).to.equal(191);
  });

  it('restores a scrolled and focused row after the old leaf disconnects', async () => {
    await setViewport({ width: 390, height: 800 });
    const first = await mount(cache);
    await waitUntil(() => !!list(first)?.rows.length);
    const previous = list(first)!;
    await nextFrame();
    await nextFrame();
    const body = previous.shadowRoot!.querySelector('tbody')!;
    body.scrollTop = 1500;
    await waitUntil(() => !!body.querySelector('[data-id="flow-20"]'));
    body
      .querySelector<HTMLAnchorElement>('[data-id="flow-20"] a')!
      .focus({ preventScroll: true });
    await nextFrame();
    const anchor = previous.anchor()!;
    expect(anchor.id).not.to.equal('flow-0');
    first.remove();
    const back = await fixture<FlowsView>(
      html`<flows-view
        .consoleSession=${{ enabled: true, cache, permissions: null, back: true, transitioned: true }}
      ></flows-view>`
    );
    await nextFrame();
    await nextFrame();
    await nextFrame();
    expect(list(back)?.anchor()?.id).to.equal(anchor.id);
    expect(list(back)?.shadowRoot?.activeElement?.textContent).to.contain(
      'Review 20'
    );
  });

  it('returns focus to the row on Back when the leaf connects before the Back mark', async () => {
    history.replaceState(null, '', '/console/flows');
    const first = await mount(cache);
    await waitUntil(() => !!list(first)?.rows.length);
    const entry = history.state;
    const previous = list(first)!;
    await nextFrame();
    previous
      .shadowRoot!.querySelector<HTMLAnchorElement>('[data-id="flow-4"] a')!
      .focus();
    await nextFrame();
    first.remove();
    // Open a flow, then Back: the same history entry returns, while the
    // shell has not marked the traversal yet when the leaf connects.
    history.pushState(null, '', '/console/flows/flow-4');
    history.replaceState(entry, '', '/console/flows');
    const back = await mount(cache);
    await waitUntil(
      () =>
        list(back)
          ?.shadowRoot?.activeElement?.closest('[data-id]')
          ?.getAttribute('data-id') === 'flow-4',
      'focus returns to the opened row',
      { timeout: 3000 }
    );
    // A new visit to the list from the sidebar starts at the heading.
    back.remove();
    history.pushState(null, '', '/console/flows');
    const fresh = await mount(cache);
    await waitUntil(() => !!list(fresh)?.rows.length);
    await nextFrame();
    expect(list(fresh)?.shadowRoot?.activeElement ?? null).to.equal(null);
  });

  it('never restores an earlier permitted page after a 403 refresh', async () => {
    const first = await mount(cache);
    await waitUntil(() => !!list(first)?.rows.length);
    first.remove();
    page = async () => response({}, 403);
    const back = await mount(cache);
    await waitUntil(() => cache.disposed);
    await nextFrame();
    expect(list(back)).to.equal(null);
    const denied = await mount(cache);
    expect(denied.shadowRoot!.textContent).to.include(
      'Access to flows is unavailable'
    );
  });

  it('replaces the list in both directions in the mounted leaf, including a late legacy reply', async () => {
    setConsoleSession({ enabled: true, cache, permissions: null });
    const view = await fixture<FlowsView>(html`<flows-view></flows-view>`);
    await waitUntil(() => !!list(view)?.rows.length);
    let resolve!: (value: Response) => void;
    page = () =>
      new Promise((r) => {
        resolve = r;
      });
    setConsoleSession({ enabled: false, cache, permissions: null });
    view.requestUpdate();
    await waitUntil(() => !!resolve);
    expect(view.shadowRoot!.querySelector('view-header')).to.exist;
    expect(list(view)).to.be.null;
    page = async () => response([flow(11)]);
    setConsoleSession({ enabled: true, cache, permissions: null });
    view.requestUpdate();
    await waitUntil(() => list(view)?.rows[0]?.id === 'flow-11');
    resolve(response([flow(99)]));
    await nextFrame();
    expect(list(view)!.rows[0].id).to.equal('flow-11');
    expect(view.shadowRoot!.querySelector('view-header')).to.be.null;
  });

  it('offers presets, actions, card layout, keyboard selection and the last run at phone width', async () => {
    await setViewport({ width: 390, height: 844 });
    const go = sinon.stub(Router, 'go');
    page = async () =>
      response(
        Array.from({ length: 5 }, (_, i) => ({
          ...flow(i),
          ci_only: i === 0,
          is_enabled: i !== 1,
          execution_stats: {
            total_execs: 5,
            since: '2026-01-01',
            runs: 3,
            failed: 1,
            last_run: {
              id: 'run-1',
              status: 'FAILED',
              start_time: '2026-02-01T00:00:00Z',
            },
          },
        }))
      );
    const view = await mount(cache);
    await waitUntil(() => !!list(view)?.rows.length);
    const root = list(view)!.shadowRoot!;
    const rows = [...root.querySelectorAll<HTMLElement>('tr.data')];
    expect(
      rows[0].querySelector<HTMLAnchorElement>('.last a')!.href
    ).to.contain('run-1');
    expect(
      rows[0].querySelector<HTMLElement>('.last')!.offsetWidth
    ).to.be.greaterThan(44);
    expect(rows[0].querySelector('.last')!.textContent).to.contain('Failed');
    expect(
      rows[0].querySelector('[value=run-now]')!.hasAttribute('disabled')
    ).to.equal(true);
    expect(rows[1].querySelector('[value=resume]')).to.exist;
    rows[0].focus();
    const key = (row: HTMLElement, key: string, shiftKey = false) =>
      row.dispatchEvent(
        new KeyboardEvent('keydown', {
          key,
          shiftKey,
          bubbles: true,
          composed: true,
        })
      );
    key(rows[0], 'ArrowDown');
    await nextFrame();
    expect(root.activeElement).to.equal(rows[1]);
    key(rows[1], ' ');
    key(rows[3], 'x', true);
    expect(view.selection.count).to.equal(3);
    key(rows[3], 'Escape');
    expect(view.selection.count).to.equal(0);
    await nextFrame();
    view
      .shadowRoot!.querySelector<HTMLElement>(
        '.page-links sl-menu-item[value="presets"]'
      )!
      .click();
    await waitUntil(
      () =>
        !!view.shadowRoot!.querySelector('.preset-dialog .flow-card sl-button')
    );
    view
      .shadowRoot!.querySelector<HTMLElement>(
        '.preset-dialog .flow-card sl-button'
      )!
      .click();
    expect(go.calledWith('/console/flows/new?preset_id=sample')).to.equal(true);
  });

  for (const width of [390, 1440])
    it(`keeps two header actions and puts Flow settings under More at ${width}`, async () => {
      await setViewport({ width, height: width === 390 ? 844 : 900 });
      const view = await mount(cache);
      await waitUntil(() => !!list(view)?.rows.length);
      const actions = view.shadowRoot!.querySelector('.page-actions')!;
      const visible = [...actions.querySelectorAll('sl-button')].map((b) =>
        b.textContent!.trim()
      );
      // The design's header: Set up review and the primary New flow only.
      expect(visible).to.deep.equal(['Set up review']);
      expect(actions.querySelector('sl-dropdown')).to.equal(null);
      const skeleton = view.shadowRoot!.querySelector<ConsoleRouteSkeleton>(
        'console-route-skeleton'
      )!;
      const primary = skeleton.shadowRoot!.querySelector('a.primary')!;
      expect(primary.textContent!.trim()).to.equal('New flow');
      const centres = [...actions.querySelectorAll('sl-button'), primary].map(
        (el) => {
          const box = el.getBoundingClientRect();
          return box.top + box.height / 2;
        }
      );
      for (const centre of centres) expect(centre).to.be.closeTo(centres[0], 2);
      // Flow settings, Presets and Runs stay one tap away, by the filters.
      const links = view.shadowRoot!.querySelector('.flow-tools .page-links')!;
      expect(links.querySelector(':scope > sl-button')).to.equal(null);
      const settings = [...links.querySelectorAll('sl-menu-item')].find((i) =>
        i.textContent!.includes('Flow settings')
      )!;
      // The old address stays until the address change of phase 4.
      expect(settings.getAttribute('value')).to.equal(
        '/console/settings/flows'
      );
      const trigger = links.querySelector<HTMLElement>(
        'sl-dropdown > sl-button[slot="trigger"]'
      )!;
      expect(trigger.textContent!.trim()).to.equal('More');
      const items = [...links.querySelectorAll('sl-menu-item')].map((i) =>
        i.textContent!.trim()
      );
      expect(items).to.have.members(['Presets', 'Runs', 'Flow settings']);
      if (width === 1440) {
        // Search, filters, the view switch, More and the count: one row.
        view.style.width = '1144px';
        await waitUntil(() => view['paneWidth'] >= 920);
        await view.updateComplete;
        await nextFrame();
        const bar = view.shadowRoot!.querySelector('list-toolbar')!;
        const count = skeleton.shadowRoot!.querySelector('.count')!;
        const middles = [bar, trigger, count].map((e) => {
          const box = e.getBoundingClientRect();
          return box.top + box.height / 2;
        });
        for (const y of middles) expect(y).to.be.closeTo(middles[0], 3);
        view.style.width = '';
      }
      if (width === 390) {
        // A phone keeps them with the filters, behind one button.
        expect(trigger.checkVisibility()).to.be.false;
        view['filterPanel'] = true;
        await view.updateComplete;
        expect(trigger.checkVisibility()).to.be.true;
      }
      // Presets opens over the page and Escape returns to More.
      trigger.click();
      await nextFrame();
      links
        .querySelector<HTMLElement>('sl-menu-item[value="presets"]')!
        .click();
      await waitUntil(() => !!view.shadowRoot!.querySelector('.preset-dialog'));
      const dialog = view.shadowRoot!.querySelector<
        HTMLElement & { hide(): Promise<void> }
      >('.preset-dialog')!;
      await dialog.hide();
      await waitUntil(() => !view.shadowRoot!.querySelector('.preset-dialog'));
      await waitUntil(
        () =>
          view.shadowRoot!.activeElement === trigger ||
          trigger.matches(':focus-within'),
        'focus returns to More'
      );
      if (width === 390) {
        view['filterPanel'] = false;
        await view.updateComplete;
        // The first row starts close under the header, not two rows down.
        const first = list(view)!.getBoundingClientRect().top;
        expect(first).to.be.below(400);
      }
    });

  it('reads a long trigger and schedule whole in the table', async () => {
    await setViewport({ width: 1280, height: 900 });
    const events = ['pull_request_opened', 'pull_request_ready_for_review'];
    page = async () =>
      response([
        { ...flow(1), trigger_event_types: events },
        {
          ...flow(2),
          trigger_event_source: 'schedule',
          schedule_state: {
            active: true,
            description: 'At 06:30, Monday through Friday, in Europe/Lisbon',
          },
        },
      ]);
    const view = await mount(cache);
    await waitUntil(() => list(view)?.rows.length === 2);
    const cells = [
      ...list(view)!.shadowRoot!.querySelectorAll<HTMLElement>(
        'tr.data:not([aria-hidden]) td.trigger'
      ),
    ];
    expect(cells).to.have.length(2);
    for (const cell of cells) {
      expect(cell.scrollWidth).to.be.at.most(cell.clientWidth + 1);
      expect(cell.closest('tr')!.getBoundingClientRect().bottom).to.be.at.least(
        cell.getBoundingClientRect().bottom - 1
      );
      expect(getComputedStyle(cell).whiteSpace).to.equal('normal');
    }
    // Longer than its column, so it takes a second line.
    expect(cells[0].getBoundingClientRect().height).to.be.above(30);
  });

  it('keeps trigger, outcome and window totals visible in phone cards', async () => {
    await setViewport({ width: 390, height: 844 });
    page = async () =>
      response([
        {
          ...flow(1),
          execution_stats: {
            since: '2026-01-01',
            runs: 7,
            failed: 1,
            total_execs: 9,
            last_run: {
              id: 'run',
              status: 'FAILED',
              start_time: '2026-02-01T00:00:00Z',
            },
          },
        },
      ]);
    const view = await mount(cache);
    await waitUntil(() => !!list(view)?.rows.length);
    view
      .shadowRoot!.querySelector<HTMLElement>(
        'list-toolbar sl-button[aria-expanded]'
      )!
      .click();
    await nextFrame();
    view
      .shadowRoot!.querySelector<HTMLElement>('.extra-filters sl-button')!
      .click();
    await nextFrame();
    const root = list(view)!.shadowRoot!;
    expect(
      root.querySelector<HTMLElement>('.trigger')!.offsetWidth
    ).to.be.greaterThan(0);
    expect(root.querySelector('.last')!.textContent).to.contain('Failed');
    expect(root.querySelector('.summary')!.textContent).to.contain('Runs 7');
  });

  it('paginates by 50 and sends search, filters, range and sorting to the server', async () => {
    await setViewport({ width: 1440, height: 900 });
    const view = await mount(cache);
    await waitUntil(() => list(view)?.rows.length === 50);
    const body = list(view)!.shadowRoot!;
    page = async () =>
      response(Array.from({ length: 50 }, (_, i) => flow(50 + i)));
    body.querySelector<HTMLButtonElement>('.more')!.click();
    await waitUntil(() => list(view)?.rows.length === 100);
    expect(
      fetchStub.args.some(([url]) => String(url).includes('skip=50&limit=50'))
    ).to.be.true;
    expect(body.querySelectorAll('tr.data').length).to.be.lessThan(50);
    const reads = () =>
      fetchStub.args
        .map(([url]) => new URL(String(url), location.origin))
        .filter((url) => url.pathname === '/api/v1/flows/summary');
    const original = reads()[0].searchParams.get('stats_since');
    expect(reads()[1].searchParams.get('stats_since')).to.equal(original);
    const toolbar = view.shadowRoot!.querySelector('list-toolbar')!;
    let late!: (value: Response) => void;
    page = () =>
      new Promise((resolve) => {
        late = resolve;
      });
    const search = (value: string) =>
      toolbar.dispatchEvent(
        new CustomEvent('search-change', { detail: { value } })
      );
    search('earlier');
    await waitUntil(() => !!late);
    page = async () => response([flow(250)]);
    search('0250');
    await waitUntil(() => list(view)?.rows[0]?.id === 'flow-250');
    late(response([flow(12)]));
    await nextFrame();
    expect(list(view)?.rows[0]?.id).to.equal('flow-250');
    const setFilter = (selector: string, values: string[]) => {
      const control = view.shadowRoot!.querySelector<
        HTMLElement & { value: string[] }
      >(selector)!;
      control.value = values;
      control.dispatchEvent(new CustomEvent('sl-change'));
    };
    setFilter('.preset-filter', ['custom']);
    setFilter('.status-filter', ['paused', 'failing']);
    view
      .shadowRoot!.querySelector('time-range-select')!
      .dispatchEvent(
        new CustomEvent('range-change', { detail: { value: 'day' } })
      );
    view.table.setSorting([
      { id: 'tokens', desc: true },
      { id: 'flow', desc: false },
    ]);
    await waitUntil(() =>
      reads().some((url) => url.searchParams.get('sort') === '-tokens')
    );
    const filtered = reads().filter((url) => url.searchParams.has('status'));
    const count = filtered.find(
      (url) => url.searchParams.get('limit') === '0'
    )!;
    const summary = filtered.find(
      (url) => url.searchParams.get('limit') === '50'
    )!;
    for (const url of [summary, count]) {
      expect(url.searchParams.get('search')).to.equal('0250');
      expect(url.searchParams.getAll('type')).to.deep.equal(['custom']);
      expect(url.searchParams.getAll('status')).to.deep.equal([
        'paused',
        'failing',
      ]);
      expect(url.searchParams.get('stats_since')).to.equal(
        count.searchParams.get('stats_since')
      );
      expect(url.searchParams.get('stats_since')).not.to.equal(original);
    }
    expect(summary.searchParams.getAll('sort')).to.deep.equal([
      '-tokens',
      'flow',
    ]);
    expect(summary.searchParams.get('skip')).to.equal('0');
  });

  it('keeps checked ids on a sort and applies only allowed bulk actions, with column and density controls', async () => {
    await setViewport({ width: 1440, height: 900 });
    const view = await mount(cache, ['view_flows', 'edit_flows']);
    await waitUntil(() => list(view)?.rows.length === 50);
    const root = list(view)!.shadowRoot!;
    const picker = root.querySelector('column-picker')!;
    picker.dispatchEvent(
      new CustomEvent('column-toggle', {
        detail: { id: 'cost', visible: false },
      })
    );
    picker.dispatchEvent(
      new CustomEvent('density-change', { detail: { density: 'compact' } })
    );
    await nextFrame();
    expect(root.querySelector('[data-sort-key=cost]')).to.be.null;
    expect(list(view)!.hasAttribute('compact')).to.be.true;
    view.selection.toggle('flow-0');
    await nextFrame();
    const bar = view.shadowRoot!.querySelector('list-bulk-bar')!;
    const actions = () =>
      (bar as HTMLElement & { actions: Array<{ id: string }> }).actions.map(
        (a) => a.id
      );
    // The grouped bar's safe actions, whatever the row's state; the review
    // says which would change. Delete needs delete_flows and stays last.
    expect(actions()).to.deep.equal(['pause', 'resume', 'retire']);
    page = async () =>
      response(Array.from({ length: 50 }, (_, i) => flow(250 + i)));
    root.querySelector<HTMLButtonElement>('[data-sort-key=flow]')!.click();
    await waitUntil(() => list(view)?.rows[0]?.id === 'flow-250');
    expect([...view.selection.selectedIds]).to.deep.equal(['flow-0']);
    view.selection.clear();
    view.selection.toggle('flow-250');
    page = async () =>
      response(Array.from({ length: 50 }, (_, i) => flow(251 + i)));
    await view.refreshExecutions();
    await waitUntil(() => list(view)?.rows[0]?.id === 'flow-251');
    expect(view.selection.count).to.equal(0);
    await nextFrame();
    view
      .shadowRoot!.querySelector('list-toolbar')!
      .dispatchEvent(
        new CustomEvent('view-change', { detail: { value: 'cards' } })
      );
    await nextFrame();
    expect(list(view)!.hasAttribute('cards')).to.equal(true);
    expect(root.querySelector('.summary')).to.exist;
    expect(root.querySelector('sl-menu-item[value=delete]')).to.be.null;
    expect(root.querySelector('sl-menu-item[value=run-now]')).to.be.null;
    expect(root.querySelector('sl-menu-item[value=edit]')).to.exist;
  });

  it('separates no matches from an empty account and retries an independent count without hiding rows', async () => {
    // This server does not state the total beside the rows.
    page = async () => Response.json([flow(7)]);
    let offline = true;
    fetchStub.callsFake(async (input: string) => {
      const url = new URL(input, location.origin);
      if (url.searchParams.get('limit') === '0')
        return offline ? response({}, 503) : response([]);
      return url.pathname === '/api/v1/flows/summary' ? page() : response([]);
    });
    const view = await mount(cache);
    await waitUntil(() => !!list(view)?.rows.length);
    expect(view.shadowRoot!.textContent).to.contain(
      'Could not load the flow count'
    );
    offline = false;
    view
      .shadowRoot!.querySelector<HTMLElement>('[role=alert] sl-button')!
      .click();
    expect(list(view)?.rows[0].id).to.equal('flow-7');
    await waitUntil(() => shape(view).count?.total === 500);
    expect(view.shadowRoot!.querySelector('[role=alert]')).to.be.null;
    page = async () => response([]);
    view
      .shadowRoot!.querySelector('list-toolbar')!
      .dispatchEvent(
        new CustomEvent('search-change', { detail: { value: 'nothing' } })
      );
    await waitUntil(
      () => !!view.shadowRoot!.textContent?.includes('No matching flows')
    );
    expect(view.shadowRoot!.textContent).to.contain('Clear filters');
    expect(view.shadowRoot!.textContent).not.to.contain('No flows yet');
  });

  it('keeps the previous page when the switch is off', async () => {
    const legacy = await fixture<FlowsView>(
      html`<flows-view
        .consoleSession=${{ enabled: false, cache, permissions: null }}
      ></flows-view>`
    );
    await waitUntil(() => !!legacy.shadowRoot!.querySelector('list-toolbar'));
    expect(legacy.shadowRoot!.querySelector('view-header')).to.exist;
    expect(shape(legacy)).to.equal(null);
    expect(fetchStub.args.some((args) => args[0].includes('limit=0'))).to.be
      .false;
  });

  it('omits denied links and writes, and makes no requests without view access', async () => {
    const denied = await mount(cache, []);
    expect(shape(denied)).to.equal(null);
    expect(fetchStub.called).to.be.false;
    const member = await mount(cache, ['view_flows']);
    await waitUntil(() => !!list(member)?.rows.length);
    expect(shape(member).shadowRoot!.textContent).not.to.include('Trackers');
    const root = list(member)!.shadowRoot!;
    root.querySelector<HTMLButtonElement>('.action button')!.click();
    await nextFrame();
    expect(
      root.querySelector(
        'sl-menu-item[value=edit],sl-menu-item[value=pause],sl-menu-item[value=run-now],sl-menu-item[value=delete]'
      )
    ).to.equal(null);
    expect(root.querySelector('sl-menu-item[value=open]')).to.exist;
    expect(shape(member).shadowRoot!.querySelector('.primary')).to.equal(null);
  });
});

describe('a run event', () => {
  const event = (
    type: string,
    status: string,
    id = 'run-2'
  ): NonNullable<ReturnType<typeof runEvent>> =>
    runEvent({
      type,
      execution_id: id,
      flow_id: 'flow',
      timestamp: '2026-01-02T00:00:00Z',
      payload: { status },
    })!;
  const flow = (last: object): any => ({
    id: 'flow',
    execution_stats: { last_run: last, running_execs: 1, failed: 0 },
  });

  it('is ignored when it does not describe a run', () => {
    expect(runEvent({ type: 'log', execution_id: 'a', payload: {} })).to.equal(
      null
    );
    expect(runEvent(undefined)).to.equal(null);
  });

  it('puts a new run on its row and finishes the run it already shows', () => {
    const row = flow({ id: 'run-1', status: 'SUCCEEDED' });
    expect(applyRun(row, event('execution_started', 'RUNNING'))).to.equal(true);
    expect(row.execution_stats.last_run.id).to.equal('run-2');
    const running = row.execution_stats.running_execs;
    expect(applyRun(row, event('status_update', 'FAILED'))).to.equal(false);
    expect(row.execution_stats.last_run.status).to.equal('FAILED');
    expect(row.execution_stats.last_run.end_time).to.equal(
      '2026-01-02T00:00:00Z'
    );
    expect(row.execution_stats.running_execs).to.equal(running - 1);
    expect(row.execution_stats.failed).to.equal(1);
  });

  it('leaves the last run alone when an older run changes', () => {
    const row = flow({ id: 'run-9', status: 'RUNNING' });
    applyRun(row, event('status_update', 'FAILED', 'run-1'));
    expect(row.execution_stats.last_run).to.deep.equal({
      id: 'run-9',
      status: 'RUNNING',
    });
  });
});
