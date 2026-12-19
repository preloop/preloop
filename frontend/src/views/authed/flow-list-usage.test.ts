import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import {
  currentUserProfile,
  getUserProfile,
  invalidateApiCaches,
  invalidateUserProfileCache,
  onUserProfileRead,
} from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleReader, setConsoleSession } from '../../console-session';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import {
  getConsoleSnapshotScope,
  readConsoleSnapshot,
} from '../../utils/console-snapshot';
import { FlowsView } from './flows-view';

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

function reply(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'X-Total-Count': '1', 'Content-Type': 'application/json' },
  });
}

describe('Flow list usage', () => {
  let stop: (() => void) | undefined;
  let original: string;
  let permissions: string[] | null | undefined;
  let page: (url: URL) => Promise<Response>;
  let reads: string[][];

  beforeEach(() => {
    original = location.href;
    localStorage.setItem('accessToken', 'test-only');
    localStorage.setItem('preloop.flows.view_mode', 'list');
    permissions = granted;
    reads = [];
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
      if (url.pathname.endsWith('/auth/users/me'))
        return reply({ id: 'member', account_id: 'account', permissions });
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
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
  });

  function session(): void {
    const cache = new ConsoleReadCache({
      account: 'account',
      person: 'member',
      effectivePerson: 'member',
      scope: 'example',
      accessRevision: String(permissions),
    });
    setConsoleSession({
      enabled: true,
      cache,
      permissions: permissions ?? null,
    });
  }

  async function mount(paged: boolean): Promise<FlowsView> {
    setConsoleReader(await getUserProfile());
    if (paged) {
      session();
      stop = onUserProfileRead(session);
    }
    return fixture<FlowsView>(html`<flows-view></flows-view>`);
  }

  for (const paged of [false, true]) {
    const frame = paged ? 'paged' : 'Classic';
    it(`${frame} preserves missing fields, withheld usage and approved zero`, async () => {
      permissions = null;
      page = async () =>
        reply([
          summary({ cost: 0, token_usage: usage }),
          { ...summary({ cost: null, token_usage: null }), id: 'flow-2' },
          { ...summary({}), id: 'flow-3' },
        ]);
      const view = await mount(paged);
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
      const view = await mount(paged);
      await waitUntil(() => view.rows.length === 2);
      const [unpriced, hidden] = view.rows;
      expect(unpriced.unpricedRequests).to.equal(1);
      expect(unpriced.cost).to.equal(null);
      expect(hidden.runs).to.equal(null);
      expect(hidden.cost).to.equal(null);
      expect(hidden.unpricedRequests).to.equal(null);
    });

    it(`${frame} drops usage and secondary sorting on reduction`, async () => {
      history.replaceState(null, '', '?sort=-runs,cost,-tokens');
      const view = await mount(paged);
      await waitUntil(() => view.rows[0]?.cost === 1.25);
      permissions = viewer;
      reads = [];
      invalidateUserProfileCache();
      setConsoleReader(await getUserProfile());
      await nextFrame();
      await waitUntil(() => view.rows[0]?.runs === 2);
      expect(view.rows[0].cost).to.equal(null);
      expect(view.rows[0].tokenUsage).to.equal(null);
      expect(view.table.sorting).to.deep.equal([{ id: 'runs', desc: true }]);
      expect(location.search).not.to.match(/cost|tokens/);
      const columns = view.table.pickerColumns.map((column) => column.id);
      expect(columns).not.to.include('tokens');
      expect(columns).not.to.include('cost');
      expect(
        view.shadowRoot!.querySelector(
          'option[value*="tokens"],option[value*="cost"]'
        )
      ).to.equal(null);
      if (paged) expect(reads).to.deep.equal([['-runs']]);
    });

    it(`${frame} withdraws both values during renewal and rejects a late read`, async () => {
      const view = await mount(paged);
      await waitUntil(() => view.rows[0]?.cost === 1.25);
      expect(view.rows[0].unpricedRequests).to.equal(1);
      let release!: (response: Response) => void;
      page = () => new Promise((resolve) => (release = resolve));
      const pending = paged ? view.refreshExecutions() : view.loadData();
      await waitUntil(() => !!release);
      permissions = viewer;
      page = async () =>
        reply([
          summary({ cost: 9, window_unpriced_requests: 2, token_usage: usage }),
        ]);
      invalidateApiCaches('refresh');
      expect(view.rows).to.be.empty;
      await waitUntil(() => view.rows[0]?.runs === 2);
      expect(view.rows[0].cost).to.equal(null);
      expect(view.rows[0].tokenUsage).to.equal(null);
      expect(view.rows[0].unpricedRequests).to.equal(null);
      permissions = granted;
      page = async () =>
        reply([
          summary({ cost: 0, window_unpriced_requests: 0, token_usage: usage }),
        ]);
      invalidateApiCaches('refresh');
      await waitUntil(() => view.rows[0]?.cost === 0);
      release(
        reply([
          summary({ cost: 8, window_unpriced_requests: 3, token_usage: usage }),
        ])
      );
      await pending;
      await nextFrame();
      expect(view.rows[0].cost).to.equal(0);
      expect(view.rows[0].unpricedRequests).to.equal(0);
      expect(view.rows[0].tokenUsage).to.deep.equal(usage);
    });

    it(`${frame} makes no list read without view access`, async () => {
      permissions = [];
      const view = await mount(paged);
      await nextFrame();
      expect(reads).to.be.empty;
      expect(view.shadowRoot!.textContent).to.include(
        'Access to flows is unavailable'
      );
    });
  }

  for (const status of [200, 403]) {
    it(`keeps the newer Classic ${status} after a late focus refresh`, async () => {
      sinon.replace(FlowsView, 'summaryRefreshDelayMs', 0);
      const view = await mount(false);
      await waitUntil(() => view.rows[0]?.cost === 1.25);
      const scope = await getConsoleSnapshotScope(viewer);
      const saved = () =>
        readConsoleSnapshot<{ rows: { execution_stats: { runs: number } }[] }>(
          scope,
          'flows-summary-v2:month'
        );
      let release!: (response: Response) => void;
      page = () => new Promise((resolve) => (release = resolve));
      window.dispatchEvent(new Event('focus'));
      await waitUntil(() => !!release);
      // Separate rolling windows, as on two returns to the tab.
      await nextFrame();
      page = async () =>
        status === 403
          ? reply({ detail: 'Access denied' }, status)
          : reply([summary({ runs: 5, cost: null, token_usage: null })]);
      window.dispatchEvent(new Event('focus'));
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
    const original = await mount(false);
    await waitUntil(() => !!release);
    expect(currentUserProfile()?.permissions).to.deep.equal(granted);
    original.remove();
    permissions = viewer;
    invalidateUserProfileCache();
    const view = await mount(false);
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

  it('offers retry when a focus refresh overtakes a saved Classic list read and both fail', async () => {
    sinon.replace(FlowsView, 'summaryRefreshDelayMs', 0);
    const first = await mount(false);
    await waitUntil(() => first.rows[0]?.cost === 1.25);
    first.remove();
    let release!: (response: Response) => void;
    page = () => new Promise((resolve) => (release = resolve));
    const view = await mount(false);
    await waitUntil(() => !!release && view.rows[0]?.runs === 2);
    page = async () => reply({}, 503);
    window.dispatchEvent(new Event('focus'));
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

  it('does not save Classic usage or restore a held reply on a later grant', async () => {
    const view = await mount(false);
    await waitUntil(() => view.rows[0]?.cost === 1.25);
    const saved = Object.values(localStorage).find((value) =>
      value.includes('flow-1')
    );
    expect(saved).to.be.a('string');
    expect(saved).not.to.match(/1\.25|total_tokens|unpriced_requests/);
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
    const view = await mount(false);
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
    history.replaceState(null, '', '?sort=-cost');
    page = async () => reply({ detail: 'Access denied' }, 403);
    const view = await mount(true);
    await waitUntil(() =>
      view.shadowRoot!.textContent?.includes('Access to flows is unavailable')
    );
    expect(reads).to.deep.equal([['-cost']]);
  });

  it('recovers a paged usage URL only on a specific ordering refusal', async () => {
    history.replaceState(null, '', '?sort=-tokens,flow');
    page = async (url) =>
      url.searchParams.has('sort', '-tokens')
        ? reply({ detail: 'Cost access required' }, 403)
        : reply([summary({ cost: null, token_usage: null })]);
    const view = await mount(true);
    await waitUntil(() => view.rows[0]?.runs === 2);
    expect(reads).to.deep.equal([['-tokens', 'flow'], ['flow']]);
    expect(view.rows[0].cost).to.equal(null);
    expect(location.search).not.to.include('tokens');
    expect(view.table.headers.map((h) => h.column.id)).not.to.include('cost');
  });
});
