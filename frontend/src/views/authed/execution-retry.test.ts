import { setViewport } from '@web/test-runner-commands';
import { expect, nextFrame, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches, invalidateUserProfileCache } from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { resetConfirmDialogForTests } from '../../components/confirm-dialog';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import './flow-execution-view';
import './flow-executions-view';
import { reachMenu } from '../../test-helpers/reach-menu';

const paths = {
  list: '/console/flows/executions',
  detail: '/console/flows/executions/run',
  group: '/console/runs',
  case: '/console/runs/run?step=repair',
};
type Entry = keyof typeof paths;
const entries = Object.keys(paths) as Entry[];
const refusal = 'The pull request closed or its branch or commit changed.';

describe('Stopped repair', () => {
  let view: HTMLElement;
  let cache: ConsoleReadCache;
  let writes: string[];
  let messages: string[];
  let permissions: string[];
  let mode: 'missing' | 'unset' | 'explicit';
  let responseStatus: number;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'inert');
    writes = [];
    mode = 'explicit';
    responseStatus = 409;
    messages = [];
    permissions = ['view_flows', 'execute_flows'];
    cache = new ConsoleReadCache({
      account: 'account',
      person: 'member',
      effectivePerson: 'member',
      scope: 'account',
      accessRevision: '1',
    });
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(unifiedWebSocketManager, 'onStateChange').returns(() => {});
  });

  afterEach(() => {
    view?.remove();
    resetConfirmDialogForTests();
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    sinon.restore();
    invalidateApiCaches();
    localStorage.clear();
    history.replaceState(null, '', '/');
  });

  async function mount(
    entry: Entry,
    status: string,
    reason: string
  ): Promise<ShadowRoot> {
    const enabled = entry === 'group' || entry === 'case';
    const detail = entry === 'detail' || entry === 'case';
    if (mode === 'explicit') setNewConsoleForTest(enabled);
    if (mode !== 'missing') setConsoleSession({ enabled, cache, permissions });
    history.replaceState(null, '', paths[entry]);
    const flow = { id: 'flow', name: 'Documentation review', is_enabled: true };
    const run = {
      id: 'run',
      flow_id: flow.id,
      flow_name: flow.name,
      status,
      resume_of: 'publisher',
      start_time: '2026-01-02T10:00:00Z',
      end_time: '2026-01-02T10:01:00Z',
      failure_category: null,
    };
    const row = {
      ...run,
      retry_kind: 'manual_repair',
      repair_stop_reason: reason,
    };
    const continuation = {
      thread_id: 'thread',
      state: 'stopped',
      stop_reason: reason,
      repair_turns: 2,
      max_turns: 2,
      pending_feedback: 1,
      head_sha: 'unchanged',
      expires_at: '2026-01-03T10:00:00Z',
      estimated_cost: 76.54,
    };
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const path = new URL(String(input), location.origin).pathname;
      if ((init?.method ?? 'GET') !== 'GET') {
        writes.push(`${init?.method} ${path}${init?.body ? ' with body' : ''}`);
        return Response.json({ detail: refusal }, { status: responseStatus });
      }
      if (path.endsWith('/auth/users/me'))
        return Response.json({
          id: 'member',
          account_id: 'account',
          permissions,
        });
      if (path.endsWith('/tree'))
        return Response.json({
          execution_id: run.id,
          root_execution_id: run.id,
          execution: run,
          executions: [],
          rollup: {
            total: 0,
            by_status: {},
            completed: 0,
            total_tokens: 0,
            total_estimated_cost: 0,
            total_tool_calls: 0,
          },
          truncated: false,
        });
      if (path.endsWith('/evidence-status'))
        return Response.json({ execution_id: run.id, status: 'unavailable' });
      if (path.endsWith('/flows/summary')) return Response.json([flow]);
      if (path.endsWith('/flows/flow')) return Response.json(flow);
      if (path.endsWith('/flows/executions')) return Response.json([row]);
      if (path.endsWith('/flows/executions/run'))
        return Response.json({
          ...run,
          trigger_event_details: {
            type: 'implementation_feedback',
            _resume: { thread_id: 'thread', resume_root: 'publisher' },
          },
          result: { continuation },
          logs: [],
          mcp_usage_logs: [],
        });
      if (path.endsWith('/runs/groups'))
        return Response.json({
          as_of: '2026-01-03T00:00:00Z',
          items: [
            {
              key: 'flow',
              label: flow.name,
              runs: 1,
              failed: 1,
              affected_flows: 1,
              latest: null,
              estimated_cost_usd: null,
              priced_runs: null,
            },
          ],
          next_cursor: null,
        });
      if (path.endsWith('/count'))
        return Response.json({
          matched: 1,
          total: 1,
          groups: { flow: 1, outcome: 1, cause: 1 },
        });
      if (path.endsWith('/flow/runs'))
        return Response.json({
          items: [
            { ...row, outcome: 'failed', can_retry: true, can_stop: false },
          ],
          next_cursor: null,
        });
      if (path.endsWith('/cases/run/run'))
        return Response.json({
          ...run,
          kind: 'run',
          can_retry: true,
          can_stop: false,
          retry_kind: 'manual_repair',
          cost: null,
          attempts: [],
          links: [],
          publications: [],
          publication_verified: false,
          record: {
            can_open: false,
            events: [],
            retention_days: 7,
            retention_class: 'evidence',
          },
        });
      if (path.endsWith('/logs') || path.endsWith('/gateway-events'))
        return Response.json({ logs: [], events: [], source: 'database' });
      return Response.json([], { status: 200 });
    });
    view = document.createElement(
      detail ? 'flow-execution-view' : 'flow-executions-view'
    );
    if (detail) view.setAttribute('executionId', 'run');
    view.addEventListener('show-toast', (e) =>
      messages.push((e as CustomEvent).detail.message)
    );
    document.body.append(view);
    const root = view.shadowRoot!;
    if (entry !== 'group') return root;
    await waitUntil(() => root.querySelector('console-runs-page'));
    const pane = root.querySelector('console-runs-page')!.shadowRoot!;
    await waitUntil(() => pane.querySelector('button.toggle'));
    pane.querySelector<HTMLButtonElement>('button.toggle')!.click();
    await waitUntil(() => pane.querySelector('.member .menu button'));
    pane.querySelector<HTMLButtonElement>('.member .menu button')!.click();
    return pane;
  }

  function retry(root: ShadowRoot, entry: Entry): HTMLElement | null {
    if (entry === 'case' || entry === 'group')
      return (
        Array.from(
          root.querySelectorAll<HTMLElement>(
            '.menu-list button, sl-button[slot=actions]'
          )
        ).find((el) => el.textContent?.trim() === 'Retry run') ?? null
      );
    return (
      root
        .querySelector('resource-actions')
        ?.shadowRoot?.querySelector<HTMLElement>(
          '[data-action=retry]:not([disabled])'
        ) ?? null
    );
  }

  async function ask(
    entry: Entry,
    status = 'FAILED',
    reason = 'repair_runtime_failed'
  ): Promise<ShadowRoot> {
    const root = await mount(entry, status, reason);
    await waitUntil(async () => {
      await reachMenu(root.querySelector('resource-actions'));
      return retry(root, entry);
    }, 'manual retry not offered');
    expect(root.textContent).not.to.include('Fix and run again');
    expect(root.querySelector('run-repair[open]')).to.equal(null);
    if (entry === 'case') {
      expect(
        root
          .querySelector('resource-actions')
          ?.shadowRoot?.querySelector('[data-action=retry]')
      ).to.equal(null);
      expect(root.textContent).not.to.include('76.54');
    }
    const button = retry(root, entry)!;
    button.click();
    button.click();
    await waitUntil(() =>
      document
        .querySelector('confirm-dialog')
        ?.shadowRoot?.querySelector('sl-dialog[open]')
    );
    expect(writes).to.deep.equal([]);
    return document.querySelector('confirm-dialog')!.shadowRoot!;
  }

  for (const entry of ['list', 'detail', 'case'] as const) {
    it(`${entry} has no enabled retry without execute rights`, async () => {
      permissions = ['view_flows'];
      const root = await mount(entry, 'FAILED', 'turn_budget_exhausted');
      await waitUntil(() => root.querySelector('resource-actions'));
      await nextFrame();
      await reachMenu(root.querySelector('resource-actions'));
      expect(retry(root, entry)).to.equal(null);
      expect(root.querySelector('run-repair[open]')).to.equal(null);
      expect(writes).to.deep.equal([]);
    });
  }

  it('keeps the confirmed POST on the selected retry endpoint', async () => {
    const dialog = await ask('group');
    dialog
      .querySelector<HTMLElement>('[data-testid=confirm-dialog-confirm]')!
      .click();
    await waitUntil(() => writes.length === 1);
    const calls = (window.fetch as sinon.SinonStub).getCalls();
    const posts = calls.filter((call) => call.args[1]?.method === 'POST');
    expect(posts).to.have.length(1);
    expect(posts[0]!.args[1].redirect).to.equal('error');
  });

  it('drops a grouped attempt when the member list closes', async () => {
    const dialog = await ask('group');
    const pane =
      view.shadowRoot!.querySelector('console-runs-page')!.shadowRoot!;
    pane.querySelector<HTMLButtonElement>('button.toggle')!.click();
    dialog
      .querySelector<HTMLElement>('[data-testid=confirm-dialog-confirm]')!
      .click();
    await nextFrame();
    expect(writes).to.deep.equal([]);
  });

  for (const entry of ['list', 'detail'] as const) {
    for (const renewed of [true, false]) {
      it(`rechecks an expired Classic ${entry} grant (renewed ${renewed})`, async () => {
        mode = 'missing';
        const dialog = await ask(entry);
        invalidateUserProfileCache();
        if (!renewed) permissions = ['view_flows'];
        const reads = () =>
          (window.fetch as sinon.SinonStub)
            .getCalls()
            .filter((call) => String(call.args[0]).endsWith('/auth/users/me'))
            .length;
        const before = reads();
        dialog
          .querySelector<HTMLElement>('[data-testid=confirm-dialog-confirm]')!
          .click();
        await waitUntil(() => reads() > before);
        await nextFrame();
        expect(writes).to.deep.equal(
          renewed ? ['POST /api/v1/flows/executions/run/retry'] : []
        );
      });
    }

    for (const choice of ['missing', 'unset'] as const) {
      it(`keeps Classic ${entry} retry with preferences ${choice}`, async () => {
        mode = choice;
        const dialog = await ask(entry);
        dialog
          .querySelector<HTMLElement>('[data-testid=confirm-dialog-confirm]')!
          .click();
        await waitUntil(() => writes.length === 1);
        expect(writes).to.deep.equal([
          'POST /api/v1/flows/executions/run/retry',
        ]);
      });
    }

    it(`refuses a stale ${entry} selection`, async () => {
      const dialog = await ask(entry);
      if (entry === 'detail') view.setAttribute('executionId', 'another');
      else
        await (
          view as import('./flow-executions-view').FlowExecutionsView
        ).loadExecutions();
      dialog
        .querySelector<HTMLElement>('[data-testid=confirm-dialog-confirm]')
        ?.click();
      await nextFrame();
      expect(writes).to.deep.equal([]);
    });

    it(`refuses a narrowed ${entry} permission list`, async () => {
      const dialog = await ask(entry);
      permissions.splice(1);
      dialog
        .querySelector<HTMLElement>('[data-testid=confirm-dialog-confirm]')!
        .click();
      await nextFrame();
      expect(writes).to.deep.equal([]);
    });
  }

  for (const entry of entries) {
    it(`${entry} refuses a renewed grant without execute on the same cache`, async () => {
      const dialog = await ask(entry);
      setConsoleSession({
        enabled: entry === 'group' || entry === 'case',
        cache,
        permissions: ['view_flows'],
      });
      dialog
        .querySelector<HTMLElement>('[data-testid=confirm-dialog-confirm]')!
        .click();
      await nextFrame();
      expect(writes).to.deep.equal([]);
    });

    it(`${entry} sends only once on a 401 after an unchanged grant renewal`, async () => {
      responseStatus = 401;
      const dialog = await ask(entry);
      setConsoleSession({
        enabled: entry === 'group' || entry === 'case',
        cache,
        permissions: [...permissions],
      });
      dialog
        .querySelector<HTMLElement>('[data-testid=confirm-dialog-confirm]')!
        .click();
      await waitUntil(() => writes.length > 0);
      await nextFrame();
      expect(writes).to.deep.equal(['POST /api/v1/flows/executions/run/retry']);
    });

    it(`${entry} ignores a changed login before confirmation`, async () => {
      const dialog = await ask(entry);
      localStorage.setItem('accessToken', 'other-inert');
      dialog
        .querySelector<HTMLElement>('[data-testid=confirm-dialog-confirm]')!
        .click();
      await nextFrame();
      expect(writes).to.deep.equal([]);
    });
    for (const status of ['FAILED', 'TIMED_OUT']) {
      for (const reason of ['repair_runtime_failed', 'turn_budget_exhausted']) {
        it(`${entry} confirms once for ${status} ${reason}`, async () => {
          if (reason === 'turn_budget_exhausted') permissions.push('view_cost');
          const dialog = await ask(entry, status, reason);
          expect(dialog.textContent).to.include(
            'Retry once on the same pull request'
          );
          expect(dialog.textContent).to.include('normal spending limits');
          expect(dialog.textContent).to.include(
            'leaves automatic turns unchanged'
          );
          const button = dialog.querySelector<HTMLElement>(
            '[data-testid=confirm-dialog-confirm]'
          )!;
          button.click();
          button.click();
          await waitUntil(
            () =>
              messages.includes(refusal) ||
              view.shadowRoot
                ?.querySelector('console-runs-page')
                ?.shadowRoot?.textContent?.includes(refusal),
            'expected the controller refusal'
          );
          expect(writes).to.deep.equal([
            'POST /api/v1/flows/executions/run/retry',
          ]);
        });
      }
    }
    it(`${entry} honours cancellation`, async () => {
      const dialog = await ask(entry);
      dialog.querySelector<HTMLElement>('.cancel')!.click();
      await nextFrame();
      expect(writes).to.deep.equal([]);
    });
    it(`${entry} drops the prompt on scope loss`, async () => {
      const dialog = await ask(entry);
      cache.dispose();
      dialog
        .querySelector<HTMLElement>('[data-testid=confirm-dialog-confirm]')
        ?.click();
      await nextFrame();
      expect(writes).to.deep.equal([]);
    });
  }
  it('keeps the detail retry control reachable on a phone', async () => {
    const viewport = { width: window.innerWidth, height: window.innerHeight };
    try {
      await setViewport({ width: 390, height: 844 });
      const root = await mount('detail', 'TIMED_OUT', 'repair_runtime_failed');
      await waitUntil(() => retry(root, 'detail'));
      await new Promise((resolve) => requestAnimationFrame(resolve));
      await new Promise((resolve) => requestAnimationFrame(resolve));
      const header = view.shadowRoot!.querySelector('view-header')!;
      const title = header.shadowRoot!.querySelector('h1')!;
      const host = header.querySelector('.header-actions resource-actions')!;
      const trigger = host.shadowRoot!.querySelector<HTMLElement>(
        'sl-button[data-action=retry],sl-button[slot=trigger]'
      )!;
      const rect = trigger.getBoundingClientRect();
      const bounds = host.getBoundingClientRect();
      expect(bounds.top).to.be.at.least(title.getBoundingClientRect().bottom);
      expect(rect.width).to.be.greaterThan(32);
      expect(rect.left).to.be.at.least(bounds.left - 1);
      expect(rect.right).to.be.at.most(window.innerWidth);
    } finally {
      await setViewport(viewport);
    }
  });
});
