import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import {
  getUserProfile,
  invalidateApiCaches,
  type UserProfile,
  onUserProfileRead,
} from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleReader, setConsoleSession } from '../../console-session';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import {
  getConsoleSnapshotScope,
  writeConsoleSnapshot,
} from '../../utils/console-snapshot';
import {
  getConsolePreferences,
  isNewConsole,
  resetConsolePreferencesForTest,
  setConsoleFramesAvailable,
} from '../../utils/console-preferences';
import { type FlowsView } from './flows-view';
import './flows-view';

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

function reply(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'X-Total-Count': '1', 'Content-Type': 'application/json' },
  });
}

describe('Flow list usage', () => {
  let stop: (() => void) | undefined;
  let original: string;
  let permissions: string[] | null;
  let page: (url: URL) => Promise<Response>;
  let reads: string[][];
  let choice: boolean | null | undefined;

  beforeEach(() => {
    original = location.href;
    localStorage.setItem('accessToken', 'test-only');
    localStorage.setItem('preloop.flows.view_mode', 'list');
    localStorage.setItem('preloop.console.flows.group', 'none');
    permissions = granted;
    reads = [];
    page = async () => reply([summary({ cost: 1.25, token_usage: usage })]);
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
      if (url.pathname.endsWith('/flows/summary')) {
        if (url.searchParams.get('limit') === '0') return reply([]);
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
          reply([summary({ runs: 5, cost: 9, token_usage: usage })]);
        invalidateApiCaches('refresh');
        await view.updateComplete;
        expect(view.rows[0]).to.include({ cost: null, tokenUsage: null });
        await getUserProfile();
        await waitUntil(() => view.rows[0]?.runs === 5);
        expect(view.rows[0]).to.include({ cost: null, tokenUsage: null });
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
        page = async () => reply([summary({ cost: 0, token_usage: usage })]);
        invalidateApiCaches('refresh');
        await getUserProfile();
        await waitUntil(() => view.rows[0]?.cost === 0);
      } finally {
        release(reply([summary({ cost: 8, token_usage: usage })]));
        await pending;
      }
      await nextFrame();
      expect(view.rows[0].cost).to.equal(0);
      expect(view.rows[0].tokenUsage).to.deep.equal(usage);
    });
  }

  it('restores only counts from a Classic snapshot predating usage checks', async () => {
    const scope = await getConsoleSnapshotScope(['view_flows']);
    writeConsoleSnapshot(scope, 'flows-summary-v1:month', {
      rows: [summary({ cost: 9, token_usage: usage })],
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
    } finally {
      release(reply([summary({ cost: 2, token_usage: usage })]));
    }
    await waitUntil(() => view.rows[0]?.cost === 2);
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
