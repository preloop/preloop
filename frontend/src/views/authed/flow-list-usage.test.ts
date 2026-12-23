import { skipTime } from '../../test-helpers/skip-time';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import {
  aTimeout,
  expect,
  fixture,
  html,
  nextFrame,
  waitUntil,
} from '@open-wc/testing';
import sinon from 'sinon';
import {
  currentUserProfile,
  getUserProfile,
  invalidateApiCaches,
  invalidateUserProfileCache,
  type UserProfile,
  onUserProfileRead,
} from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleReader, setConsoleSession } from '../../console-session';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import {
  getConsoleSnapshotScope,
  readConsoleSnapshot,
  writeConsoleSnapshot,
} from '../../utils/console-snapshot';
import {
  getConsolePreferences,
  isNewConsole,
  resetConsolePreferencesForTest,
  setConsoleFramesAvailable,
} from '../../utils/console-preferences';
import { FlowsView, sortFlowListRows } from './flows-view';

type Frame = 'Classic' | 'unset' | 'off' | 'New';
const granted = ['view_flows', 'view_cost'];
const viewer = ['view_flows'];
const usage = { total_tokens: 321, prompt_tokens: 300, completion_tokens: 21 };

function summary(stats: object) {
  return {
    id: 'flow-1',
    name: 'Example',
    is_enabled: true,
    trigger_event_source: 'manual',
    execution_stats: { since: '2026-01-01', runs: 2, failed: 1, ...stats },
  };
}

function reply(data: unknown, status = 200, total = 1): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      'X-Total-Count': String(total),
      'Content-Type': 'application/json',
    },
  });
}

describe('Flow list usage', () => {
  let stop: (() => void) | undefined;
  let original: string;
  let permissions: string[] | null;
  let page: (url: URL) => Promise<Response>;
  let reads: string[][];
  let choice: boolean | null | undefined;
  let active: Response | undefined;
  let total: number;

  beforeEach(() => {
    original = location.href;
    localStorage.setItem('accessToken', 'test-only');
    localStorage.setItem('preloop.flows.view_mode', 'list');
    localStorage.setItem('preloop.console.flows.group', 'none');
    permissions = granted;
    reads = [];
    active = undefined;
    total = 1;
    page = async () =>
      reply([
        summary({
          cost: 1.25,
          window_unpriced_requests: 1,
          token_usage: usage,
        }),
      ]);
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      expect(init?.method || 'GET').to.equal('GET');
      const url = new URL(String(input), location.origin);
      if (url.pathname.endsWith('/console/me'))
        return choice === undefined
          ? reply({}, 404)
          : reply({ new_console: choice, revision: '1', scope: 'example' });
      if (url.pathname.endsWith('/auth/users/me'))
        return reply({ id: 'member', account_id: 'account', permissions });
      if (url.pathname.endsWith('/flows/executions') && active)
        return active.clone();
      if (url.searchParams.get('limit') === '0') return reply([], 200, total);
      if (url.pathname.endsWith('/flows/summary')) {
        reads.push(url.searchParams.getAll('sort'));
        return page(url);
      }
      return reply([]);
    });
  });

  afterEach(() => {
    history.replaceState(null, '', original);
    stop?.();
    stop = undefined;
    setConsoleSession(null);
    setConsoleReader(null);
    resetConsolePreferencesForTest();
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
  });

  async function mount(frame: Frame): Promise<FlowsView> {
    // The shell publishes a scoped cache only when preferences are available.
    choice = { Classic: undefined, unset: null, off: false, New: true }[frame];
    await setConsoleFramesAvailable(true);
    const { scope } = getConsolePreferences();
    expect(!!scope).to.equal(frame !== 'Classic');
    expect(isNewConsole()).to.equal(frame === 'New');
    let view: FlowsView | undefined;
    function accept(profile: UserProfile): void {
      setConsoleReader(profile);
      if (scope) {
        const cache = new ConsoleReadCache({
          account: profile.account_id,
          person: profile.id,
          effectivePerson: profile.id,
          scope,
          accessRevision: String(profile.permissions),
        });
        setConsoleSession({
          enabled: isNewConsole(),
          cache,
          permissions: profile.permissions ?? null,
        });
        view?.requestUpdate();
      }
    }
    accept(await getUserProfile());
    stop = onUserProfileRead(accept);
    view = await fixture<FlowsView>(html`<flows-view></flows-view>`);
    return view;
  }

  for (const frame of ['Classic', 'New'] as const) {
    it(`${frame} clears an independently refused in-flight link`, async () => {
      await loadShoelaceTokens();
      const view = await mount(frame);
      await waitUntil(() => view.rows.length === 1);
      await nextFrame();
      active = reply([
        {
          id: 'active-run',
          flow_id: 'flow-1',
          start_time: new Date().toISOString(),
          flow_name: 'Example',
          status: 'RUNNING',
        },
      ]);
      await view.refreshExecutions();
      const link = () =>
        view.shadowRoot!.querySelector('a[href*="active-run"]');
      await waitUntil(() => !!link());
      await nextFrame();
      active = reply({}, 503);
      await view.refreshExecutions();
      await view.updateComplete;
      expect(link()).to.exist;
      active = reply({}, 403);
      await view.refreshExecutions();
      await view.updateComplete;
      expect(!!link()).to.be.false;
      expect(view.rows[0].name).to.equal('Example');
    });

    it(`${frame} ignores stale samples when the summary withholds history`, async () => {
      total = 2;
      page = async () =>
        reply(
          [
            {
              ...summary({}),
              execution_stats: null,
              trigger_event_source: null,
            },
            {
              ...summary({ runs: 0, failed: 0, total_execs: 0 }),
              id: 'flow-2',
              name: 'Idle',
            },
          ],
          200,
          total
        );
      const view = await mount(frame);
      await waitUntil(() => view.rows.length === 2);
      view['executions'] = [
        {
          id: 'old-run',
          flow_id: 'flow-1',
          start_time: new Date().toISOString(),
          status: 'FAILED',
        },
      ];
      view['activeExecutions'] = [
        {
          id: 'hidden-active',
          flow_id: 'flow-1',
          start_time: new Date().toISOString(),
          status: 'RUNNING',
        },
      ];
      await view.updateComplete;
      await nextFrame();
      expect(!!view.shadowRoot!.querySelector('a[href*="hidden-active"]')).to.be
        .false;
      const root =
        view.shadowRoot!.querySelector('flow-windowed-list')?.shadowRoot ??
        view.shadowRoot!;
      const hidden = view.rows.find((row) => row.id === 'flow-1')!;
      expect(hidden.lastRun).to.equal(null);
      expect(hidden.runs).to.equal(null);
      expect(hidden.failed).to.equal(null);
      for (const order of ['asc', 'desc'] as const) {
        expect(sortFlowListRows(view.rows, 'runs', order)[0].id).to.equal(
          'flow-2'
        );
      }
      expect(hidden.status).to.equal('enabled');
      expect(root.textContent).to.include('Last run unavailable');
      expect(root.querySelector('a[href*="old-run"]')).to.equal(null);
      expect(view.rows.find((row) => row.id === 'flow-2')!.runs).to.equal(0);
    });

    it(`${frame} ignores an older active page after a refusal`, async () => {
      const view = await mount(frame);
      await waitUntil(() => view.rows.length === 1);
      await nextFrame();
      // Return the headers so the next GET is independent. Delay only the
      // body of the older response until the newer refusal has been handled.
      let finish!: () => void;
      active = new Response(
        new ReadableStream({
          start(controller) {
            finish = () => {
              controller.enqueue(
                new TextEncoder().encode(
                  JSON.stringify([
                    {
                      id: 'old-active',
                      flow_id: 'flow-1',
                      status: 'RUNNING',
                      start_time: new Date().toISOString(),
                    },
                  ])
                )
              );
              controller.close();
            };
          },
        })
      );
      const pending = view.refreshExecutions();
      await nextFrame();
      active = reply({}, 403);
      try {
        await view.refreshExecutions();
      } finally {
        finish();
      }
      await pending;
      await view.updateComplete;
      expect(view['activeExecutions']).to.be.empty;
      expect(!!view.shadowRoot!.querySelector('a[href*="old-active"]')).to.be
        .false;
    });

    it(`${frame} keeps an empty foreign projection out of Draft`, async () => {
      page = async () =>
        reply([
          {
            ...summary({ runs: 0, failed: 0, total_execs: 0 }),
            account_id: 'other',
            trigger_event_source: null,
          },
        ]);
      const view = await mount(frame);
      await waitUntil(() => view.rows.length === 1);
      expect(view.rows[0]).to.include({
        runs: null,
        failed: null,
        lastRun: null,
        status: 'enabled',
      });
    });

    it(`${frame} preserves missing fields, withheld usage and approved zero`, async () => {
      permissions = null;
      page = async () =>
        reply([
          summary({ cost: 0, token_usage: usage }),
          { ...summary({ cost: null, token_usage: null }), id: 'flow-2' },
          { ...summary({}), id: 'flow-3' },
        ]);
      const view = await mount(frame);
      await waitUntil(() => view.rows.length === 3);
      expect(view.rows.map((row) => row.cost)).to.deep.equal([0, null, null]);
      expect(view.rows.map((row) => row.tokenUsage)).to.deep.equal([
        usage,
        null,
        null,
      ]);
      expect(view.rows.every((row) => row.failed === 1)).to.be.true;
    });

    it(`${frame} keeps unpriced requests separate from private history`, async () => {
      page = async () =>
        reply([
          summary({ cost: null, window_unpriced_requests: 1 }),
          { ...summary({}), id: 'private', execution_stats: null },
        ]);
      const view = await mount(frame);
      await waitUntil(() => view.rows.length === 2);
      const [unpriced, hidden] = view.rows;
      expect(unpriced.unpricedRequests).to.equal(1);
      expect(unpriced.cost).to.equal(null);
      expect(hidden.runs).to.equal(null);
      expect(hidden.cost).to.equal(null);
      expect(hidden.unpricedRequests).to.equal(null);
    });

    it(`${frame} makes no list read without view access`, async () => {
      permissions = [];
      const view = await mount(frame);
      await nextFrame();
      expect(reads).to.be.empty;
      expect(view.shadowRoot!.textContent).to.include(
        'Access to flows is unavailable'
      );
    });
  }

  for (const frame of ['Classic', 'unset', 'off', 'New'] as const) {
    it(`${frame} retires a held read across reduction and a fresh grant`, async () => {
      const view = await mount(frame);
      await waitUntil(() => view.rows[0]?.cost === 1.25);
      expect(view.rows[0].unpricedRequests).to.equal(1);
      view.table.setSorting([
        { id: 'runs', desc: true },
        { id: 'cost', desc: false },
        { id: 'tokens', desc: true },
      ]);
      await view.updateComplete;
      if (frame === 'New')
        await waitUntil(() => view.rows[0]?.cost === 1.25 && reads.length > 1);
      let release!: (response: Response) => void;
      page = () => new Promise((resolve) => (release = resolve));
      const pending =
        frame === 'New' ? view.refreshExecutions() : view.loadData();
      await waitUntil(() => !!release);
      try {
        permissions = viewer;
        reads = [];
        page = async () =>
          reply([
            summary({
              runs: 5,
              cost: 9,
              window_unpriced_requests: 2,
              token_usage: usage,
            }),
          ]);
        invalidateApiCaches('refresh');
        await view.updateComplete;
        expect(view.rows[0]).to.include({ cost: null, tokenUsage: null });
        expect(view.rows[0].source.execution_stats?.window_unpriced_requests)
          .not.to.exist;
        await getUserProfile();
        await waitUntil(() => view.rows[0]?.runs === 5);
        expect(view.rows[0]).to.include({ cost: null, tokenUsage: null });
        expect(view.rows[0].source.execution_stats?.window_unpriced_requests)
          .not.to.exist;
        expect(view.table.sorting).to.deep.equal([{ id: 'runs', desc: true }]);
        const columns = view.table.pickerColumns.map((column) => column.id);
        expect(columns).not.to.include('tokens');
        expect(columns).not.to.include('cost');
        expect(
          view.shadowRoot!.querySelector(
            'option[value*="tokens"],option[value*="cost"]'
          )
        ).to.equal(null);
        expect(location.search).not.to.match(/cost|tokens/);
        if (frame === 'New') expect(reads).to.deep.equal([['-runs']]);
        permissions = granted;
        page = async () =>
          reply([
            summary({
              cost: 0,
              window_unpriced_requests: 0,
              token_usage: usage,
            }),
          ]);
        invalidateApiCaches('refresh');
        await getUserProfile();
        await waitUntil(() => view.rows[0]?.cost === 0);
      } finally {
        release(
          reply([
            summary({
              cost: 8,
              window_unpriced_requests: 3,
              token_usage: usage,
            }),
          ])
        );
        await pending;
      }
      await nextFrame();
      expect(view.rows[0].cost).to.equal(0);
      expect(view.rows[0].unpricedRequests).to.equal(0);
      expect(view.rows[0].tokenUsage).to.deep.equal(usage);
    });
  }

  for (const status of [200, 403]) {
    it(`keeps the newer Classic ${status} after a late refresh`, async () => {
      sinon.replace(FlowsView, 'summaryRefreshDelayMs', 0);
      const view = await mount('Classic');
      await waitUntil(() => view.rows[0]?.cost === 1.25);
      const scope = await getConsoleSnapshotScope(viewer);
      const saved = () =>
        readConsoleSnapshot<{ rows: { execution_stats: { runs: number } }[] }>(
          scope,
          'flows-summary-v2:month'
        );
      let release!: (response: Response) => void;
      page = () => new Promise((resolve) => (release = resolve));
      void view.refreshExecutions();
      await waitUntil(() => !!release);
      // Coming back to the tab leaves the read in flight alone.
      skipTime();
      window.dispatchEvent(new Event('focus'));
      await aTimeout(300);
      expect(reads).to.have.length(2);
      await nextFrame();
      page = async () =>
        status === 403
          ? reply({ detail: 'Access denied' }, status)
          : reply([summary({ runs: 5, cost: null, token_usage: null })]);
      void view.refreshExecutions();
      await waitUntil(() =>
        status === 403 ? !view.rows.length : view.rows[0]?.runs === 5
      );
      release(reply([summary({ cost: 9, token_usage: usage })]));
      await nextFrame();
      expect(reads).to.have.length(3);
      if (status === 403) {
        expect(view.rows).to.be.empty;
        expect(saved()).to.be.null;
        expect(view.shadowRoot!.textContent).to.include(
          'Access to flows is unavailable'
        );
      } else {
        expect(view.rows[0].runs).to.equal(5);
        expect(view.rows[0].cost).to.be.null;
        expect(view.rows[0].tokenUsage).to.be.null;
        expect(saved()?.rows[0].execution_stats.runs).to.equal(5);
      }
    });
  }

  it('does not share an identical Classic window across profiles', async () => {
    sinon.useFakeTimers({ toFake: ['Date'] });
    const loads = sinon.spy(FlowsView.prototype, 'loadData');
    const windows: URL[] = [];
    let release!: (response: Response) => void;
    page = async (url) => {
      windows.push(url);
      if (windows.length === 1)
        return new Promise<Response>((resolve) => (release = resolve));
      return reply({ detail: 'Access denied' }, 403);
    };
    const original = await mount('Classic');
    await waitUntil(() => !!release);
    expect(currentUserProfile()?.permissions).to.deep.equal(granted);
    original.remove();
    stop?.();
    permissions = viewer;
    invalidateUserProfileCache();
    const view = await mount('Classic');
    await waitUntil(() => reads.length === 2, 'independent summary read');
    expect(currentUserProfile()?.permissions).to.deep.equal(viewer);
    expect(windows[0].searchParams.get('stats_since')).to.be.ok;
    expect(windows[1].href).to.equal(windows[0].href);

    function expectRefused(): void {
      expect(reads).to.have.length(2);
      expect(view.rows).to.be.empty;
      expect(view.shadowRoot!.textContent).to.include(
        'Could not load your flows'
      );
    }

    // The replacement must settle while the original request is still in flight.
    await loads.secondCall.returnValue;
    await view.updateComplete;
    expectRefused();
    release(reply([summary({ cost: 9, token_usage: usage })]));
    await loads.firstCall.returnValue;
    await view.updateComplete;
    expect(original.rows).to.be.empty;
    expectRefused();
  });

  it('offers retry when a refresh overtakes a saved Classic list read and both fail', async () => {
    sinon.replace(FlowsView, 'summaryRefreshDelayMs', 0);
    const first = await mount('Classic');
    await waitUntil(() => first.rows[0]?.cost === 1.25);
    first.remove();
    stop?.();
    let release!: (response: Response) => void;
    page = () => new Promise((resolve) => (release = resolve));
    const view = await mount('Classic');
    await waitUntil(() => !!release && view.rows[0]?.runs === 2);
    page = async () => reply({}, 503);
    void view.refreshExecutions();
    await waitUntil(() => reads.length === 3);
    release(reply({}, 503));
    await nextFrame();
    expect(view.rows[0].runs).to.equal(2);
    expect(view.rows[0].cost).to.be.null;
    expect(view.shadowRoot!.textContent).to.include(
      'Showing saved flows. Refresh failed.'
    );
    expect(view.shadowRoot!.textContent).to.include('Try again');
  });

  it('keeps the Classic sample fallback only for legacy omissions', async () => {
    localStorage.setItem('preloop.flows.view_mode', 'cards');
    page = async () =>
      reply([
        { id: 'flow-1', name: 'Private', execution_stats: null },
        { id: 'flow-2', name: 'Legacy' },
      ]);
    const view = await mount('Classic');
    await waitUntil(() => view.rows.length === 2);
    view['executions'] = ['flow-1', 'flow-2'].map((flow_id) => ({
      id: 'sample-' + flow_id,
      flow_id,
      start_time: new Date().toISOString(),
      status: 'FAILED',
    }));
    await view.updateComplete;
    expect(view.rows[0].lastRun).to.equal(null);
    expect(view.rows[1].lastRun?.id).to.equal('sample-flow-2');
    expect(view.shadowRoot!.textContent).to.include('Last run unavailable');
    expect(view.shadowRoot!.querySelector('a[href*="sample-flow-1"]')).to.equal(
      null
    );
    expect(view.shadowRoot!.querySelector('a[href*="sample-flow-2"]')).to.exist;
  });

  it('restores only counts from a Classic snapshot predating usage checks', async () => {
    const scope = await getConsoleSnapshotScope(['view_flows']);
    writeConsoleSnapshot(scope, 'flows-summary-v1:month', {
      rows: [
        summary({ cost: 9, window_unpriced_requests: 1, token_usage: usage }),
      ],
      total: 1,
    });
    let release!: (response: Response) => void;
    page = () => new Promise((resolve) => (release = resolve));
    const view = await mount('Classic');
    await waitUntil(() => !!release && view.rows[0]?.runs === 2);
    try {
      expect(view.rows[0]).to.include({
        cost: null,
        tokenUsage: null,
        failed: 1,
      });
      expect(view.rows[0].unpricedRequests).not.to.exist;
      expect(readConsoleSnapshot(scope, 'flows-summary-v1:month')).to.be.null;
      const saved = readConsoleSnapshot(scope, 'flows-summary-v2:month');
      expect(saved).to.exist;
      expect(JSON.stringify(saved)).not.to.match(/cost|token_usage|unpriced/);
    } finally {
      release(reply([summary({ cost: 2, token_usage: usage })]));
    }
    await waitUntil(() => view.rows[0]?.cost === 2);
  });

  it('keeps current counts ahead of a later legacy write and clears both on refusal', async () => {
    const scope = await getConsoleSnapshotScope(viewer);
    const current = 'flows-summary-v2:month';
    const old = 'flows-summary-v1:month';
    writeConsoleSnapshot(scope, current, {
      rows: [summary({ runs: 5 })],
      total: 1,
    });
    const stale = {
      rows: [summary({ cost: 9, token_usage: usage })],
      total: 1,
    };
    writeConsoleSnapshot(scope, old, stale);
    let release!: (response: Response) => void;
    page = () => new Promise((resolve) => (release = resolve));
    const view = await mount('Classic');
    await waitUntil(() => !!release && view.rows.length === 1);
    try {
      expect(view.rows[0]).to.include({
        runs: 5,
        cost: null,
        tokenUsage: null,
      });
      expect(readConsoleSnapshot(scope, old)).to.be.null;
      writeConsoleSnapshot(scope, old, stale);
    } finally {
      release(reply({}, 403));
    }
    await waitUntil(() => !view.rows.length);
    for (const key of [old, current])
      expect(readConsoleSnapshot(scope, key)).to.be.null;
  });

  it('displays a measured zero for both fields without inventing missing usage', async () => {
    page = async () =>
      reply([
        summary({ cost: 0, token_usage: { total_tokens: 0 } }),
        { ...summary({}), id: 'flow-2' },
      ]);
    const view = await mount('Classic');
    await waitUntil(() => view.rows.length === 2);
    await nextFrame();
    const rows = view.shadowRoot!.querySelectorAll('tr.flow-row');
    expect(rows[0].textContent).to.include('$0.00');
    expect(
      rows[0].querySelectorAll('td.numeric')[2].textContent?.trim()
    ).to.equal('0');
    expect(rows[1].textContent).not.to.include('$0.00');
  });

  it('keeps a general paged 403 terminal even on an old usage URL', async () => {
    history.replaceState(null, '', '/console/flows?sort=-cost');
    page = async () => reply({ detail: 'Access denied' }, 403);
    const view = await mount('New');
    await waitUntil(() =>
      view.shadowRoot!.textContent?.includes('Access to flows is unavailable')
    );
    expect(reads).to.deep.equal([['-cost']]);
  });
});
