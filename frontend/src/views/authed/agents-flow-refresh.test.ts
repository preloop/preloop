import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import {
  type FlowSummary,
  invalidateApiCaches,
  invalidateUserProfileCache,
} from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import {
  getConsoleSnapshotScope,
  readConsoleSnapshot,
  writeConsoleSnapshot,
} from '../../utils/console-snapshot';
import type { AgentsView } from './agents-view';
import './agents-view';

function flow(
  amount: number
): Pick<FlowSummary, 'id' | 'name' | 'execution_stats'> {
  return {
    id: 'flow',
    name: 'Scheduled check',
    execution_stats: {
      total_execs: 7,
      estimated_cost: amount,
      unpriced_requests: 1,
      token_usage: { total_tokens: 123 },
    },
  };
}

describe('Classic Agents Flow refresh', () => {
  let view: AgentsView;
  let summary: () => Promise<Response>;
  let pendingPage: Promise<void> | undefined;
  let permissions: string[];
  let account: string;
  const agent = {
    id: 'agent',
    display_name: 'Managed workspace',
    agent_kind: 'custom',
    lifecycle_state: 'active',
    managed_mcp_servers: [],
    total_requests: 3,
    estimated_cost: 0.42,
  };
  const page = (): string => view.shadowRoot!.textContent || '';

  beforeEach(async () => {
    localStorage.setItem('accessToken', 'test-only');
    localStorage.setItem('preloopAgentKindsHidden', '[]');
    localStorage.setItem('preloop.agents.view_mode', 'list');
    account = 'example';
    permissions = ['view_agents', 'view_flows', 'view_cost'];
    pendingPage = undefined;
    summary = async () => Response.json([flow(1.75)]);
    sinon.stub(unifiedWebSocketManager, 'connect').resolves();
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      expect(init?.method || 'GET').to.equal('GET');
      const url = new URL(String(input), location.origin);
      switch (url.pathname) {
        case '/api/v1/auth/users/me':
          await pendingPage;
          return Response.json({
            id: 'member',
            account_id: account,
            permissions,
          });
        case '/api/v1/agents':
          await pendingPage;
          return Response.json({ items: [agent], total: 1 });
        case '/api/v1/flows/summary':
          expect(url.searchParams.get('include_stats')).to.equal('true');
          return summary();
        case '/api/v1/agents/discovery-candidates':
          return Response.json({ items: [], total: 0 });
        case '/api/v1/agents/discovery-extensions/count':
          return Response.json({ count: 0 });
        case '/api/v1/account/gateway-usage/summary':
          return Response.json({ token_usage: { total_tokens: 300 } });
        case '/api/v1/ai-models':
          return Response.json([]);
        default:
          return Response.json({});
      }
    });
    view = await fixture<AgentsView>(html`<agents-view></agents-view>`);
    await waitUntil(() => page().includes('$1.75') && page().includes('$0.42'));
  });

  afterEach(() => {
    view?.remove();
    setConsoleSession(null);
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
  });

  it('distinguishes unavailable Flow history from zero in every presentation', async () => {
    summary = async () =>
      Response.json([
        { id: 'hidden', name: 'No history access', execution_stats: null },
        { id: 'omitted', name: 'Shared flow', execution_stats: {} },
        { id: 'idle', name: 'Idle flow', execution_stats: { total_execs: 0 } },
        {
          id: 'undated',
          name: 'Undated flow',
          execution_stats: { total_execs: 7 },
        },
        {
          id: 'dated',
          name: 'Dated flow',
          execution_stats: {
            total_execs: 2,
            last_seen_at: '2025-01-03T02:00:00Z',
          },
        },
      ]);
    await view['loadAgents']();
    const root = view.shadowRoot!;
    for (const desc of [false, true]) {
      view.agentTable.setSorting([{ id: 'requests', desc }]);
      await view.updateComplete;
      expect(view.agentTable.rows.map((row) => row.requests)).to.deep.equal(
        desc ? [7, 3, 2, 0, null, null] : [0, 2, 3, 7, null, null]
      );
      view.agentTable.setSorting([{ id: 'last_seen', desc }]);
      await view.updateComplete;
      expect(
        view.agentTable.rows.slice(0, 2).map((row) => row.id)
      ).to.deep.equal(desc ? ['dated', 'idle'] : ['idle', 'dated']);
    }
    expect(
      root
        .querySelector('tr[data-selection-id="hidden"] a')
        ?.getAttribute('href')
    ).to.equal('/console/flows/hidden');
    for (const mode of ['list', 'cards', 'canvas'] as const) {
      view['currentView'] = mode;
      await view.updateComplete;
      const selector = {
        list: 'tr[data-row]',
        cards: '.agent-card',
        canvas: '.agent-node',
      }[mode];
      const metric = (name: string, lastSeen = false): Element => {
        const node = Array.from(root.querySelectorAll(selector)).find((el) =>
          el.textContent?.includes(name)
        )!;
        if (mode === 'list')
          return node.querySelector(
            lastSeen ? '.last-seen-cell' : 'td.numeric'
          )!;
        const label = lastSeen
          ? 'Last seen'
          : mode === 'cards'
            ? 'Executions'
            : 'Execs';
        return Array.from(node.querySelectorAll('span')).find(
          (el) => el.textContent?.trim().toLowerCase() === label.toLowerCase()
        )!.nextElementSibling!;
      };
      const unavailable = metric('No history access');
      expect(unavailable.textContent).to.contain('Execution count unavailable');
      expect(
        unavailable.querySelector('[aria-hidden="true"]')?.textContent
      ).to.equal('—');
      expect(metric('Idle flow').textContent?.trim()).to.match(/^0\b/);
      for (const name of [
        'No history access',
        'Shared flow',
        'Undated flow',
        'Managed workspace',
      ]) {
        const seen = metric(name, true);
        expect(seen.textContent).to.contain('Last seen unavailable');
        expect(seen.textContent).not.to.contain('Never');
        expect(
          seen.querySelector('[aria-hidden="true"]')?.textContent
        ).to.equal('—');
      }
      expect(metric('Idle flow', true).textContent?.trim()).to.equal('Never');
      expect(metric('Dated flow', true).textContent).to.contain('2025');
    }
  });

  it('retires refused Flows before Agents finishes and skips their exit animation', async () => {
    const scope = await getConsoleSnapshotScope();
    const keys = [
      'flows-summary-v1:month',
      'flows-summary-v2:month',
      'flows-summary-v1:week',
      'flows-summary-v2:week',
    ];
    for (const key of keys) {
      writeConsoleSnapshot(scope, key, { rows: [flow(1.75)], total: 1 });
      expect(readConsoleSnapshot(scope, key)).to.exist;
    }
    const sorting = view.agentTable.sorting;
    view['currentView'] = 'canvas';
    view['exitingCanvasItems'].set('old', { ...flow(8), id: 'old' });
    view['exitingCanvasItems'].set('prior', { ...agent, id: 'prior' });
    await view.updateComplete;
    expect(page()).to.include('$8.00');
    let release!: () => void;
    pendingPage = new Promise<void>((resolve) => (release = resolve));
    summary = async () => Response.json({}, { status: 403 });
    const refresh = view['loadAgents']();
    try {
      await waitUntil(() => !page().includes('Scheduled check'));
      expect(page()).to.include('$0.42');
      expect(view.agentTable.data.some((row) => row.isFlow)).to.be.false;
      expect(
        localStorage.getItem('preloop.agents.canvas_positions')
      ).not.to.include('flow');
      for (const key of keys)
        expect(readConsoleSnapshot(scope, key)).to.equal(null);
    } finally {
      release();
      await refresh;
    }
    await view.updateComplete;
    expect([...view['exitingCanvasItems'].keys()]).to.deep.equal(['prior']);
    expect(page()).to.include('$0.42');
    expect(page()).not.to.match(/Scheduled check|subtotal/);
    expect(view['getListRows']().map((row) => row.id)).to.deep.equal(['agent']);
    expect(view.agentTable.sorting).to.deep.equal(sorting);
    expect(view['agentKinds']).to.include('flows');
    expect(JSON.stringify(readConsoleSnapshot(scope, 'agents-list-v2:all')))
      .to.include('Managed workspace')
      .and.not.include('Scheduled check');
  });

  it('retires only the refused Flow list and its pending pages', async () => {
    const cache = new ConsoleReadCache({
      account,
      person: 'member',
      effectivePerson: 'member',
      scope: 'example',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, permissions, cache });
    const page = { resource: 'flows', range: 'month' };
    const count = { resource: 'flows.count' };
    const managed = { resource: 'agents' };
    await cache.read(page, async () => [flow(1.75)]).refresh;
    await cache.read(count, async () => 1).refresh;
    await cache.read(managed, async () => [agent]).refresh;
    summary = async () => Response.json({}, { status: 503 });
    await view['loadAgents']();
    expect(cache.peek(page)?.value).to.deep.equal([flow(1.75)]);

    let release!: () => void;
    const pending = cache.read(page, async () => {
      await new Promise<void>((resolve) => (release = resolve));
      return [flow(9)];
    });
    await waitUntil(() => !!release);
    summary = async () => Response.json({ error: 'refused' }, { status: 401 });
    await view['loadAgents']();
    release();
    const result = await pending.refresh.catch((error) => error);
    expect(result.name).to.equal('AbortError');
    expect(cache.peek(page)).to.be.undefined;
    expect(cache.peek(count)).to.be.undefined;
    expect(cache.peek(managed)?.value).to.deep.equal([agent]);
  });

  it('clears saved ranges even while the current profile is revalidating', async () => {
    const scope = await getConsoleSnapshotScope();
    const key = 'flows-summary-v2:day';
    writeConsoleSnapshot(scope, key, { rows: [flow(1.75)], total: 1 });
    expect(readConsoleSnapshot(scope, key)).to.exist;
    let release!: () => void;
    invalidateUserProfileCache();
    pendingPage = new Promise<void>((resolve) => (release = resolve));
    summary = async () => Response.json({}, { status: 403 });
    const refresh = view['loadAgents']();
    try {
      await waitUntil(() => !page().includes('Scheduled check'));
      expect(page()).to.include('Managed workspace').and.not.include('$');
      expect(readConsoleSnapshot(scope, key)).to.equal(null);
    } finally {
      release();
      await refresh;
    }
  });

  it('keeps transient results, drops a final 401 and restores only permitted usage', async () => {
    summary = async () => Response.json({}, { status: 503 });
    await view['loadAgents']();
    expect(page()).to.include('$1.75');
    // A terminal error envelope passes through without an auth replay.
    summary = async () => Response.json({ error: 'refused' }, { status: 401 });
    await view['loadAgents']();
    await view.updateComplete;
    expect(page()).to.include('$0.42').and.not.include('Scheduled check');
    view['currentView'] = 'cards';
    permissions = ['view_agents', 'view_flows'];
    invalidateUserProfileCache();
    summary = async () => Response.json([flow(5)]);
    await view['loadAgents']();
    await view.updateComplete;
    expect(page())
      .to.include('Scheduled check')
      .and.not.match(/\$|subtotal/);
    const row = view['getListRows']().find((item) => item.isFlow)!;
    expect(row.requests).to.equal(7);
    expect(row.source.execution_stats).to.deep.equal({ total_execs: 7 });
    expect(row.tokenUsage).to.equal(null);
    permissions.push('view_cost');
    invalidateUserProfileCache();
    summary = async () => Response.json([flow(0)]);
    await view['loadAgents']();
    await view.updateComplete;
    expect(page())
      .to.include('$0.00')
      .and.include('subtotal')
      .and.include('$0.42');
  });

  it('ignores a delayed refusal or success after a newer authorized read', async () => {
    for (const [amount, late] of [
      [2, Response.json({}, { status: 403 })],
      [3, Response.json({}, { status: 403 })],
      [4, Response.json([flow(9)])],
    ] as const) {
      let release!: (response: Response) => void;
      summary = () => new Promise((resolve) => (release = resolve));
      const obsolete = view['loadAgents']();
      await waitUntil(() => !!release);
      // A refresh clears coalesced GETs and starts a new load on the mounted view.
      summary = async () => Response.json([flow(amount)]);
      if (amount === 3) account = 'another';
      invalidateApiCaches('refresh');
      await waitUntil(() => page().includes(`$${amount}.00`));
      const scope = await getConsoleSnapshotScope();
      const key = 'flows-summary-v2:day';
      const snapshot = { rows: [flow(amount)], total: 1 };
      writeConsoleSnapshot(scope, key, snapshot);
      release(late);
      await obsolete;
      expect(readConsoleSnapshot(scope, key)).to.deep.equal(snapshot);
      await view.updateComplete;
      expect(page()).to.include(`$${amount}.00`).and.not.include('$9.00');
    }
  });
});
