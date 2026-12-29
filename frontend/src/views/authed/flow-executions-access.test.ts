import { expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import {
  ApiError,
  getFlowExecutionsPage,
  invalidateApiCaches,
  invalidateUserProfileCache,
} from '../../api';
import {
  confirmDialog,
  resetConfirmDialogForTests,
} from '../../components/confirm-dialog';
import type { ResourceActions } from '../../components/resource-actions';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { Router } from '../../router';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import { FLOW_EXECUTION_FILTERS_KEY } from '../../utils/list-filters';
import './flow-executions-view';
import type { FlowExecutionsView } from './flow-executions-view';
import { reachMenu } from '../../test-helpers/reach-menu';

const flowId = '00000000-0000-4000-8000-000000000001';
const runId = '00000000-0000-4000-8000-000000000002';
const path = `/console/flows/executions?flow_id=${flowId}&range=all`;
const name = 'Documentation check';
const response = (status: number): Response =>
  Response.json({ detail: 'Unavailable' }, { status });

describe('execution list refresh', () => {
  let view: FlowExecutionsView;
  let root: ShadowRoot;
  let page: () => Response | Promise<Response>;
  let summary: () => Response | Promise<Response>;
  let account: () => Response | Promise<Response>;
  let permissions: string[];
  let reads: URL[];
  let writes: string[];
  let subscriptions: Set<unknown>;

  function session(account: string): void {
    setConsoleSession({
      enabled: false,
      permissions: ['view_flows'],
      cache: new ConsoleReadCache({
        person: 'person',
        effectivePerson: 'member',
        account,
        scope: 'scope',
        accessRevision: 'view_flows',
      }),
    });
  }

  function rows(label = name, status = 'RUNNING'): Response {
    return Response.json(
      [
        {
          id: runId,
          flow_id: flowId,
          flow_name: label,
          status,
          start_time: '2026-03-10T10:00:00Z',
          created_at: '2026-03-10T10:00:00Z',
          updated_at: '2026-03-10T10:01:00Z',
        },
      ],
      { headers: { 'X-Total-Count': '75' } }
    );
  }

  beforeEach(() => {
    localStorage.clear();
    localStorage.setItem('accessToken', 'inert');
    history.replaceState({}, '', path);
    permissions = ['view_flows'];
    invalidateUserProfileCache();
    reads = [];
    writes = [];
    subscriptions = new Set();
    sinon.stub(Router, 'go');
    sinon
      .stub(unifiedWebSocketManager, 'subscribe')
      .callsFake((_, listener) => {
        subscriptions.add(listener);
        return () => subscriptions.delete(listener);
      });
    page = () => rows();
    summary = () => Response.json([{ id: flowId, name }]);
    account = () => Response.json({ default_runner_pool: 'pool-a' });
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const url = new URL(String(input), location.origin);
      if ((init?.method ?? 'GET') !== 'GET') {
        writes.push(url.pathname);
        throw new Error('Unexpected write');
      }
      if (url.pathname.endsWith('/auth/users/me'))
        return Response.json({
          id: 'member',
          account_id: 'first',
          permissions,
        });
      if (url.pathname.endsWith('/flows/executions')) {
        reads.push(url);
        return page();
      }
      if (url.pathname.endsWith('/flows/summary')) return summary();
      if (url.pathname.endsWith('/account/details')) return account();
      return response(404);
    });
    view = document.createElement('flow-executions-view') as FlowExecutionsView;
  });

  afterEach(() => {
    view.remove();
    setConsoleSession(null);
    resetConfirmDialogForTests();
    sinon.restore();
    localStorage.clear();
    expect(writes).to.deep.equal([]);
  });

  async function mount(): Promise<void> {
    document.body.append(view);
    root = view.shadowRoot!;
    await waitUntil(() => !!root.querySelector('resource-actions'));
  }

  function expectCleared(retry = true): void {
    expect(view.filteredExecutions).to.deep.equal([]);
    expect(view.paginatedExecutions).to.deep.equal([]);
    expect(
      Boolean(
        root.querySelector(
          '.row-link, resource-actions, table-pagination, .execution-results, .empty-state'
        )
      )
    ).to.equal(false);
    expect(root.textContent).not.to.include(name);
    expect(root.textContent).not.to.include('75 executions');
    expect(subscriptions.size).to.equal(0);
    expect(!!root.querySelector('.retry-button')).to.equal(retry);
  }

  for (const reason of ['scope change', 'delayed refusal']) {
    it(`leaves the destination URL alone on a ${reason} before disconnect`, async () => {
      await mount();
      let finish!: (result: Response) => void;
      page = () => new Promise((resolve) => (finish = resolve));
      const pending = view.loadExecutions();
      await waitUntil(() => !!finish);
      const destination =
        '/console/tools?q=read&page=3&status=enabled&size=50&at=row&range=all#tools';
      history.pushState({ visit: 'tools' }, '', destination);
      if (reason === 'scope change') invalidateApiCaches();
      finish(response(403));
      await pending;
      await view.updateComplete;
      expectCleared(reason === 'delayed refusal');
      expect(location.pathname + location.search + location.hash).to.equal(
        destination
      );
      expect(history.state).to.deep.equal({ visit: 'tools' });
    });
  }

  for (const status of [401, 403]) {
    // A returned 401, distinct from a terminal session redirect.
    const refused = (): Response =>
      status === 401
        ? Response.json({ detail: { code: 'challenge_expired' } }, { status })
        : response(status);

    it(`keeps HTTP ${status} on a filtered page`, async () => {
      page = refused;
      const error = await getFlowExecutionsPage({ flowId }).catch(
        (reason: unknown) => reason
      );
      expect(error).to.be.instanceOf(ApiError);
      expect(error).to.have.property('status', status);
    });

    it(`drops the previous page on ${status} and recovers on Try again`, async () => {
      history.replaceState({}, '', path + `&page=2&at=${runId}`);
      await mount();
      expect(root.textContent).to.include('1 of 75 executions');
      expect(reads[0].searchParams.get('skip')).to.equal('25');
      page = refused;
      await view.loadExecutions();
      await view.updateComplete;
      expectCleared();
      expect(location.search).not.to.include('page=');
      expect(location.search).not.to.include('at=');

      page = () => rows('Current flow', 'FAILED');
      summary = () =>
        Response.json([{ id: flowId, name: 'Current flow', ci_only: true }]);
      root.querySelector<HTMLElement>('.retry-button')!.click();
      await waitUntil(() => !!root.querySelector('.flow-filter sl-option'));
      const actions = root.querySelector<ResourceActions>('resource-actions')!;
      await actions.updateComplete;
      expect(
        actions.actions.find((action) => action.id === 'retry')?.disabled
      ).to.equal(true);
      expect(Boolean(root.querySelector('.load-error'))).to.equal(false);
      expect(root.textContent).not.to.include(name);
      expect(reads[2].searchParams.get('flow_id')).to.equal(flowId);
      expect(reads[2].searchParams.get('skip')).to.equal('0');
      expect(subscriptions.size).to.equal(1);
    });
  }

  it('keeps the page through a transient failure and a same-user renewal', async () => {
    await mount();
    invalidateUserProfileCache();
    window.dispatchEvent(
      new CustomEvent('auth-change', { detail: { reason: 'refresh' } })
    );
    page = () => response(503);
    await view.loadExecutions();
    await view.updateComplete;
    expect(root.querySelector('.load-error')).to.exist;
    expect(root.querySelector('resource-actions')).to.exist;
    expect(view.filteredExecutions[0].flow_name).to.equal(name);
    expect(subscriptions.size).to.equal(1);
    expect(reads).to.have.length(2);
  });

  it('clears a terminal session failure even when the client redirects', async () => {
    await mount();
    page = () => response(401);
    await view.loadExecutions();
    await view.updateComplete;
    expect(localStorage.getItem('accessToken')).to.be.null;
    expectCleared(false);
  });

  it('clears rows if the client has lost its session before Refresh', async () => {
    await mount();
    localStorage.removeItem('accessToken');
    await view.loadExecutions();
    await view.updateComplete;
    expectCleared(false);
    expect(reads).to.have.length(1);
  });

  it('blocks retry without the role, then checks the restored role before reading', async () => {
    session('first');
    await mount();
    page = () => response(403);
    await view.loadExecutions();
    permissions = [];
    page = () => rows('Current');
    await view.loadExecutions();
    await view.updateComplete;
    expectCleared();
    expect(reads).to.have.length(2);
    permissions = ['view_flows'];
    await view.loadExecutions();
    await waitUntil(() => !!root.querySelector('.row-link'));
    expect(root.textContent).to.include('Current');
    expect(reads).to.have.length(3);
  });

  it('can reset a refused filter without replaying the old selection', async () => {
    page = () => response(403);
    document.body.append(view);
    root = view.shadowRoot!;
    await waitUntil(() => !!root.querySelector('.load-error'));
    expectCleared();
    page = () => rows();
    root.querySelector<HTMLElement>('.reset-filters')!.click();
    await waitUntil(() => !!root.querySelector('.row-link'));
    expect(reads[1].searchParams.has('flow_id')).to.equal(false);
    expect(subscriptions.size).to.equal(1);
  });

  function menuItem(action: string): HTMLElement | null | undefined {
    return root
      .querySelector('resource-actions')
      ?.shadowRoot?.querySelector<HTMLElement>(
        `sl-menu-item[data-action="${action}"]`
      );
  }

  it('keeps retry disabled without execute access', async () => {
    page = () => rows(name, 'FAILED');
    await mount();
    await waitUntil(() => !!root.querySelector('.flow-filter sl-option'));
    const menu = root.querySelector<ResourceActions>('resource-actions')!;
    await reachMenu(menu);
    expect(menuItem('retry')?.hasAttribute('disabled')).to.equal(true);
    const retry = menu.actions.find((item) => item.id === 'retry')!;
    expect(retry.tooltip).to.include('You need Execute Flows to do this.');
    retry.onClick!();
    await view.updateComplete;
    expect(document.querySelector('confirm-dialog')).to.be.null;
    expect(reads).to.have.length(1);
    expect(subscriptions.size).to.equal(1);
  });

  for (const action of ['cancel', 'retry']) {
    it(`dismisses the list's ${action} prompt on a filtered refusal`, async () => {
      permissions.push('execute_flows');
      page = () => rows(name, action === 'cancel' ? 'RUNNING' : 'FAILED');
      await mount();
      // The page can render before the flow details needed for retry.
      await waitUntil(async () => {
        await reachMenu(root.querySelector('resource-actions'));
        return menuItem(action)?.hasAttribute('disabled') === false;
      }, `enabled ${action} action`);
      const menu = root.querySelector<ResourceActions>('resource-actions')!;
      const offer = menu.actions.find((item) => item.id === action)!;
      menuItem(action)!.click();
      await waitUntil(
        () =>
          !!document
            .querySelector('confirm-dialog')
            ?.shadowRoot?.querySelector('sl-dialog[open]')
      );
      const dialog = document.querySelector('confirm-dialog')!;
      expect(dialog.shadowRoot!.textContent).to.include(name);
      expect(subscriptions.size).to.equal(1);
      page = () => response(403);
      view.setStatusFilter('FAILED');
      await waitUntil(() => !!root.querySelector('.load-error'));
      expect(reads).to.have.length(2);
      expect(reads[1].searchParams.get('status')).to.equal('FAILED');
      await dialog.updateComplete;
      expect(
        Boolean(dialog.shadowRoot!.querySelector('sl-dialog[open]'))
      ).to.equal(false);
      expect(dialog.shadowRoot!.textContent).not.to.include(name);
      expectCleared();
      offer.onClick!();
      await dialog.updateComplete;
      expect(dialog.shadowRoot!.querySelector('sl-dialog[open]')).to.be.null;
      expect(dialog.shadowRoot!.textContent).not.to.include(name);
    });
  }

  it('leaves a replacement confirmation alone', async () => {
    await mount();
    const menu = root.querySelector<ResourceActions>('resource-actions')!;
    menu.actions.find((item) => item.id === 'cancel')!.onClick!();
    const other = confirmDialog({
      title: 'Another question',
      message: 'Continue?',
    });
    page = () => response(403);
    await view.loadExecutions();
    const dialog = document.querySelector('confirm-dialog')!;
    await dialog.updateComplete;
    expect(dialog.shadowRoot!.textContent).to.include('Continue?');
    dialog.shadowRoot!.querySelector<HTMLElement>('.cancel')!.click();
    expect(await other).to.equal(false);
  });

  for (const source of ['account change', 'user reset', 'denial']) {
    it(`discards pending and queued reads on ${source}`, async () => {
      if (source === 'account change') session('first');
      await mount();
      let finish!: (value: Response) => void;
      page = () => new Promise<Response>((resolve) => (finish = resolve));
      const pending = view.loadExecutions();
      const clock = sinon.useFakeTimers({
        toFake: ['setTimeout', 'clearTimeout'],
      });
      view.handleWebSocketMessage({ type: 'execution_started', payload: {} });
      root.querySelector('list-toolbar')!.dispatchEvent(
        new CustomEvent('search-change', {
          detail: { value: 'previous search' },
        })
      );
      if (source !== 'denial') {
        localStorage.setItem(
          FLOW_EXECUTION_FILTERS_KEY,
          JSON.stringify({ flow: flowId })
        );
      }
      if (source === 'account change') session('second');
      else if (source === 'user reset') invalidateApiCaches();
      else {
        page = () => response(403);
        const denied = view.loadExecutions();
        view.handleWebSocketMessage({ type: 'execution_started', payload: {} });
        await denied;
      }
      finish(rows('Late row'));
      await pending;
      clock.tick(1000);
      await view.updateComplete;
      expectCleared(source === 'denial');
      expect(reads).to.have.length(source === 'denial' ? 3 : 2);
      expect(localStorage.getItem(FLOW_EXECUTION_FILTERS_KEY)).to.be.null;
      if (source !== 'denial') {
        expect(location.search).not.to.include(flowId);
        expect(location.search).not.to.include('previous');
      }
    });
  }

  it('stops the live timer and retires the pending pool read', async () => {
    let finish!: (value: Response) => void;
    account = () => new Promise<Response>((resolve) => (finish = resolve));
    await mount();
    const state = view as unknown as {
      durationTickIntervalId?: number;
      accountDefaultPool: string | null;
    };
    expect(state.durationTickIntervalId).to.be.a('number');
    page = () => response(403);
    await view.loadExecutions();
    expect(state.durationTickIntervalId).to.equal(undefined);
    account = () => Response.json({ default_runner_pool: 'new' });
    page = () => rows('Updated', 'FAILED');
    await view.loadExecutions();
    finish(Response.json({ default_runner_pool: 'old' }));
    await waitUntil(() => state.accountDefaultPool !== null);
    expect(state.accountDefaultPool).to.equal('new');
    expect(state.durationTickIntervalId).to.equal(undefined);
  });

  it('does not rejoin a previous catalogue read or accept it after recovery', async () => {
    let finish!: (value: Response) => void;
    summary = () => new Promise<Response>((resolve) => (finish = resolve));
    await mount();
    page = () => response(403);
    await view.loadExecutions();
    page = () => rows('New flow');
    summary = () => Response.json([{ id: flowId, name: 'New flow' }]);
    await view.loadExecutions();
    finish(Response.json([{ id: flowId, name }]));
    await waitUntil(() => !!root.querySelector('.flow-filter sl-option'));
    expect(root.querySelector('.flow-filter sl-option')!.textContent).to.equal(
      'New flow'
    );
  });
});
