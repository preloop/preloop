import {
  dropLive,
  endLive,
  returnLive,
  startLive,
} from '../../test-helpers/live-gap';
import type { WorkSelectionDialog } from '../../components/work-selection';
import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { invalidateApiCaches } from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { consoleRouteLoadingRenderer } from '../../console-loading';
import { Router } from '../../router';
import { resetConfirmDialogForTests } from '../../components/confirm-dialog';
import { consoleRouteLoaders } from '../../components/console-route-loaders';
import type { ConsoleRouteSkeleton } from '../../components/console-route-skeleton';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import {
  resetConsolePreferencesForTest,
  setConsoleFramesAvailable,
  takeInitialViews,
} from '../../utils/console-preferences';
import { warmFlowsList } from './paged-flows';
import type { FlowsView } from './flows-view';
import './flows-view';
import type { ConsoleFlowGroups } from './grouped-flows';

const json = (data: unknown, status = 200, total = '427'): Response =>
  new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json', 'X-Total-Count': total },
  });

const group = (key: string, label: string, flows: number, paused = 0) => ({
  key,
  label,
  detail: 'Pull requests',
  flows,
  paused,
  retired: 0,
  latest_status: 'FAILED',
  latest_run_at: '2026-12-01T00:00:00Z',
});

const member = (i: number, extra: Record<string, unknown> = {}) => ({
  id: 'flow-' + i,
  name: 'Example flow ' + i,
  is_enabled: true,
  retired_at: null,
  config_revision: 3,
  trigger_event_source: 'manual',
  trigger_event_types: null,
  last_run: {
    id: 'run-' + i,
    status: 'SUCCEEDED',
    start_time: '2026-12-01T00:00:00Z',
  },
  total_runs: 4,
  ...extra,
});

const summary = (i: number, extra: Record<string, unknown> = {}) => ({
  id: 'flow-' + i,
  name: 'Example flow ' + i,
  is_enabled: true,
  trigger_event_source: 'webhook',
  execution_stats: { total_execs: 1 },
  ...extra,
});

const ALL = ['view_flows', 'edit_flows', 'execute_flows', 'create_flows'];

describe('Grouped Flows and retirement on the new console', () => {
  let cache: ConsoleReadCache;
  let fetchStub: sinon.SinonStub;
  let reads: URL[];
  let posts: Array<{ url: URL; body: any }>;
  let summaries: () => unknown[];
  let members: unknown[];
  let unavailable = false;
  let flowTotal = 431;

  const mount = (permissions: string[] | null = ALL): Promise<FlowsView> =>
    fixture<FlowsView>(
      html`<flows-view
        .consoleSession=${{ enabled: true, cache, permissions, transitioned: true }}
      ></flows-view>`
    );
  const groups = (view: FlowsView): ConsoleFlowGroups | null =>
    view.shadowRoot!.querySelector('console-flow-groups');
  const groupRoot = (view: FlowsView): ShadowRoot => groups(view)!.shadowRoot!;
  const chooseGrouping = async (view: FlowsView, value: string) => {
    const select = view.shadowRoot!.querySelector<
      HTMLElement & { value: string }
    >('sl-select.group-filter')!;
    select.value = value || 'none';
    select.dispatchEvent(new Event('sl-change'));
    await view.updateComplete;
  };
  const groupMenu = (view: FlowsView): string =>
    view.shadowRoot!.querySelector<HTMLElement & { value: string }>(
      'sl-select.group-filter'
    )!.value;
  const selectedText = (root: ShadowRoot): string =>
    root.querySelector('.selected-count')!.textContent!.replace(/\s+/g, ' ');
  const button = (root: ShadowRoot, text: string): HTMLButtonElement =>
    [...root.querySelectorAll<HTMLButtonElement>('button')].find(
      (candidate) => candidate.textContent!.trim() === text
    )!;

  beforeEach(async () => {
    await loadShoelaceTokens();
    localStorage.setItem('accessToken', 'test-only');
    // These cases read the flat table of a large account, as a person who
    // chose it sees it. The default for one who never chose is tested apart.
    localStorage.setItem('preloop.console.flows.group', 'none');
    cache = new ConsoleReadCache({
      person: 'operator',
      effectivePerson: 'operator',
      scope: 'own',
      account: 'one',
      accessRevision: '1',
    });
    reads = [];
    posts = [];
    flowTotal = 431;
    unavailable = false;
    summaries = () => [summary(1)];
    members = [
      member(1),
      member(2, { is_enabled: false }),
      member(3, {
        is_enabled: false,
        retired_at: '2026-12-01T00:00:00Z',
        last_run: null,
        total_runs: 0,
      }),
    ];
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(consoleRouteLoaders, 'flow-view').resolves();
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      const path = url.pathname;
      if (init?.method === 'POST') {
        const body = JSON.parse(String(init.body ?? '{}'));
        posts.push({ url, body });
        if (path.endsWith('/work-selections/preview'))
          return json({
            id: 'sel-1',
            kind: 'flow',
            action: body.action,
            expires_at: '2026-12-16T13:00:00Z',
            query_hash: 'h',
            eligible_count: 2,
            already_count: 0,
            blocked_count: 0,
            changed_count: 0,
            items_preview: [
              {
                target_id: 'flow-1',
                name: 'Example flow 1',
                outcome: 'eligible',
                reason: null,
              },
            ],
            next_cursor: null,
          });
        return json({});
      }
      reads.push(url);
      if (path.endsWith('/flows/groups'))
        return json({
          items: [
            unavailable
              ? {
                  ...group('reviews', 'Reviews', 2),
                  latest_status: null,
                  latest_run_at: null,
                  has_unavailable_runs: true,
                }
              : group('reviews', 'Reviews', 124, 17),
            group('scheduled', 'Scheduled', 64, 0),
          ],
          next_cursor: null,
        });
      if (path.endsWith('/flows/count'))
        return json({ matched: Math.min(427, flowTotal), total: flowTotal });
      if (/\/flows\/groups\/[^/]+\/[^/]+\/flows$/.test(path)) {
        const cursor = url.searchParams.get('cursor');
        return json(
          cursor
            ? { items: [member(51)], next_cursor: null }
            : { items: members, next_cursor: '50' }
        );
      }
      if (path.endsWith('/flows')) return json([], 200, String(flowTotal));
      if (path.endsWith('/flows/summary')) {
        const total = String(flowTotal);
        if (url.searchParams.get('limit') === '0') return json([], 200, total);
        return json(summaries(), 200, total);
      }
      return json([]);
    });
  });

  afterEach(() => {
    // A grouping choice is written to the address; start each case clean.
    history.replaceState(null, '', location.pathname);
    resetConfirmDialogForTests();
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    sinon.restore();
    cache.dispose();
    localStorage.clear();
    invalidateApiCaches();
  });

  it('invalidates the frozen review when selection changes and retries only failed ids', async () => {
    localStorage.setItem('preloop.console.flows.group', 'preset');
    const view = await mount();
    await waitUntil(() =>
      groups(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = groupRoot(view);
    button(root, 'Select 124').click();
    await groups(view)!.updateComplete;
    const dialog = root.querySelector<WorkSelectionDialog>(
      'work-selection-dialog'
    )!;
    const open = sinon.stub(dialog, 'open');
    button(root, 'Pause')!.click();
    const [review] = open.firstCall.args;
    expect(review.isCurrent?.()).to.equal(true);
    expect(review.retry(['failed-id'])).to.deep.equal({
      kind: 'flow',
      action: 'pause',
      scope: { type: 'ids', ids: ['failed-id'] },
      exclude_ids: [],
    });
    button(root, 'Clear')!.click();
    expect(review.isCurrent?.()).to.equal(false);
  });

  it('groups closed with server counts, remembers the choice, and returns to the full table', async () => {
    await setViewport({ width: 1440, height: 900 });
    const view = await mount();
    await chooseGrouping(view, 'preset');
    await waitUntil(() =>
      groups(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = groupRoot(view);
    const first = root.querySelector('.group')!;
    expect(first.querySelector('.name')!.textContent).to.equal('Reviews');
    expect(first.querySelector('.meta')!.textContent).to.contain(
      'Pull requests · Last run failed'
    );
    expect(first.querySelector('.right')!.textContent).to.contain('124 flows');
    expect(first.querySelector('.right')!.textContent).to.contain('17 paused');
    expect(button(root, 'Select 124')).to.exist;
    expect(
      first.querySelector('.toggle')!.getAttribute('aria-expanded')
    ).to.equal('false');
    // Counts come from the count call, not from the loaded rows.
    const skeleton = view.shadowRoot!.querySelector<ConsoleRouteSkeleton>(
      'console-route-skeleton'
    )!;
    await waitUntil(() =>
      skeleton.shadowRoot!.querySelector('.count')!.textContent!.includes('427')
    );
    expect(
      skeleton.shadowRoot!.querySelector('.count')!.textContent
    ).to.contain('427 of 431');
    const groupsRead = reads.find((url) => url.pathname.endsWith('/groups'))!;
    expect(groupsRead.searchParams.get('by')).to.equal('preset');
    expect(groupsRead.searchParams.get('limit')).to.equal('50');
    expect(localStorage.getItem('preloop.console.flows.group')).to.equal(
      'preset'
    );
    await chooseGrouping(view, '');
    expect(groups(view)).to.equal(null);
    await waitUntil(() => view.shadowRoot!.querySelector('flow-windowed-list'));
    // An explicit flat choice is kept, so a large account does not regroup.
    expect(localStorage.getItem('preloop.console.flows.group')).to.equal(
      'none'
    );
  });

  it('names the grouping in the address so a link opens it and Back undoes it', async () => {
    await setViewport({ width: 1440, height: 900 });
    const view = await mount();
    await waitUntil(() => view.shadowRoot!.querySelector('flow-windowed-list'));
    history.replaceState(
      null,
      '',
      location.pathname + '?source=home#flow-list'
    );
    const start = history.length;
    await chooseGrouping(view, 'preset');
    expect(new URLSearchParams(location.search).get('group')).to.equal(
      'preset'
    );
    expect(history.length).to.equal(start + 1);
    expect(location.hash).to.equal('#flow-list');
    expect(new URLSearchParams(location.search).get('source')).to.equal('home');
    await waitUntil(() => groups(view));
    expect(groupMenu(view)).to.equal('preset');
    // Back returns to the flat table the entry showed before.
    history.back();
    await waitUntil(() => !groups(view), 'Back undoes the grouping');
    expect(new URLSearchParams(location.search).get('group')).to.equal('none');
    expect(location.hash).to.equal('#flow-list');
    expect(new URLSearchParams(location.search).get('source')).to.equal('home');
    history.forward();
    await waitUntil(() => groups(view), 'Forward groups again');
    expect(location.hash).to.equal('#flow-list');
  });

  it('restores the filters belonging to each grouping history entry', async () => {
    history.replaceState(
      null,
      '',
      '/console/flows?range=7d&status=paused#saved'
    );
    const view = await mount();
    await waitUntil(() => view.shadowRoot!.querySelector('flow-windowed-list'));
    await chooseGrouping(view, 'preset');
    await waitUntil(() => groups(view));
    const state = view as unknown as {
      filters: { statuses: string[] };
      range: string;
    };
    state.filters = { ...state.filters, statuses: ['enabled'] };
    state.range = 'month';
    await view.updateComplete;
    history.back();
    await waitUntil(() => !groups(view));
    expect(state.filters.statuses).to.eql(['paused']);
    expect(state.range).to.equal('week');
    history.forward();
    await waitUntil(() => groups(view));
    expect(state.filters.statuses).to.eql(['enabled']);
    expect(state.range).to.equal('month');
    expect(location.hash).to.equal('#saved');
  });

  it('opens a shared grouped link over the saved choice', async () => {
    history.replaceState(null, '', location.pathname + '?group=tracker');
    const view = await mount();
    await waitUntil(() => groups(view));
    expect(groups(view)!.by).to.equal('tracker');
    // Opening a link does not change what the person chose for themselves.
    expect(localStorage.getItem('preloop.console.flows.group')).to.equal(
      'none'
    );
  });

  it('connects only the chosen toolbar on a routed cold visit', async () => {
    localStorage.removeItem('preloop.console.flows.group');
    setConsoleSession({ enabled: true, cache, permissions: ALL });
    const toolbar = customElements.get('list-toolbar')!;
    const render = sinon.spy(toolbar.prototype, 'render');
    const view = await fixture<FlowsView>(html`<flows-view></flows-view>`);
    await waitUntil(() =>
      groups(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const current = view.shadowRoot!.querySelector('list-toolbar')!;
    expect(current).to.exist;
    expect(new Set(render.thisValues).size).to.equal(1);
    expect(render.firstCall.thisValue).to.equal(current);
  });

  it('does not fade a visible import skeleton back to transparent on handoff', async () => {
    localStorage.removeItem('preloop.console.flows.group');
    setConsoleSession({ enabled: true, cache, permissions: ALL });
    const outlet = await fixture<HTMLElement>(html`<div></div>`);
    const router = new Router(outlet);
    let release!: () => void;
    const ready = new Promise<void>((resolve) => {
      release = resolve;
    });
    const old = location.href;
    try {
      router.setLoadingRenderer(consoleRouteLoadingRenderer);
      await router.setRoutes(
        [
          {
            path: '/console',
            component: 'test-shell',
            children: [
              { path: 'start', component: 'test-start' },
              { path: 'flows', component: 'flows-view', load: () => ready },
            ],
          },
        ],
        true
      );
      await router.render('/console/start');
      const visit = router.render('/console/flows');
      await waitUntil(() => {
        const pending = outlet.querySelector<ConsoleRouteSkeleton>(
          'console-route-skeleton'
        );
        return (
          pending?.shadowRoot?.activeElement?.localName === 'h1' &&
          !pending.style.viewTransitionName
        );
      });
      release();
      await visit;
      const view = outlet.querySelector('flows-view')!;
      await waitUntil(() =>
        groups(view)?.shadowRoot?.querySelector('button.toggle')
      );
      const shape = view.shadowRoot!.querySelector('console-route-skeleton')!;
      expect(shape.shadowRoot!.activeElement?.localName).to.equal('h1');
      expect(shape.getAnimations().length).to.equal(0);
    } finally {
      release();
      router.unsubscribe();
      history.replaceState(null, '', old);
    }
  });

  it('opens a large account grouped by preset only when no view was chosen', async () => {
    localStorage.removeItem('preloop.console.flows.group');
    flowTotal = 300;
    const view = await mount();
    await waitUntil(() => groups(view), 'a large account opens grouped');
    expect(groups(view)!.by).to.equal('preset');
    expect(groupMenu(view)).to.equal('preset');
    // A default is neither saved nor written to the address.
    expect(localStorage.getItem('preloop.console.flows.group')).to.equal(null);
    expect(new URLSearchParams(location.search).has('group')).to.equal(false);
  });

  it('keeps a small account flat when no view was chosen', async () => {
    localStorage.removeItem('preloop.console.flows.group');
    flowTotal = 299;
    const view = await mount();
    await waitUntil(() => view.shadowRoot!.querySelector('flow-windowed-list'));
    await waitUntil(
      () => view['paged']?.pager.count?.total === flowTotal,
      'counted'
    );
    await view.updateComplete;
    expect(groups(view)).to.equal(null);
    expect(groupMenu(view)).to.equal('none');
  });

  for (const width of [390, 1280]) {
    it(`keeps filters and links still through a late pin and grouping decision at ${width}px`, async () => {
      await setViewport({ width, height: 900 });
      localStorage.removeItem('preloop.console.flows.group');
      setConsoleSession({ enabled: true, cache, permissions: ALL });
      const prefs = {
        scope: 'own',
        new_console: true,
        revision: 'r'.repeat(64),
        pin_scope: 'personal',
        pins: [],
        revealed: [],
        sections: {},
      };
      let finishPins!: (value: Response) => void;
      const pins = new Promise<Response>((resolve) => {
        finishPins = resolve;
      });
      fetchStub
        .withArgs(sinon.match(/console\/me$/))
        .onFirstCall()
        .resolves(json(prefs))
        .onSecondCall()
        .returns(pins);
      await setConsoleFramesAvailable(true);
      takeInitialViews();
      let finishSize!: (value: Response) => void;
      fetchStub.withArgs(sinon.match(/\/flows\?limit=0$/)).returns(
        new Promise((resolve) => {
          finishSize = resolve;
        })
      );
      const view = await mount();
      // Match the content pane after the shell's sidebar and page padding.
      view.style.width = width === 390 ? '358px' : '984px';
      const root = view.shadowRoot!;
      await waitUntil(() =>
        root
          .querySelector('flow-windowed-list')
          ?.shadowRoot?.querySelector('tr[data-id]')
      );
      // The phone keeps these behind Filters; open it to compare places.
      if (width === 390) view['filterPanel'] = true;
      await view.updateComplete;
      await nextFrame();
      const filter = root.querySelector(
        'list-toolbar sl-button[aria-expanded], .preset-filter'
      )!;
      const settings = root.querySelector('.page-links .page-more')!;
      const pin = root.querySelector('pin-view')!;
      const input = root
        .querySelector('list-toolbar')!
        .shadowRoot!.querySelector('sl-input')!
        .shadowRoot!.querySelector('input')!;
      const style = getComputedStyle(input);
      const canvas = document.createElement('canvas').getContext('2d')!;
      canvas.font = style.font;
      expect(
        input.clientWidth -
          parseFloat(style.paddingLeft) -
          parseFloat(style.paddingRight),
        'room for the search prompt'
      ).to.be.at.least(canvas.measureText(input.placeholder).width);
      const positions = () =>
        [filter, settings].map((el) => {
          const { x, y, width } = el.getBoundingClientRect();
          expect(width).to.be.greaterThan(0);
          return [x, y];
        });
      expect(pin.hidden).to.be.true;
      const initial = positions();
      finishSize(json([], 200, '500'));
      await waitUntil(() =>
        groups(view)?.shadowRoot?.querySelector('button.toggle')
      );
      await nextFrame();
      const grouped = positions();
      finishPins(json(prefs));
      await waitUntil(() => pin.shadowRoot?.querySelector('button'));
      await nextFrame();
      expect(positions(), 'personal views').to.deep.equal(grouped);
      expect(grouped, 'initial grouping').to.deep.equal(initial);
      const box = pin.getBoundingClientRect();
      const link = settings.getBoundingClientRect();
      expect(box.width).to.be.greaterThan(0);
      expect(box.right <= link.left || box.bottom <= link.top).to.be.true;
    });
  }

  for (const width of [390, 820, 1280]) {
    it(`reserves the grouped controls during separate count reads at ${width}px`, async () => {
      await setViewport({ width, height: 900 });
      localStorage.removeItem('preloop.console.flows.group');
      let finishSize!: (value: Response) => void;
      let finishCount!: (value: Response) => void;
      fetchStub.withArgs(sinon.match(/\/flows\?limit=0$/)).returns(
        new Promise((resolve) => {
          finishSize = resolve;
        })
      );
      fetchStub
        .withArgs(sinon.match(/\/flows\/summary\?/))
        .returns(new Promise(() => {}));
      fetchStub.withArgs(sinon.match(/\/flows\/count\?/)).returns(
        new Promise((resolve) => {
          finishCount = resolve;
        })
      );
      const view = await mount();
      await nextFrame();
      const header = view.shadowRoot!.querySelector('console-route-skeleton')!;
      expect(header.shadowRoot!.querySelector('console-windowed-list')).to
        .exist;
      const tools = view.shadowRoot!.querySelector('.flow-tools')!;
      expect(tools.getClientRects()).to.have.length(0);
      expect(
        tools.querySelectorAll('list-toolbar, .flow-sort').length
      ).to.equal(0);
      const count = header.shadowRoot!.querySelector('[part=count]')!;
      const countTop = count.getBoundingClientRect().top;
      finishSize(json([], 200, '500'));
      await waitUntil(() =>
        groups(view)?.shadowRoot?.querySelector('button.toggle')
      );
      const root = groupRoot(view);
      const first = root.querySelector('.group[data-anchor]')!;
      expect(
        tools.querySelector('list-toolbar')!.getClientRects()
      ).to.have.length(1);
      const top = first.getBoundingClientRect().top;
      expect(count.getBoundingClientRect().top).to.equal(countTop);
      const selected = root.querySelector('.selected-count')!;
      const left = selected.getBoundingClientRect().left;
      expect(selectedText(root)).to.contain('0 selected');
      finishCount(json({ matched: 500, total: 500 }));
      await waitUntil(() => button(root, 'Select all 500'));
      await nextFrame();
      expect(selected.getBoundingClientRect().left).to.equal(left);
      expect(first.getBoundingClientRect().top).to.equal(top);
      expect(view.shadowRoot!.querySelector('console-route-skeleton')).to.equal(
        header
      );
    });
  }

  it('paints scoped preset groups and count while a new rolling window refreshes', async () => {
    localStorage.setItem('preloop.console.flows.group', 'preset');
    history.replaceState(null, '', '/console/flows');
    const first = await mount();
    await waitUntil(() => button(groupRoot(first), 'Select all 427'));
    const since = groups(first)!.filters.stats_since!;
    first.remove();
    history.pushState(null, '', '/console/flows');
    await nextFrame();

    const pending = new Map<string, (response: Response) => void>();
    const requests: URL[] = [];
    fetchStub.withArgs(sinon.match(/\/flows\/(groups|count)\?/)).callsFake(
      (input: string) =>
        new Promise<Response>((resolve) => {
          const url = new URL(input, location.origin);
          requests.push(url);
          pending.set(url.pathname.split('/').pop()!, resolve);
        })
    );
    const warm = warmFlowsList({ enabled: true, cache, permissions: ALL });
    warm();
    await nextFrame();
    expect(requests).to.be.empty;
    const view = await mount();
    await waitUntil(() => pending.size === 2);
    expect(groupRoot(view).querySelector('.group .name')?.textContent).to.equal(
      'Reviews'
    );
    expect(button(groupRoot(view), 'Select all 427')).to.exist;
    const renewed = groups(view)!.filters.stats_since!;
    expect(Date.parse(renewed)).to.be.greaterThan(Date.parse(since));
    expect(requests.map((url) => url.searchParams.get('stats_since'))).to.eql([
      renewed,
      renewed,
    ]);
    pending.get('groups')!(
      json({ items: [group('reviews', 'Updated', 9)], next_cursor: null })
    );
    pending.get('count')!(json({ matched: 9, total: 9 }));
    await waitUntil(() => button(groupRoot(view), 'Select all 9'));
    expect(groupRoot(view).querySelector('.group .name')?.textContent).to.equal(
      'Updated'
    );
    expect(requests).to.have.length(2);
  });

  it('uses the known large-account default on intent and activation without a flat read', async () => {
    localStorage.removeItem('preloop.console.flows.group');
    history.replaceState(null, '', '/console/flows');
    const first = await mount();
    await waitUntil(() =>
      groups(first)?.shadowRoot?.querySelector('button.toggle')
    );
    first.remove();
    history.pushState(null, '', '/console/flows');
    reads.length = 0;
    cache.invalidate('flows.groups');
    warmFlowsList({ enabled: true, cache, permissions: ALL })();
    await nextFrame();
    await waitUntil(
      () =>
        !!cache.peek({
          resource: 'flows.groups',
          filters: { by: 'preset', range: 'month' },
          cursor: null,
        })
    );
    const warmed = reads.filter((url) =>
      url.pathname.endsWith('/flows/groups')
    );
    expect(warmed.map((url) => url.searchParams.get('by'))).to.eql(['preset']);
    const view = await mount();
    await waitUntil(() =>
      groups(view)?.shadowRoot?.querySelector('button.toggle')
    );
    await waitUntil(() =>
      reads.some((url) => url.pathname.endsWith('/flows/count'))
    );
    expect(reads.filter((url) => /\/flows(?:\/summary)?$/.test(url.pathname)))
      .to.be.empty;
    expect(
      reads.filter((url) => url.pathname.endsWith('/flows/groups'))
    ).to.have.length(2);
    expect(
      reads.filter((url) => url.pathname.endsWith('/flows/count'))
    ).to.have.length(1);
    expect(localStorage.getItem('preloop.console.flows.group')).to.equal(null);
  });

  it('joins a pending grouped intent with its exact cutoff, only for a permitted new frame', async () => {
    localStorage.setItem('preloop.console.flows.group', 'tracker');
    const session = { enabled: true, cache, permissions: ['view_flows'] };
    warmFlowsList({ ...session, enabled: false })();
    warmFlowsList({ ...session, permissions: [] })();
    await nextFrame();
    expect(reads).to.be.empty;
    let finish!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => {
      finish = resolve;
    });
    const pages = fetchStub
      .withArgs(sinon.match(/\/flows\/groups\?/))
      .returns(pending);
    const warm = warmFlowsList(session);
    warm();
    warm();
    await nextFrame();
    expect(pages.callCount).to.equal(1);
    const page = new URL(pages.firstCall.args[0], location.origin);
    expect(page.searchParams.get('by')).to.equal('tracker');
    expect(page.searchParams.get('limit')).to.equal('50');
    const view = await mount(session.permissions);
    await waitUntil(() =>
      reads.some((url) => url.pathname.endsWith('/flows/count'))
    );
    const since = page.searchParams.get('stats_since');
    expect(since).to.be.a('string');
    expect(groups(view)!.filters.stats_since).to.equal(since);
    expect(
      reads
        .find((url) => url.pathname.endsWith('/flows/count'))!
        .searchParams.get('stats_since')
    ).to.equal(since);
    finish(json({ items: [group('one', 'Tracker', 2)], next_cursor: null }));
    await waitUntil(() => groupRoot(view).querySelector('button.toggle'));
    expect(pages.callCount).to.equal(1);
    expect(reads.some((url) => url.pathname.endsWith('/flows/summary'))).to.be
      .false;
  });

  it('returns to the same member and exact phone offset through Forward and Back', async () => {
    await setViewport({ width: 390, height: 844 });
    history.replaceState(null, '', '/console/flows?group=preset#work');
    members = Array.from({ length: 50 }, (_, i) => member(i));
    const mountPage = () =>
      fixture<HTMLElement>(
        html` <main style="height:600px; overflow:auto">
          <flows-view
            .consoleSession=${{ enabled: true, cache, permissions: ALL, transitioned: true }}
          ></flows-view>
        </main>`
      );
    const main = await mountPage();
    const root = groupRoot(main.querySelector<FlowsView>('flows-view')!);
    await waitUntil(() => root.querySelector('button.toggle'));
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => root.querySelector('.member a.name'));
    button(root, 'Show more').click();
    await waitUntil(() =>
      root.querySelector('.group-tools')?.textContent?.includes('51 of')
    );
    for (let i = 0; i < 8; i++) {
      main.scrollTop += 450;
      await nextFrame();
    }
    await nextFrame();
    const link = [
      ...root.querySelectorAll<HTMLAnchorElement>('.member a.name'),
    ].find((a) => {
      const top = a.getBoundingClientRect().top;
      return top > 150 && top < 500;
    })!;
    let href = link.href;
    link.addEventListener('click', (event) => event.preventDefault());
    link.click();
    const offset = main.scrollTop;
    expect(offset).to.be.greaterThan(3000);
    main.remove();
    const entry = history.state;
    const url = location.href;
    history.pushState(null, '', '/console/flows?group=state&range=7d');
    const other = await mount();
    await waitUntil(() =>
      groups(other)?.shadowRoot?.querySelector('button.toggle')
    );
    expect(groups(other)!.by).to.equal('state');
    expect(groupRoot(other).querySelector('.member')).to.equal(null);
    other.remove();
    history.replaceState(entry, '', url);
    for (let i = 0; i < 2; i++) {
      if (i) cache.invalidate('flows.group.flows');
      const back = await mountPage();
      const restored = groupRoot(back.querySelector<FlowsView>('flows-view')!);
      await waitUntil(() => restored.activeElement);
      await nextFrame();
      await nextFrame();
      expect((restored.activeElement as HTMLAnchorElement).href).to.equal(href);
      expect(back.scrollTop).to.equal(offset);
      expect(restored.querySelector('.group-tools')!.textContent).to.include(
        '51 of'
      );
      expect(restored.querySelectorAll('.member').length).to.be.lessThan(50);
      if (!i) {
        // Moving focus within the same shadow root and leaving via history
        // sends no click to the list.
        const last = restored
          .activeElement!.closest('.member')!
          .querySelector<HTMLAnchorElement>('a.last-run')!;
        last.focus({ preventScroll: true });
        href = last.href;
      }
      back.remove();
    }
  });

  it('keeps the count visible across a warm grouping change', async () => {
    await setViewport({ width: 390, height: 844 });
    localStorage.setItem('preloop.console.flows.group', 'state');
    const view = await mount();
    view.style.width = 'calc(100vw - 32px)';
    const header = view.shadowRoot!.querySelector('console-route-skeleton')!;
    const count = header.shadowRoot!.querySelector('.count')!;
    await waitUntil(() => count.textContent?.includes('427 of 431'));
    const filters = view.shadowRoot!.querySelector<HTMLElement>(
      'list-toolbar sl-button[aria-expanded]'
    )!;
    expect(count.getBoundingClientRect().left).to.be.greaterThan(
      filters.getBoundingClientRect().right
    );
    filters.click();
    await view.updateComplete;
    await chooseGrouping(view, 'preset');
    await waitUntil(() =>
      reads.some((url) => url.searchParams.get('by') === 'preset')
    );
    await nextFrame();
    expect(count.textContent).to.contain('427 of 431');
  });

  it('refreshes only grouped rows and counts when a saved preset is removed', async () => {
    localStorage.setItem('preloop.console.flows.group', 'preset');
    const view = await mount([...ALL, 'delete_flows']);
    const root = groupRoot(view);
    await waitUntil(() => button(root, 'Select all 427'));
    button(root, 'Select all 427').click();
    const remove = view.removePreset('example');
    const confirm = () =>
      [
        ...(document
          .querySelector('confirm-dialog')
          ?.shadowRoot?.querySelectorAll('sl-button') ?? []),
      ].find((button) => button.textContent?.trim() === 'Remove preset');
    await waitUntil(() => !!confirm());
    confirm()!.click();
    await remove;
    await groups(view)!.updateComplete;
    expect(selectedText(root)).to.contain('0 selected');
    for (const resource of ['groups', 'count'])
      expect(
        reads.filter((r) => r.pathname.endsWith('/flows/' + resource))
      ).to.have.length(2);
    expect(reads.some((r) => r.pathname.endsWith('/flows/summary'))).to.be
      .false;
  });

  it('expands one group in place, pages it, and offers each row only what its state allows', async () => {
    await setViewport({ width: 1440, height: 900 });
    localStorage.setItem('preloop.console.flows.group', 'state');
    const view = await mount();
    await waitUntil(() =>
      groups(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = groupRoot(view);
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => root.querySelectorAll('.member').length === 3);
    const membersRead = reads.find((url) =>
      url.pathname.endsWith('/groups/state/reviews/flows')
    );
    expect(membersRead).to.exist;
    const [enabled, paused, retired] = [...root.querySelectorAll('.member')];
    expect(enabled.querySelector('a.name')!.getAttribute('href')).to.equal(
      '/console/flows/flow-1'
    );
    expect(enabled.querySelector('a.last-run')!.getAttribute('href')).to.equal(
      '/console/flows/executions/run-1'
    );
    expect(enabled.textContent).to.contain('Manual');
    expect(retired.textContent).to.contain('Retired');
    expect(retired.textContent).to.contain('Never run');

    const menuOf = async (row: Element): Promise<string[]> => {
      row.querySelector<HTMLButtonElement>('.menu > button')!.click();
      await groups(view)!.updateComplete;
      const items = [
        ...row.querySelectorAll<HTMLElement>('[role=menuitem]'),
      ].map((item) => item.textContent!.trim());
      expect(getComputedStyle(row).contentVisibility).to.equal('visible');
      expect(getComputedStyle(row.closest('.card')!).overflow).to.equal(
        'visible'
      );
      // Escape closes the menu and returns focus to its button.
      row
        .querySelector('.menu-list')!
        .dispatchEvent(
          new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })
        );
      await groups(view)!.updateComplete;
      await nextFrame();
      return items;
    };
    expect(await menuOf(enabled)).to.deep.equal([
      'Open flow',
      'Run now',
      'Pause',
      'Retire',
    ]);
    expect(
      root.activeElement ?? groups(view)!.shadowRoot!.activeElement
    ).to.equal(enabled.querySelector('.menu > button'));
    expect(await menuOf(paused)).to.deep.equal([
      'Open flow',
      'Run now',
      'Resume',
      'Retire',
    ]);
    expect(await menuOf(retired)).to.deep.equal(['Open flow', 'Restore']);

    button(root, 'Show more').click();
    await waitUntil(() => root.querySelectorAll('.member').length === 4);
    const next = reads.filter((url) =>
      url.pathname.endsWith('/groups/state/reviews/flows')
    );
    expect(next[next.length - 1].searchParams.get('cursor')).to.equal('50');
  });

  it('opens reviewed versions and pins manual starts in grouped flows', async () => {
    localStorage.setItem('preloop.console.flows.group', 'preset');
    members = [
      member(1, { agent_type: 'mcp_code' }),
      member(2, { agent_type: 'mcp_code', trigger_event_source: 'schedule' }),
      member(3, { agent_type: 'mcp_code', is_enabled: false }),
    ];
    const view = await mount();
    const root = groupRoot(view);
    await waitUntil(() => root.querySelector('button.toggle'));
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => root.querySelectorAll('.member').length === 3);
    const rows = [...root.querySelectorAll('.member')];
    for (const i of [1, 2, 0]) {
      const row = rows[i];
      expect(row.querySelector('a.name')!.getAttribute('href')).to.equal(
        '/console/code-flows/flow-' + (i + 1)
      );
      row.querySelector<HTMLButtonElement>('.menu > button')!.click();
      await groups(view)!.updateComplete;
      const menu = [...row.querySelectorAll<HTMLElement>('[role=menuitem]')];
      const labels = menu.map((item) => item.textContent!.trim());
      expect(labels).not.to.include('Pause');
      expect(labels).not.to.include('Resume');
      if (i === 1) expect(labels).not.to.include('Run now');
      if (i === 0) {
        sinon.stub(Router, 'go');
        menu[labels.indexOf('Run now')].click();
        await waitUntil(() => posts.length === 1);
        const request = fetchStub
          .getCalls()
          .find((call) =>
            String(call.args[0]).endsWith('/flows/flow-1/trigger')
          )!;
        expect(new Headers(request.args[1].headers).get('If-Match')).to.equal(
          '"3"'
        );
        expect(request.args[1].body).to.equal(undefined);
      }
    }
  });

  it('pins Code Mode starts on flat rows and opens review for missing revisions', async () => {
    summaries = () => [
      summary(1, {
        agent_type: 'mcp_code',
        trigger_event_source: 'manual',
        revision: 7,
      }),
      summary(2, { agent_type: 'mcp_code', trigger_event_source: 'manual' }),
    ];
    const view = await mount();
    await waitUntil(() => view.rows.length === 2);
    const go = sinon.stub(Router, 'go');
    const fresh = view.rows.find((row) => row.id === 'flow-1')!;
    const stale = view.rows.find((row) => row.id === 'flow-2')!;
    await view['triggerRun'](stale);
    expect(String(go.firstCall.args[0])).to.include(
      '/console/code-flows/flow-2'
    );
    expect(posts).to.be.empty;
    await view['triggerRun'](fresh);
    const request = fetchStub
      .getCalls()
      .find((call) => String(call.args[0]).endsWith('/flows/flow-1/trigger'))!;
    expect(new Headers(request.args[1].headers).get('If-Match')).to.equal(
      '"7"'
    );
    expect(request.args[1].body).to.equal(undefined);
  });

  it('excludes pause and resume from a mixed flat Code Mode selection', async () => {
    summaries = () => [summary(1, { agent_type: 'mcp_code' }), summary(2)];
    const view = await mount();
    await waitUntil(() => view.rows.length === 2);
    view.selection.toggle('flow-1');
    view.selection.toggle('flow-2');
    await view.updateComplete;
    const actions = view['bulkActions'].map((item) => item.id);
    expect(actions).to.include('retire');
    expect(actions).not.to.include('pause');
    expect(actions).not.to.include('resume');
  });

  it('keeps local actions and distinguishes unavailable history from zero', async () => {
    localStorage.setItem('preloop.console.flows.group', 'preset');
    unavailable = true;
    members = [
      member(1, {
        last_run: null,
        total_runs: null,
        trigger_event_source: null,
      }),
      member(2, { last_run: null, total_runs: 0, trigger_event_source: null }),
    ];
    const view = await mount();
    const root = groupRoot(view);
    await waitUntil(() => root.querySelector('button.toggle'));
    const toggle = root.querySelector<HTMLButtonElement>('button.toggle')!;
    toggle.click();
    await waitUntil(() => root.querySelectorAll('.member').length === 2);
    const [privateRow, idle] = root.querySelectorAll('.member');
    expect(toggle.textContent).to.contain('Last run unavailable');
    expect(privateRow.textContent).to.contain('Last run unavailable');
    expect(privateRow.textContent).not.to.match(
      /Never run|0 runs|Shared|Draft/
    );
    expect(privateRow.querySelector('.last-run')).to.equal(null);
    expect(idle.textContent).to.contain('Never run');
    expect(idle.textContent).to.contain('0 runs');
    expect(idle.textContent).to.contain('Draft');
    privateRow.querySelector<HTMLButtonElement>('.menu > button')!.click();
    await groups(view)!.updateComplete;
    expect(privateRow.textContent).to.contain('Run now');
    expect(privateRow.textContent).to.contain('Pause');
    expect(posts).to.be.empty;
  });

  it('identifies drafts, read-only shares and preset actions in a mixed group', async () => {
    localStorage.setItem('preloop.console.flows.group', 'preset');
    members = [
      member(1, { is_preset: true }),
      member(2, {
        is_shared: true,
        trigger_event_source: null,
        last_run: null,
        total_runs: 0,
      }),
      member(3, { trigger_event_source: null, last_run: null, total_runs: 0 }),
      member(4, { trigger_event_source: null, total_runs: 0 }),
    ];
    const view = await mount();
    const root = groupRoot(view);
    await waitUntil(() => root.querySelector('button.toggle'));
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => root.querySelectorAll('.member').length === 4);
    const [preset, shared, draft, prior] = root.querySelectorAll('.member');
    expect(draft.textContent).to.contain('Draft');
    expect(prior.textContent).to.contain('Enabled');
    expect(shared.textContent).to.contain('Last run unavailable');
    expect(shared.textContent).not.to.contain('Draft');
    expect(preset.textContent).to.contain('Saved preset');
    for (const row of [preset, shared]) {
      row.querySelector<HTMLButtonElement>('.menu > button')!.click();
      await groups(view)!.updateComplete;
      const actions = [...row.querySelectorAll('[role=menuitem]')];
      expect(actions.map((item) => item.textContent!.trim())).to.deep.equal(
        row === preset ? ['Open flow', 'Use preset'] : ['Open flow']
      );
      if (row === preset)
        expect(actions[1].getAttribute('href')).to.equal(
          '/console/flows/new?preset_id=flow-1'
        );
    }
    expect(posts).to.be.empty;
  });

  it('keeps template and shared row actions separate from live table changes', async () => {
    await setViewport({ width: 390, height: 844 });
    summaries = () => [
      summary(1, { is_preset: true }),
      summary(2, { account_id: 'other' }),
    ];
    const view = await mount();
    await waitUntil(() => view.rows.length === 2);
    const [preset, shared] = view.rows;
    const list = view.shadowRoot!.querySelector('flow-windowed-list')!;
    await waitUntil(() => list.shadowRoot?.querySelector('.data .trigger'));
    expect(
      list.shadowRoot!.querySelector('.data .trigger')!.textContent
    ).to.contain('Saved preset · ');
    const actions = (row: typeof preset) =>
      view['getRowActions'](row).map((action) => action.id);
    expect(preset.presetLabel).to.equal('Saved preset');
    expect(actions(preset)).to.deep.equal(['open', 'use-preset', 'edit']);
    expect(actions(shared)).to.deep.equal(['open']);
    // A saved preset is offered the same safe actions as the grouped bar,
    // which only open the review; nothing is written by selecting it.
    view.selection.toggle('flow-1');
    await view.updateComplete;
    expect(
      view.shadowRoot!.querySelector<HTMLElement>('.page-links')!.hidden
    ).to.equal(true);
    expect(view['bulkActions'].map((action) => action.id)).to.deep.equal([
      'pause',
      'resume',
      'retire',
    ]);
    view.selection.clear();
    view.selection.toggle('flow-2');
    await view.updateComplete;
    expect(view['bulkActions']).to.be.empty;
    expect(posts).to.be.empty;
  });

  it('reviews a mixed table selection without dropping blocked or paused rows', async () => {
    summaries = () => [
      summary(1),
      summary(2, { is_enabled: false }),
      summary(3, { is_preset: true }),
      summary(4, { account_id: 'other' }),
    ];
    const view = await mount([...ALL, 'delete_flows']);
    await waitUntil(() => view.rows.length === 4);
    const ids = view.rows.map((row) => row.id);
    for (const id of ids) view.selection.toggle(id);
    await view.updateComplete;
    expect(view['bulkActions'].map((action) => action.id)).to.deep.equal([
      'pause',
      'resume',
      'retire',
    ]);
    view
      .shadowRoot!.querySelector('list-bulk-bar')!
      .dispatchEvent(
        new CustomEvent('bulk-action', { detail: { id: 'pause' } })
      );
    await waitUntil(() => posts.length === 1);
    expect(posts[0].url.pathname).to.match(/\/preview$/);
    expect(posts[0].body.scope).to.deep.equal({ type: 'ids', ids });
  });

  for (const action of ['pause', 'resume', 'retire']) {
    it(`rejects a flat ${action} review after its selected rows change`, async () => {
      summaries = () => [
        summary(1, { is_enabled: action !== 'resume' }),
        summary(2),
      ];
      const view = await mount();
      await waitUntil(() => view.rows.length === 2);
      view.selection.toggle('flow-1');
      await view.updateComplete;
      const dialog = view.shadowRoot!.querySelector<WorkSelectionDialog>(
        'work-selection-dialog.flat'
      )!;
      const open = sinon.stub(dialog, 'open');
      view
        .shadowRoot!.querySelector('list-bulk-bar')!
        .dispatchEvent(
          new CustomEvent('bulk-action', { detail: { id: action } })
        );
      const [review] = open.firstCall.args;
      expect(review.scopes[0].request()).to.deep.equal({
        kind: 'flow',
        action,
        scope: { type: 'ids', ids: ['flow-1'] },
        exclude_ids: [],
      });
      expect(review.retry(['failed-id']).scope).to.deep.equal({
        type: 'ids',
        ids: ['failed-id'],
      });
      expect(review.isCurrent?.()).to.be.true;
      view.selection.toggle('flow-2');
      expect(review.isCurrent?.()).to.be.false;
    });
  }

  it('selects all matching flows with an exclusion and reviews the frozen list before retiring', async () => {
    await setViewport({ width: 1440, height: 900 });
    localStorage.setItem('preloop.console.flows.group', 'preset');
    const view = await mount();
    await waitUntil(() =>
      groups(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = groupRoot(view);
    await waitUntil(() => button(root, 'Select all 427'));
    button(root, 'Select all 427').click();
    await groups(view)!.updateComplete;
    expect(selectedText(root)).to.contain('427 selected');
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => root.querySelectorAll('.member').length === 3);
    const box = root.querySelector<HTMLInputElement>(
      '.member input[type=checkbox]'
    )!;
    expect(box.checked).to.equal(true);
    box.click();
    await groups(view)!.updateComplete;
    expect(selectedText(root)).to.contain('426 selected · 1 excluded');
    button(root, 'Retire').click();
    await waitUntil(() => posts.length === 1);
    const { body } = posts[0];
    expect(body.kind).to.equal('flow');
    expect(body.action).to.equal('retire');
    expect(body.scope).to.deep.equal({
      type: 'query',
      filters: { stats_since: body.scope.filters.stats_since },
      group: null,
    });
    expect(body.exclude_ids).to.deep.equal(['flow-1']);
    const dialog = root.querySelector('work-selection-dialog')!;
    await waitUntil(() =>
      dialog.shadowRoot!.textContent!.includes('Retire these flows.')
    );
  });

  it('selects a whole group, and a filter change drops the selection with a notice', async () => {
    await setViewport({ width: 1440, height: 900 });
    localStorage.setItem('preloop.console.flows.group', 'preset');
    const view = await mount();
    await waitUntil(() =>
      groups(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = groupRoot(view);
    button(root, 'Select 124').click();
    await groups(view)!.updateComplete;
    const pageLinks =
      view.shadowRoot!.querySelector<HTMLElement>('.page-links')!;
    expect(getComputedStyle(pageLinks).display).to.equal('none');
    expect(button(root, 'Selected').getAttribute('aria-pressed')).to.equal(
      'true'
    );
    button(root, 'Pause').click();
    await waitUntil(() => posts.length === 1);
    expect(posts[0].body.scope.group).to.deep.equal({
      by: 'preset',
      key: 'reviews',
    });
    expect(posts[0].body.action).to.equal('pause');
    root
      .querySelector('work-selection-dialog')!
      .shadowRoot!.querySelector('sl-dialog')
      ?.hide();

    (view as unknown as { filters: object }).filters = {
      query: 'deploy',
      presets: [],
      statuses: ['paused'],
    };
    await view.updateComplete;
    await groups(view)!.updateComplete;
    expect(root.textContent).to.contain('Filters changed. Select again.');
    expect(getComputedStyle(pageLinks).display).not.to.equal('none');
    expect(selectedText(root)).to.contain('0 selected');
    await waitUntil(() =>
      reads.some((url) => url.searchParams.get('search') === 'deploy')
    );
    const filtered = reads.filter((url) =>
      url.pathname.endsWith('/flows/groups')
    );
    expect(filtered[filtered.length - 1].searchParams.get('state')).to.equal(
      'paused'
    );
  });

  it('shows retired flows only on request and offers Restore for them', async () => {
    await setViewport({ width: 1440, height: 900 });
    localStorage.setItem('preloop.console.flows.group', 'preset');
    const view = await mount();
    await waitUntil(() =>
      groups(view)?.shadowRoot?.querySelector('button.toggle')
    );
    expect(
      reads.every((url) => url.searchParams.get('state') !== 'retired')
    ).to.equal(true);
    (view as unknown as { filters: object }).filters = {
      query: '',
      presets: [],
      statuses: ['retired'],
    };
    await view.updateComplete;
    const root = groupRoot(view);
    await waitUntil(() =>
      reads.some((url) => url.searchParams.get('state') === 'retired')
    );
    await groups(view)!.updateComplete;
    expect(button(root, 'Restore')).to.exist;
    expect(button(root, 'Retire')).to.equal(undefined);
    expect(root.querySelector('.group .right')!.textContent).to.contain(
      'retired'
    );
  });

  it('uses the same filters and range for groups, rows, counts and selection without reading the table', async () => {
    await setViewport({ width: 1440, height: 900 });
    localStorage.setItem('preloop.console.flows.group', 'preset');
    const view = await mount();
    (view as unknown as { filters: object }).filters = {
      query: 'review',
      presets: ['custom'],
      statuses: ['failing', 'scheduled'],
    };
    await view.updateComplete;
    const root = groupRoot(view);
    await waitUntil(() => button(root, 'Select all 427'));
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => root.querySelector('.member'));
    button(root, 'Select all 427').click();
    await groups(view)!.updateComplete;
    button(root, 'Pause').click();
    await waitUntil(() => posts.length === 1);
    const filters = posts[0].body.scope.filters;
    expect(filters.stats_since).to.match(/^\d{4}-/);
    expect(filters).to.deep.equal({
      search: 'review',
      type: ['custom'],
      status: ['failing', 'scheduled'],
      stats_since: filters.stats_since,
    });
    for (const path of ['/groups', '/count', '/reviews/flows']) {
      const url = reads
        .filter(
          (r) =>
            r.pathname.endsWith(path) &&
            r.searchParams.get('search') === 'review'
        )
        .at(-1)!;
      expect(url.searchParams.getAll('type')).to.eql(['custom']);
      expect(url.searchParams.getAll('status')).to.eql(filters.status);
      expect(url.searchParams.get('stats_since')).to.equal(filters.stats_since);
    }
    expect(
      reads.some(
        (url) =>
          /\/flows(\/summary)?$/.test(url.pathname) &&
          !url.pathname.includes('/groups/')
      )
    ).to.be.false;
  });

  for (const choice of ['saved', 'automatic']) {
    it(`restores a filtered ${choice} group with its original cutoff on Back`, async () => {
      if (choice === 'saved')
        localStorage.setItem('preloop.console.flows.group', 'preset');
      else localStorage.removeItem('preloop.console.flows.group');
      const view = await mount();
      await waitUntil(() => groups(view));
      (view as unknown as { filters: object }).filters = {
        query: 'review',
        presets: ['custom'],
        statuses: ['failing'],
      };
      await view.updateComplete;
      await waitUntil(() => groupRoot(view).querySelector('button.toggle'));
      groupRoot(view)
        .querySelector<HTMLButtonElement>('button.toggle')!
        .click();
      await waitUntil(() => groupRoot(view).querySelector('.member'));
      const since = groups(view)!.filters.stats_since;
      const link =
        groupRoot(view).querySelector<HTMLAnchorElement>('.member a.name')!;
      link.addEventListener('click', (event) => event.preventDefault());
      link.click();
      view.remove();
      const back = await fixture<FlowsView>(
        html`<flows-view
          .consoleSession=${{ enabled: true, cache, permissions: ALL, transitioned: true, back: true }}
        ></flows-view>`
      );
      await waitUntil(() => groups(back)?.shadowRoot?.querySelector('.member'));
      expect(groups(back)!.filters).to.include({
        search: 'review',
        stats_since: since,
      });
      expect(groups(back)!.filters.status).to.eql(['failing']);
      await waitUntil(
        () => groupRoot(back).activeElement?.textContent === link.textContent
      );
    });
  }

  it('leaves selection and changes out for a reader', async () => {
    await setViewport({ width: 1440, height: 900 });
    localStorage.setItem('preloop.console.flows.group', 'preset');
    const view = await mount(['view_flows']);
    await waitUntil(() =>
      groups(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = groupRoot(view);
    expect(root.querySelector('.bulk-bar')).to.equal(null);
    expect(root.querySelector('.select-group')).to.equal(null);
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => root.querySelectorAll('.member').length === 3);
    expect(root.querySelector('.member input[type=checkbox]')).to.equal(null);
    const row = root.querySelector('.member')!;
    row.querySelector<HTMLButtonElement>('.menu > button')!.click();
    await groups(view)!.updateComplete;
    expect(
      [...row.querySelectorAll('[role=menuitem]')].map((item) =>
        item.textContent!.trim()
      )
    ).to.deep.equal(['Open flow']);
  });

  it('keeps compact rows on a wide fine pointer', async () => {
    await setViewport({ width: 1440, height: 900 });
    localStorage.setItem('preloop.console.flows.group', 'preset');
    const view = await mount();
    await waitUntil(() =>
      groups(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = groupRoot(view);
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => root.querySelectorAll('.member').length === 3);
    const name = root.querySelector<HTMLElement>('.member a.name')!;
    expect(name.getBoundingClientRect().height).to.be.below(32);
    expect(
      root.querySelector<HTMLElement>('.select-group')!.getBoundingClientRect()
        .height
    ).to.equal(32);
  });

  it('uses 44 px targets at 390 px', async () => {
    await setViewport({ width: 390, height: 844 });
    localStorage.setItem('preloop.console.flows.group', 'preset');
    const view = await mount();
    await waitUntil(() =>
      groups(view)?.shadowRoot?.querySelector('button.toggle')
    );
    const root = groupRoot(view);
    const select = root.querySelector<HTMLElement>('.select-group')!;
    expect(select.getBoundingClientRect().height).to.be.at.least(44);
    root.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => root.querySelectorAll('.member').length === 3);
    for (const link of root.querySelectorAll<HTMLElement>(
      '.member a.name, .member a.last-run'
    ))
      expect(link.getBoundingClientRect().height).to.be.at.least(44);
    const check = root.querySelector<HTMLElement>('.member .check')!;
    expect(check.getBoundingClientRect().height).to.be.at.least(44);
    expect(check.getBoundingClientRect().width).to.be.at.least(44);
  });

  it('marks a retired row in the table and retires a row through the review', async () => {
    await setViewport({ width: 1440, height: 900 });
    summaries = () => [
      summary(1),
      summary(2, {
        is_enabled: false,
        retired_at: '2026-12-01T00:00:00Z',
      }),
    ];
    const view = await mount();
    await waitUntil(
      () =>
        (
          view.shadowRoot!.querySelector('flow-windowed-list') as
            (HTMLElement & { rows: unknown[] }) | null
        )?.rows.length === 2
    );
    const rows = (view as unknown as { pageRows: Array<{ status: string }> })
      .pageRows;
    expect(rows.map((row) => row.status)).to.deep.equal(['enabled', 'retired']);
    // Only retired rows: the bar offers Restore, never Pause or Resume.
    view.selection.toggle('flow-2');
    await view.updateComplete;
    const bar = view.shadowRoot!.querySelector(
      'list-bulk-bar'
    ) as HTMLElement & {
      actions: Array<{ id: string }>;
    };
    expect(bar.actions.map((action) => action.id)).to.deep.equal(['restore']);
    bar.dispatchEvent(
      new CustomEvent('bulk-action', { detail: { id: 'restore' } })
    );
    await waitUntil(() => posts.length === 1);
    expect(posts[0].body).to.deep.equal({
      kind: 'flow',
      action: 'restore',
      scope: { type: 'ids', ids: ['flow-2'] },
      exclude_ids: [],
    });
    expect(fetchStub.called).to.equal(true);
  });

  it('reads its groups again after live updates were away', async () => {
    startLive();
    try {
      localStorage.setItem('preloop.console.flows.group', 'preset');
      const view = await mount();
      await waitUntil(() =>
        groups(view)?.shadowRoot?.querySelector('button.toggle')
      );
      const root = groupRoot(view);
      root.querySelector<HTMLButtonElement>('button.toggle')!.click();
      await waitUntil(() => root.textContent!.includes('Example flow 1'));
      const { paged } = view as unknown as {
        paged: { revalidate(): Promise<void> };
      };
      const count = (end: string) =>
        reads.filter((url) => url.pathname.endsWith(end)).length;
      const before = count('/flows/groups');
      // An ordinary message costs no read of the groups.
      await paged.revalidate();
      expect(count('/flows/groups')).to.equal(before);
      unavailable = true;
      members = [member(1, { name: 'Renamed flow' })];
      flowTotal = 429;
      dropLive();
      returnLive();
      await new Promise((resolve) => setTimeout(resolve, 20));
      await paged.revalidate();
      await groups(view)!.updateComplete;
      expect(root.querySelector('.group .right')!.textContent).to.contain(
        '2 flows'
      );
      expect(root.textContent).to.contain('Renamed flow');
      await waitUntil(() => groups(view)!['total'] === 429);
      // Every later gap counts as well.
      for (const name of ['Second name', 'Third name']) {
        members = [member(1, { name })];
        dropLive();
        returnLive();
        await new Promise((resolve) => setTimeout(resolve, 20));
        // The page itself waits a few seconds between two such reads.
        await paged.revalidate();
        await waitUntil(() => root.textContent!.includes(name), name);
      }
    } finally {
      endLive();
    }
  });
});
