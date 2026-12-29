import { skipTime } from '../../test-helpers/skip-time';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../../utils/console-preferences';
import {
  html,
  fixture,
  fixtureSync,
  expect,
  nextFrame,
  oneEvent,
  waitUntil,
} from '@open-wc/testing';
import { sendKeys, setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import { Router } from '../../router';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';

import '@shoelace-style/shoelace/dist/components/card/card.js';
import '../../components/view-header.ts';
import './flows-view';
import type { FlowsView } from './flows-view';
import {
  filterFlowRows,
  flowStatusOf,
  flowTriggerSummary,
  loadInitialFlowsViewMode,
  modelHealthMarker,
  sortFlowListRows,
  type FlowListRow,
} from './flows-view';
import {
  getUserProfile,
  invalidateApiCaches,
  invalidateUserProfileCache,
} from '../../api';
import {
  getConsoleSnapshotScope,
  readConsoleSnapshot,
} from '../../utils/console-snapshot';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import { resetConfirmDialogForTests } from '../../components/confirm-dialog';
import { bulkActionButton, bulkCountText } from '../../utils/test-bulk-bar';
import { reachMenu } from '../../test-helpers/reach-menu';

describe('modelHealthMarker', () => {
  async function render(health: unknown) {
    return fixture(
      html`<div>${modelHealthMarker({ model_health: health } as any)}</div>`
    );
  }

  it('flags a deleted model and a failing key, and stays quiet otherwise', async () => {
    const missing = await render({
      status: 'missing',
      code: 'model_deleted',
      model_id: 'm-1',
    });
    const badge = missing.querySelector('[data-testid="flow-model-health"]')!;
    expect(badge.textContent).to.contain('Model deleted');
    expect(badge.getAttribute('variant')).to.equal('warning');

    const failing = await render({
      status: 'error',
      code: 'upstream_auth_rejected',
      model_id: 'm-2',
    });
    const chip = failing.querySelector('[data-testid="flow-model-health"]')!;
    expect(chip.textContent).to.contain('Model key failing');
    expect(chip.getAttribute('title')).to.contain('upstream_auth_rejected');

    for (const health of [null, { status: 'ok', code: null, model_id: 'm' }]) {
      const quiet = await render(health);
      expect(quiet.querySelector('[data-testid="flow-model-health"]')).to.not
        .exist;
    }
  });
});

describe('FlowsView', () => {
  let fetchStub: sinon.SinonStub;

  function createFetchStub(flows: unknown[] = [], presets: unknown[] = []) {
    return sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();

        const json = (data: unknown) =>
          new Response(JSON.stringify(data), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });

        if (
          url.includes('/api/v1/flows') &&
          !url.includes('presets') &&
          !url.includes('executions') &&
          method === 'GET'
        ) {
          return json(flows);
        }
        if (url.includes('/api/v1/flows/presets') && method === 'GET') {
          return json(presets);
        }
        if (url.includes('/api/v1/flows/executions') && method === 'GET') {
          return json([]);
        }

        return json({ detail: `Unhandled: ${method} ${url}` });
      });
  }

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
  });

  afterEach(() => {
    fetchStub?.restore();
    localStorage.clear();
    invalidateApiCaches();
    // The list mirrors its sort into the query string; one test's sort must
    // not become the next test's starting order.
    window.history.replaceState(null, '', window.location.pathname);
  });

  it('links to execution history without any in-flight runs', async () => {
    fetchStub = createFetchStub();
    const el = await fixture<FlowsView>(html`<flows-view></flows-view>`);
    await waitUntil(() => !(el as any).isLoading);
    const link = el.shadowRoot!.querySelector(
      'view-header sl-button[href="/console/flows/executions"]'
    );
    expect(link?.textContent?.trim()).to.equal('View executions');
    expect(el.shadowRoot!.querySelector('.active-executions')).to.not.exist;
  });

  it('opens Flow settings from the page menu and links to Runs in the new frame', async () => {
    fetchStub = createFetchStub();
    const go = sinon.stub(Router, 'go').returns(true);
    setNewConsoleForTest(true);
    try {
      const el = await fixture<FlowsView>(html`<flows-view></flows-view>`);
      await waitUntil(() => !el['isLoading']);
      const header = el.shadowRoot!.querySelector('view-header')!;
      expect(
        header
          .querySelector('sl-button[href="/console/runs"]')
          ?.textContent?.trim()
      ).to.equal('View runs');
      const item = header.querySelector('sl-menu-item')!;
      expect(item.textContent?.trim()).to.equal('Flow settings');
      item.click();
      expect(go.calledWith('/console/flows/settings')).to.equal(true);
    } finally {
      go.restore();
      resetConsolePreferencesForTest();
    }
  });

  it('renders flow rows before execution requests finish', async () => {
    let release!: () => void;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL) => {
        const url = input.toString();
        if (url.includes('/flows/executions')) await pending;
        const data =
          url.includes('/flows') &&
          !url.includes('/executions') &&
          !url.includes('/presets')
            ? [{ id: 'flow-1', name: 'Nightly sweep', is_enabled: true }]
            : [];
        return new Response(JSON.stringify(data), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      });
    const el = await fixture<FlowsView>(html`<flows-view></flows-view>`);
    try {
      await waitUntil(() => !(el as any).isLoading);
      await el.updateComplete;
      expect(el.shadowRoot!.textContent).to.include('Nightly sweep');
    } finally {
      release();
    }
  });

  it('withdraws Classic usage without a preference cache, including held and saved rows', async () => {
    let permissions = ['view_flows', 'view_cost'];
    let cost = 12;
    let hold = false;
    let release!: () => void;
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const path = new URL(String(input), location.origin).pathname;
      if (path.endsWith('/auth/users/me'))
        return Response.json({
          id: 'member',
          account_id: 'account',
          permissions,
        });
      if (!path.endsWith('/flows/summary')) return Response.json([]);
      const stats = {
        since: '2026-01-01',
        runs: 7,
        failed: 2,
        cost,
        window_unpriced_requests: 1,
        token_usage: { total_tokens: cost * 10 },
      };
      if (hold) await new Promise<void>((resolve) => (release = resolve));
      return Response.json([
        { id: 'flow', name: 'Daily', execution_stats: stats },
      ]);
    });
    const read = async (grants: string[]): Promise<void> => {
      permissions = grants;
      invalidateUserProfileCache();
      await getUserProfile();
      await nextFrame();
    };
    const scope = await getConsoleSnapshotScope(['view_flows']);
    const view = await fixture<FlowsView>(html`<flows-view></flows-view>`);
    await waitUntil(() => view.rows[0]?.cost === 12);
    view.table.setSorting([
      { id: 'cost', desc: true },
      { id: 'runs', desc: true },
      { id: 'tokens', desc: false },
    ]);
    const saved = readConsoleSnapshot(scope, 'flows-summary-v2:month');
    expect(saved).to.exist;
    hold = true;
    const pending = view['refreshSummaryStats']();
    await waitUntil(() => !!release);
    try {
      await read(['view_flows']);
      expect(view.rows[0]).to.include({
        cost: null,
        tokenUsage: null,
        runs: 7,
        failed: 2,
      });
      expect(view.table.sorting).to.deep.equal([{ id: 'runs', desc: true }]);
      expect(view.shadowRoot!.querySelector('token-figures')).to.equal(null);
      expect(JSON.stringify(saved)).not.to.match(
        /cost|token_usage|unpriced_requests/
      );
      await read(['view_flows', 'view_cost']);
    } finally {
      hold = false;
      release();
      await pending;
    }
    expect(view.rows[0]).to.include({ cost: null, tokenUsage: null });
    cost = 0;
    await view['refreshSummaryStats']();
    await view.updateComplete;
    expect(view.rows[0].cost).to.equal(0);
    expect(
      view
        .shadowRoot!.querySelector<HTMLElement>('td[title^="Tokens,"]')
        ?.innerText.trim()
    ).to.equal('0');
  });

  it('keeps checked Classic rows through a verified renewal', async () => {
    fetchStub = createFetchStub([{ id: 'flow', name: 'Daily' }]);
    fetchStub.withArgs('/api/v1/auth/users/me').callsFake(async () =>
      Response.json({
        id: 'member',
        account_id: 'account',
        permissions: null,
      })
    );
    await getUserProfile();
    const view = await fixture<FlowsView>(html`<flows-view></flows-view>`);
    await waitUntil(() => view.selection.order.length === 1);
    view.selection.toggle('flow', false);
    invalidateApiCaches('refresh');
    await getUserProfile();
    await nextFrame();
    expect(view.selection.isSelected('flow')).to.equal(true);
  });

  it('labels a partial saved flow list and clears it when retry is refused', async () => {
    localStorage.setItem('preloop.flows.view_mode', 'list');
    const flow = {
      id: 'flow-1',
      name: 'Saved flow',
      is_enabled: true,
      execution_stats: {
        since: '2026-01-01',
        runs: 1,
        last_run: {
          id: 'run-1',
          start_time: '2026-01-01',
          status: 'SUCCEEDED',
          trigger_subject: 'do not persist this',
        },
      },
    };
    let release!: () => void;
    const denied = new Promise<void>((resolve) => {
      release = resolve;
    });
    let refreshStatus: 500 | 403 | null = null;
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL) => {
        const url = new URL(String(input), location.origin);
        if (url.pathname === '/api/v1/auth/users/me') {
          return new Response(
            JSON.stringify({
              id: 'flow-user',
              account_id: 'flow-account',
              permissions: ['view_flows'],
            })
          );
        }
        if (url.pathname === '/api/v1/flows/summary') {
          if (refreshStatus) {
            await denied;
            return new Response('{}', { status: refreshStatus });
          }
          return new Response(
            JSON.stringify(
              Array.from({ length: 31 }, (_, index) => ({
                ...flow,
                id: `flow-${index}`,
                name: `Saved flow ${index}`,
              }))
            )
          );
        }
        return new Response('[]');
      });

    const first = await fixture<FlowsView>(html`<flows-view></flows-view>`);
    await waitUntil(() =>
      first.shadowRoot?.textContent?.includes('Saved flow')
    );
    const scope = await getConsoleSnapshotScope(['view_flows']);
    await waitUntil(
      () => !!readConsoleSnapshot(scope, 'flows-summary-v2:month')
    );
    expect(
      JSON.stringify(readConsoleSnapshot(scope, 'flows-summary-v2:month'))
    ).to.not.contain('do not persist this');
    first.remove();

    refreshStatus = 500;
    const second = await fixture<FlowsView>(html`<flows-view></flows-view>`);
    try {
      await waitUntil(() =>
        second.shadowRoot?.textContent?.includes('Showing saved flows')
      );
      expect(second.shadowRoot?.textContent).to.contain('Saved flow');
      expect(second.shadowRoot?.textContent).to.contain(
        '30 shown · 30 saved of 31 flows'
      );
    } finally {
      release();
    }
    await waitUntil(() =>
      second.shadowRoot?.textContent?.includes(
        'Showing saved flows. Refresh failed.'
      )
    );
    expect(second.shadowRoot?.textContent).to.contain('30 saved of 31 flows');
    refreshStatus = 403;
    const retry = Array.from(
      second.shadowRoot!.querySelectorAll('sl-button')
    ).find((button) => button.textContent?.trim() === 'Try again');
    expect(retry).to.exist;
    retry!.click();
    await waitUntil(() =>
      second.shadowRoot?.textContent?.includes('Could not load your flows')
    );
    expect(second.shadowRoot?.textContent).to.not.contain('Saved flow');
    expect(readConsoleSnapshot(scope, 'flows-summary-v2:month')).to.equal(null);
  });

  it('asks for tracker names with the summary, not after it', async () => {
    let releaseSummary!: () => void;
    const summary = new Promise<void>((resolve) => {
      releaseSummary = resolve;
    });
    const urls: string[] = [];
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL) => {
        const url = input.toString();
        urls.push(url);
        if (url.includes('/flows/summary')) await summary;
        const data = url.includes('/flows/summary')
          ? [{ id: 'flow-1', name: 'Nightly sweep', is_enabled: true }]
          : [];
        return new Response(JSON.stringify(data), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      });
    const el = await fixture<FlowsView>(html`<flows-view></flows-view>`);
    try {
      await waitUntil(() => urls.some((url) => url.includes('/flows/summary')));
      // The summary is still in flight: the trigger labels are not queued
      // behind it as a second round trip.
      await waitUntil(() =>
        urls.some((url) => url.includes('/api/v1/trackers'))
      );
    } finally {
      releaseSummary();
    }
    await waitUntil(() => !(el as any).isLoading);
    expect(
      urls.filter((url) => url.includes('/api/v1/trackers'))
    ).to.have.length(1);
  });

  it('keeps pending executions through a range change and ignores older range answers', async () => {
    const render = sinon
      .stub(customElements.get('flows-view')!.prototype, 'render')
      .returns(html``);
    let releaseExecutions!: () => void;
    let releaseOlder!: () => void;
    const executions = new Promise<void>((resolve) => {
      releaseExecutions = resolve;
    });
    const older = new Promise<void>((resolve) => {
      releaseOlder = resolve;
    });
    let summaries = 0;
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL) => {
        const url = input.toString();
        let data: unknown = [];
        if (url.includes('/flows/executions')) {
          await executions;
          data = [{ id: 'pending-run', status: 'RUNNING' }];
        } else if (url.includes('/flows/summary')) {
          const request = ++summaries;
          if (request === 2) await older;
          data = [{ id: 'flow-1', name: `Range ${request}`, is_enabled: true }];
        }
        return new Response(JSON.stringify(data), {
          headers: { 'Content-Type': 'application/json' },
        });
      });
    const el = await fixture<FlowsView>(html`<flows-view></flows-view>`);
    await waitUntil(() => !(el as any).isLoading);
    try {
      (el as any).range = 'week';
      const oldRead = (el as any).loadRangeStats();
      (el as any).range = 'day';
      await (el as any).loadRangeStats();
      releaseExecutions();
      await waitUntil(() => (el as any).activeExecutions.length === 1);
      releaseOlder();
      await oldRead;
      expect((el as any).flows[0].name).to.equal('Range 3');
      expect((el as any).executions[0].id).to.equal('pending-run');
    } finally {
      releaseExecutions();
      releaseOlder();
      render.restore();
    }
  });

  it('renders the flow list view', async () => {
    fetchStub = createFetchStub([], []);
    const element = (await fixture(
      html`<flows-view></flows-view>`
    )) as FlowsView;

    await waitUntil(
      () => !(element as any).isLoading,
      'Flows view did not finish loading'
    );
    await element.updateComplete;

    const header = element.shadowRoot?.querySelector('view-header');
    expect(header).to.exist;
    expect(header?.getAttribute('headerText')).to.equal('Flows');

    // The section description renders via the shared view-header prop, not an
    // inline banner (keeps Flows consistent with the other console views).
    expect(header?.getAttribute('description')).to.contain(
      'Event-driven agent runs.'
    );
    expect(element.shadowRoot?.querySelector('.proxy-notice')).to.not.exist;
  });

  it('pauses every selected flow from the bulk bar', async () => {
    const mockFlows = [
      { id: 'flow-1', name: 'Nightly sweep', is_enabled: true },
      { id: 'flow-2', name: 'PR reviewer', is_enabled: true },
      { id: 'flow-3', name: 'Release notes', is_enabled: true },
    ];
    fetchStub = createFetchStub(mockFlows, []);
    const element = (await fixture(
      html`<flows-view></flows-view>`
    )) as FlowsView;
    await waitUntil(
      () => (element as any).flows?.length === 3,
      'Flows did not load'
    );
    await element.updateComplete;

    // Nothing selected: the bar is in the toolbar's row from the first
    // paint, hidden, so ticking a box swaps rather than inserts.
    const idleBar = element.shadowRoot!.querySelector('list-bulk-bar')!;
    expect(getComputedStyle(idleBar).visibility).to.equal('hidden');

    // x on the focused row, then shift+X to the third: two keys, three rows.
    const rowLink = (id: string) =>
      element.shadowRoot!.querySelector<HTMLElement>(
        `tr[data-selection-id="${id}"] a.row-link`
      )!;
    rowLink('flow-1').dispatchEvent(
      new KeyboardEvent('keydown', {
        key: 'x',
        bubbles: true,
        composed: true,
        cancelable: true,
      })
    );
    await element.updateComplete;
    rowLink('flow-3').dispatchEvent(
      new KeyboardEvent('keydown', {
        key: 'X',
        shiftKey: true,
        bubbles: true,
        composed: true,
        cancelable: true,
      })
    );
    await element.updateComplete;

    expect(Array.from(element.selection.selectedIds)).to.deep.equal([
      'flow-1',
      'flow-2',
      'flow-3',
    ]);
    const bar = element.shadowRoot!.querySelector('list-bulk-bar')!;
    expect(bulkCountText(bar)).to.contain('3 selected');

    const pause = (await bulkActionButton(bar, 'pause'))!;
    pause.click();

    const patches = () =>
      fetchStub
        .getCalls()
        .filter((call) => (call.args[1] as RequestInit)?.method === 'PUT');

    // Pause confirms and names the flows, exactly as the agents list does.
    await waitUntil(
      () => !!document.querySelector('confirm-dialog'),
      'no confirm dialog'
    );
    const dialog = document.querySelector('confirm-dialog')!;
    await (dialog as unknown as { updateComplete: Promise<unknown> })
      .updateComplete;
    const dialogText = dialog.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(dialogText).to.contain('Pause 3 flows?');
    expect(dialogText).to.contain('Nightly sweep, PR reviewer, Release notes');
    expect(
      patches().length,
      'nothing moves before the operator agrees'
    ).to.equal(0);

    const confirm = Array.from(
      dialog.shadowRoot!.querySelectorAll<HTMLElement>('sl-button')
    ).find((button) => button.textContent?.trim() === 'Pause flows')!;
    await (confirm as unknown as { updateComplete: Promise<unknown> })
      .updateComplete;
    confirm.dispatchEvent(new MouseEvent('click', { bubbles: true }));

    await waitUntil(() => patches().length === 3, 'not every flow was paused');
    expect(
      patches()
        .map((call) => String(call.args[0]))
        .sort()
    ).to.deep.equal([
      '/api/v1/flows/flow-1',
      '/api/v1/flows/flow-2',
      '/api/v1/flows/flow-3',
    ]);
    expect(
      JSON.parse(String((patches()[0].args[1] as RequestInit).body))
    ).to.deep.equal({ is_enabled: false });

    // A finished run leaves a quiet page.
    await waitUntil(
      () => element.selection.count === 0,
      'selection survived the run'
    );
    resetConfirmDialogForTests();
  });

  it('never moves the flows table when a selection comes and goes', async () => {
    const mockFlows = [
      { id: 'flow-1', name: 'Nightly sweep', is_enabled: true },
      { id: 'flow-2', name: 'PR reviewer', is_enabled: true },
      { id: 'flow-3', name: 'Release notes', is_enabled: true },
    ];
    fetchStub = createFetchStub(mockFlows, []);
    const element = (await fixture(
      html`<flows-view></flows-view>`
    )) as FlowsView;
    await waitUntil(
      () => (element as any).flows?.length === 3,
      'Flows did not load'
    );
    await element.updateComplete;

    const tableTop = () =>
      element
        .shadowRoot!.querySelector('table.flows-table')!
        .getBoundingClientRect().top;
    const settle = async () => {
      await element.updateComplete;
      await nextFrame();
    };
    const before = tableTop();

    element.selection.toggle('flow-1');
    await settle();
    expect(tableTop(), 'one row selected').to.equal(before);

    element.selection.toggleAll(true);
    await settle();
    expect(tableTop(), 'every row selected').to.equal(before);

    element.selection.clear();
    await settle();
    expect(tableTop(), 'selection cleared').to.equal(before);

    // And the search field is back, with what was typed in it.
    const toolbar = element.shadowRoot!.querySelector('list-toolbar')!;
    expect(toolbar.hasAttribute('selecting')).to.equal(false);
    expect(
      getComputedStyle(
        toolbar.shadowRoot!.querySelector('sl-input.search-input')!
      ).visibility
    ).to.equal('visible');
  });

  it('keeps Edit off the bulk bar so it cannot pause the selection', async () => {
    const mockFlows = [
      { id: 'flow-1', name: 'Nightly sweep', is_enabled: true },
      { id: 'flow-2', name: 'PR reviewer', is_enabled: true },
    ];
    fetchStub = createFetchStub(mockFlows, []);
    const element = (await fixture(
      html`<flows-view></flows-view>`
    )) as FlowsView;
    await waitUntil(
      () => (element as any).flows?.length === 2,
      'Flows did not load'
    );
    await element.updateComplete;

    const rowLink = (id: string) =>
      element.shadowRoot!.querySelector<HTMLElement>(
        `tr[data-selection-id="${id}"] a.row-link`
      )!;
    rowLink('flow-1').dispatchEvent(
      new KeyboardEvent('keydown', {
        key: 'x',
        bubbles: true,
        composed: true,
        cancelable: true,
      })
    );
    await element.updateComplete;
    rowLink('flow-2').dispatchEvent(
      new KeyboardEvent('keydown', {
        key: 'X',
        shiftKey: true,
        bubbles: true,
        composed: true,
        cancelable: true,
      })
    );
    await element.updateComplete;

    const ids = ((element as any).bulkActions as Array<{ id: string }>).map(
      (action) => action.id
    );
    expect(ids).to.deep.equal(['pause', 'delete']);
    expect(
      ids,
      'Edit is a per-row link and has no bulk handler'
    ).to.not.contain('edit');

    const bar = element.shadowRoot!.querySelector('list-bulk-bar')!;
    expect(bar.shadowRoot!.querySelector('[data-action="edit"]')).to.equal(
      null
    );
  });

  it('names the flows it is about to delete and clears with Escape', async () => {
    const mockFlows = [
      { id: 'flow-1', name: 'Nightly sweep', is_enabled: true },
      { id: 'flow-2', name: 'PR reviewer', is_enabled: true },
    ];
    fetchStub = createFetchStub(mockFlows, []);
    const element = (await fixture(
      html`<flows-view></flows-view>`
    )) as FlowsView;
    await waitUntil(
      () => (element as any).flows?.length === 2,
      'Flows did not load'
    );
    await element.updateComplete;

    element.selection.toggleAll(true);
    await element.updateComplete;
    const bar = element.shadowRoot!.querySelector('list-bulk-bar')!;
    const remove = (await bulkActionButton(bar, 'delete'))!;
    // DESIGN.md: destructive is danger outline, away from the everyday ones.
    expect(remove.getAttribute('variant')).to.equal('danger');
    expect(remove.hasAttribute('outline')).to.equal(true);
    remove.click();

    await waitUntil(
      () => !!document.querySelector('confirm-dialog'),
      'no confirm dialog'
    );
    const dialog = document.querySelector('confirm-dialog')!;
    await (dialog as unknown as { updateComplete: Promise<unknown> })
      .updateComplete;
    const dialogText = dialog.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(dialogText).to.contain('Delete 2 flows?');
    expect(dialogText).to.contain('Nightly sweep, PR reviewer');

    // Dismiss without deleting, then clear the selection with Escape.
    dialog
      .shadowRoot!.querySelector<HTMLElement>('sl-button')!
      .dispatchEvent(new MouseEvent('click', { bubbles: true }));
    await element.updateComplete;
    expect(
      fetchStub
        .getCalls()
        .filter((call) => (call.args[1] as RequestInit)?.method === 'DELETE')
        .length
    ).to.equal(0);

    element
      .shadowRoot!.querySelector<HTMLElement>(
        'tr[data-selection-id="flow-1"] a.row-link'
      )!
      .dispatchEvent(
        new KeyboardEvent('keydown', {
          key: 'Escape',
          bubbles: true,
          composed: true,
          cancelable: true,
        })
      );
    await element.updateComplete;
    expect(element.selection.count).to.equal(0);
    resetConfirmDialogForTests();
  });

  it('shows empty state when no flows', async () => {
    fetchStub = createFetchStub([], []);
    const element = (await fixture(
      html`<flows-view></flows-view>`
    )) as FlowsView;

    await waitUntil(
      () => !(element as any).isLoading,
      'Flows view did not finish loading'
    );
    await element.updateComplete;

    const emptyState = element.shadowRoot?.querySelector('.empty-state');
    expect(emptyState).to.exist;
    expect(emptyState?.textContent).to.include('No flows yet');
    // The title says it once; the body explains what a flow is instead.
    expect(emptyState?.textContent?.match(/No flows yet/g)).to.have.length(1);
    expect(emptyState?.textContent).to.include('Flows start an agent');
  });

  it('shows flow cards when flows exist', async () => {
    const mockFlows = [
      { id: 'flow-1', name: 'Test Flow', description: 'A test flow' },
    ];
    // Cards are no longer the default view, so this asks for them explicitly.
    localStorage.setItem('preloop.flows.view_mode', 'cards');
    fetchStub = createFetchStub(mockFlows, []);
    const element = (await fixture(
      html`<flows-view></flows-view>`
    )) as FlowsView;

    await waitUntil(
      () => (element as any).flows?.length === 1,
      'Flows did not load'
    );
    await element.updateComplete;

    const flowsGrid = element.shadowRoot?.querySelector('.flows-grid');
    expect(flowsGrid).to.exist;
    const flowCards = element.shadowRoot?.querySelectorAll('.flow-card');
    expect(flowCards?.length).to.equal(1);
  });

  it('flags a flow whose model was deleted in both list and card views', async () => {
    const mockFlows = [
      {
        id: 'flow-1',
        name: 'Orphaned Flow',
        model_health: {
          status: 'missing',
          code: 'model_deleted',
          model_id: 'm-1',
        },
      },
    ];
    for (const mode of ['list', 'cards']) {
      localStorage.setItem('preloop.flows.view_mode', mode);
      fetchStub?.restore();
      fetchStub = createFetchStub(mockFlows, []);
      const element = (await fixture(
        html`<flows-view></flows-view>`
      )) as FlowsView;
      await waitUntil(
        () =>
          element.shadowRoot?.querySelector(
            '[data-testid="flow-model-health"]'
          ),
        `marker missing in ${mode} view`
      );
      expect(
        element.shadowRoot!.querySelector('[data-testid="flow-model-health"]')!
          .textContent
      ).to.contain('Model deleted');
    }
  });

  it('keeps the search field and query when summaries arrive', async () => {
    let finish!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => {
      finish = resolve;
    });
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input) =>
        String(input).includes('/flows/summary') ? pending : new Response('[]')
      );
    const el = await fixture<any>(html`<flows-view></flows-view>`);
    const toolbar = el.shadowRoot.querySelector('list-toolbar');
    toolbar.dispatchEvent(
      new CustomEvent('search-change', { detail: { value: 'night' } })
    );
    finish(
      new Response(
        JSON.stringify([
          { id: 'a', name: 'Nightly' },
          { id: 'b', name: 'Daily' },
        ])
      )
    );
    await waitUntil(() => !el.isLoading);
    expect(el.shadowRoot.querySelector('list-toolbar')).to.equal(toolbar);
    expect(toolbar.search).to.equal('night');
    expect(el.visibleRows.map((row: any) => row.name)).to.deep.equal([
      'Nightly',
    ]);
  });

  it('does not fetch presets on initial load when flows already exist', async () => {
    const mockFlows = [
      { id: 'flow-1', name: 'Test Flow', description: 'A test flow' },
    ];
    fetchStub = createFetchStub(mockFlows, [
      { id: 'preset-1', name: 'Preset' },
    ]);
    const element = (await fixture(
      html`<flows-view></flows-view>`
    )) as FlowsView;

    await waitUntil(
      () => !(element as any).isLoading,
      'Flows view did not finish loading'
    );
    await element.updateComplete;

    const urls = fetchStub.getCalls().map((c) => String(c.args[0]));
    expect(urls.some((u) => u.includes('/api/v1/flows/presets'))).to.be.false;
  });

  it('does not fetch presets or the 200-run sample on first load (#1695)', async () => {
    const mockFlows = [
      {
        id: 'flow-1',
        name: 'Cloned Flow',
        source_preset_id: 'preset-1',
        execution_stats: {
          since: '2026-01-01T00:00:00Z',
          runs: 1,
          failed: 0,
          cost: 0,
          last_run_at: '2026-01-02T00:00:00Z',
        },
      },
    ];
    fetchStub = createFetchStub(mockFlows, [
      { id: 'preset-1', name: 'Preset' },
    ]);
    const element = (await fixture(
      html`<flows-view></flows-view>`
    )) as FlowsView;
    await waitUntil(() => !(element as any).isLoading);
    await element.updateComplete;
    await new Promise((resolve) => setTimeout(resolve, 20));

    const urls = fetchStub.getCalls().map((c) => String(c.args[0]));
    expect(urls.some((u) => u.includes('/api/v1/flows/presets'))).to.be.false;
    expect(urls.some((u) => /flows\/executions.*limit=200/.test(u))).to.be
      .false;
  });

  it('stubs fetch for flows API', async () => {
    fetchStub = createFetchStub([], []);
    const element = (await fixture(
      html`<flows-view></flows-view>`
    )) as FlowsView;

    await waitUntil(
      () => !(element as any).isLoading,
      'Flows view did not finish loading'
    );

    expect(fetchStub).to.have.been.called;
    const urls = fetchStub.getCalls().map((c) => String(c.args[0]));
    expect(urls.some((u) => u.includes('/api/v1/flows'))).to.be.true;
  });

  describe('schedule indicators', () => {
    async function renderFlows(flows: unknown[]) {
      // The next-run line lives on the card; the table says it in the
      // Trigger cell's title, where there is no room for a second line.
      localStorage.setItem('preloop.flows.view_mode', 'cards');
      fetchStub = createFetchStub(flows, []);
      const element = (await fixture(
        html`<flows-view></flows-view>`
      )) as FlowsView;
      await waitUntil(
        () => !(element as any).isLoading,
        'Flows view did not finish loading'
      );
      await element.updateComplete;
      return element;
    }

    it('shows the next run time for scheduled flows', async () => {
      const element = await renderFlows([
        {
          id: 'flow-sched',
          name: 'Nightly Report',
          trigger_event_source: 'schedule',
          is_enabled: true,
          schedule_state: {
            active: true,
            type: 'daily',
            description: 'Daily at 09:00 (Europe/Athens)',
            timezone: 'Europe/Athens',
            next_run_at: '2026-08-17T06:00:00+00:00',
          },
        },
      ]);

      const card = element.shadowRoot?.querySelector('.flow-card');
      expect(card?.textContent).to.contain('Next run');
      expect(card?.textContent).to.not.contain('Schedule paused');
    });

    it('shows a paused badge when a scheduled flow is disabled', async () => {
      const element = await renderFlows([
        {
          id: 'flow-paused',
          name: 'Paused Report',
          trigger_event_source: 'schedule',
          is_enabled: false,
          schedule_state: {
            active: false,
            type: 'daily',
            description: 'Daily at 09:00 (Europe/Athens)',
            timezone: 'Europe/Athens',
            next_run_at: null,
          },
        },
      ]);

      const card = element.shadowRoot?.querySelector('.flow-card');
      expect(card?.textContent).to.contain('Schedule paused');
      expect(card?.textContent).to.not.contain('Next run');
    });

    it('shows no schedule indicator for non-scheduled flows', async () => {
      const element = await renderFlows([
        {
          id: 'flow-hook',
          name: 'Webhook Flow',
          trigger_event_source: 'webhook',
        },
      ]);

      const card = element.shadowRoot?.querySelector('.flow-card');
      expect(card?.textContent).to.not.contain('Next run');
      expect(card?.textContent).to.not.contain('Schedule paused');
    });
  });

  describe('recent execution duration', () => {
    async function renderItem(exec: Record<string, unknown>) {
      fetchStub = createFetchStub([], []);
      const element = (await fixture(
        html`<flows-view></flows-view>`
      )) as FlowsView;
      await waitUntil(
        () => !(element as any).isLoading,
        'Flows view did not finish loading'
      );

      const item = await fixture(
        (element as any).renderExecutionItem(exec) as any
      );
      return (item.textContent || '').replace(/\s+/g, ' ').trim();
    }

    it('appends the duration to the started timestamp when the run finished', async () => {
      const text = await renderItem({
        id: 'exec-done',
        flow_id: 'flow-1',
        status: 'SUCCEEDED',
        start_time: '2026-03-09T10:00:00Z',
        end_time: '2026-03-09T10:04:32Z',
      });

      expect(text).to.contain('Started');
      expect(text).to.contain('· 4m 32s');
    });

    it('shows the live elapsed time for a running execution', async () => {
      const text = await renderItem({
        id: 'exec-running',
        flow_id: 'flow-1',
        status: 'RUNNING',
        start_time: new Date(Date.now() - 65_000).toISOString(),
      });

      expect(text).to.match(/Started .*· Running · \d+m \d+s/);
      // Relative, with the absolute time in the title (U-02).
      expect(text).to.match(/Started \d+m ago/);
      expect(text).to.not.match(/\d+\/\d+\/\d{4}/);
    });

    it('appends nothing for a legacy terminal execution without an end time', async () => {
      const text = await renderItem({
        id: 'exec-legacy',
        flow_id: 'flow-1',
        status: 'FAILED',
        start_time: '2026-03-09T10:00:00Z',
      });

      expect(text).to.contain('Started');
      expect(text).to.not.contain('·');
    });
  });

  describe('filter bar, view switcher and list', () => {
    const minutesAgo = (minutes: number) =>
      new Date(Date.now() - minutes * 60_000).toISOString();

    /**
     * `execution_stats` as the server answers it for a window: runs, failed
     * and cost measured over the same days the header names. Nightly has the
     * shape that used to print a contradiction, spend with no run in range.
     */
    const windowStats = (
      runs: number,
      failed: number,
      cost: number,
      lastRunAt: string | null = null
    ) => ({
      since: new Date(Date.now() - 30 * 24 * 3600_000).toISOString(),
      runs,
      failed,
      cost,
      last_run_at: lastRunAt,
      // Tokens over the same window as the cost.
      token_usage: runs
        ? {
            prompt_tokens: 12400,
            completion_tokens: 3100,
            total_tokens: 15500,
            input_tokens: 12400,
            output_tokens: 3100,
            cache_read_tokens: 8200,
            cache_write_tokens: 0,
            uncached_input_tokens: 3900,
            cache_hit_ratio: 0.6777,
          }
        : null,
      total_execs: runs,
      running_execs: 0,
      last_seen_at: lastRunAt,
      estimated_cost: cost,
    });

    const FLOWS = [
      {
        id: 'flow-review',
        name: 'Pull Request Reviewer',
        description: 'Reviews pull requests',
        icon: 'diagram-3',
        is_enabled: true,
        source_preset_id: 'preset-review',
        trigger_event_source: 'webhook',
        trigger_event_types: ['pull_request_updated'],
        execution_stats: windowStats(1, 0, 1.2345, minutesAgo(10)),
      },
      {
        id: 'flow-nightly',
        name: 'Nightly Report',
        description: 'Sends the nightly digest',
        is_enabled: false,
        execution_stats: windowStats(0, 0, 0.33),
        trigger_event_source: 'schedule',
        schedule_state: {
          active: false,
          type: 'daily',
          description: 'Daily at 09:00 (Europe/Athens)',
          timezone: 'Europe/Athens',
          next_run_at: null,
        },
      },
      {
        id: 'flow-triage',
        name: 'Issue Triage',
        description: 'Triages new issues',
        is_enabled: true,
        trigger_event_source: 'webhook',
        trigger_event_types: ['issue_created'],
        execution_stats: windowStats(2, 1, 0.5, minutesAgo(120)),
      },
    ];

    const EXECUTIONS = [
      {
        id: 'exec-newest',
        flow_id: 'flow-review',
        status: 'SUCCEEDED',
        start_time: minutesAgo(10),
        end_time: minutesAgo(9),
        trigger_subject: 'PR #12 Fix the parser',
      },
      {
        id: 'exec-failed',
        flow_id: 'flow-triage',
        status: 'FAILED',
        start_time: minutesAgo(120),
        end_time: minutesAgo(119),
      },
      {
        id: 'exec-old',
        flow_id: 'flow-triage',
        status: 'SUCCEEDED',
        start_time: minutesAgo(300),
        end_time: minutesAgo(299),
      },
    ];

    function stubFlowsApi() {
      return sinon
        .stub(window, 'fetch')
        .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = typeof input === 'string' ? input : input.toString();
          const method = (init?.method || 'GET').toUpperCase();
          const json = (data: unknown) =>
            new Response(JSON.stringify(data), {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            });

          if (url.endsWith('/auth/users/me'))
            return json({
              id: 'member',
              account_id: 'account',
              permissions: null,
            });
          if (url.includes('/api/v1/flows/presets')) {
            return json([{ id: 'preset-review', name: 'PR Review' }]);
          }
          if (url.includes('/api/v1/flows/executions')) {
            // The second call asks for the runs in flight; nothing is running.
            return json(url.includes('status=') ? [] : EXECUTIONS);
          }
          if (url.includes('/api/v1/flows') && method === 'GET') {
            return json(FLOWS);
          }
          if (url.includes('/api/v1/trackers')) {
            return json([]);
          }
          return json({ detail: `Unhandled: ${method} ${url}` });
        });
    }

    async function renderFlows(): Promise<FlowsView> {
      fetchStub = stubFlowsApi();
      const element = (await fixture(
        html`<flows-view></flows-view>`
      )) as FlowsView;
      await waitUntil(
        () => !(element as any).isLoading,
        'Flows view did not finish loading'
      );
      await element.updateComplete;
      return element;
    }

    const rowNames = (element: FlowsView) =>
      [
        ...(element.shadowRoot?.querySelectorAll(
          'tbody .flow-cell .row-link'
        ) || []),
      ].map((link) => (link.textContent || '').trim());

    it('gives the name and the last run the room at 1440 (U-09)', async () => {
      const host = document.createElement('div');
      host.style.width = '1125px';
      document.body.appendChild(host);
      try {
        fetchStub = stubFlowsApi();
        const element = document.createElement('flows-view') as FlowsView;
        host.appendChild(element);
        await waitUntil(
          () => !(element as any).isLoading,
          'Flows view did not finish loading'
        );
        await element.updateComplete;
        const width = (cls: string) =>
          (
            element.shadowRoot!.querySelector(`thead th.${cls}`) as HTMLElement
          ).getBoundingClientRect().width;
        expect(width('col-flow')).to.be.at.least(220);
        expect(width('col-last-run')).to.be.at.least(220);
        expect(width('col-trigger')).to.be.lessThan(width('col-flow'));
      } finally {
        host.remove();
      }
    });

    it('lists the flows in a table by default and counts them', async () => {
      const element = await renderFlows();

      expect(element.shadowRoot?.querySelector('table.flows-table')).to.exist;
      expect(element.shadowRoot?.querySelector('.flows-grid')).to.not.exist;
      expect(rowNames(element)).to.have.lengthOf(3);
      expect(
        element.shadowRoot
          ?.querySelector('list-toolbar [slot="count"]')
          ?.textContent?.trim()
      ).to.equal('3 flows');
    });

    it('filters by the search box and says how many of how many are left', async () => {
      const element = await renderFlows();
      const toolbar = element.shadowRoot?.querySelector('list-toolbar');
      toolbar?.dispatchEvent(
        new CustomEvent('search-change', {
          detail: { value: 'nightly' },
          bubbles: true,
          composed: true,
        })
      );
      await element.updateComplete;

      expect(rowNames(element)).to.deep.equal(['Nightly Report']);
      expect(
        element.shadowRoot
          ?.querySelector('list-toolbar [slot="count"]')
          ?.textContent?.trim()
      ).to.equal('1 of 3 flows');
    });

    it('filters by status', async () => {
      const element = await renderFlows();
      const status = element.shadowRoot?.querySelector(
        '.status-filter'
      ) as HTMLElement & { value: string[] };
      status.value = ['paused'];
      status.dispatchEvent(new CustomEvent('sl-change', { bubbles: true }));
      await element.updateComplete;

      expect(rowNames(element)).to.deep.equal(['Nightly Report']);
    });

    it('filters by the preset a flow was cloned from', async () => {
      const element = await renderFlows();
      // Preset names load only once the Type filter is opened (#1695).
      element.shadowRoot
        ?.querySelector('.preset-filter')
        ?.dispatchEvent(new CustomEvent('sl-show'));
      await waitUntil(
        () =>
          element.rows.some(
            (row: FlowListRow) => row.presetLabel === 'PR Review'
          ),
        'Preset names did not load'
      );
      const kind = element.shadowRoot?.querySelector(
        '.preset-filter'
      ) as HTMLElement & { value: string[] };
      kind.value = ['preset-review'];
      kind.dispatchEvent(new CustomEvent('sl-change', { bubbles: true }));
      await element.updateComplete;

      expect(rowNames(element)).to.deep.equal(['Pull Request Reviewer']);
    });

    it('says so when the filters match nothing', async () => {
      const element = await renderFlows();
      const toolbar = element.shadowRoot?.querySelector('list-toolbar');
      toolbar?.dispatchEvent(
        new CustomEvent('search-change', {
          detail: { value: 'no such flow' },
          bubbles: true,
          composed: true,
        })
      );
      await element.updateComplete;

      const state = element.shadowRoot?.querySelector('.empty-state');
      expect(state?.getAttribute('kind')).to.equal('no-results');
      expect(state?.getAttribute('heading')).to.contain(
        'No flows match these filters.'
      );
    });

    it('switches to cards and remembers the choice for the next visit', async () => {
      const element = await renderFlows();
      const toolbar = element.shadowRoot?.querySelector('list-toolbar');
      const cardsButton = toolbar?.shadowRoot?.querySelector(
        'sl-button[data-view="cards"]'
      ) as HTMLElement;
      cardsButton.click();
      await element.updateComplete;

      expect(element.shadowRoot?.querySelector('.flows-grid')).to.exist;
      expect(element.shadowRoot?.querySelector('table.flows-table')).to.not
        .exist;
      expect(localStorage.getItem('preloop.flows.view_mode')).to.equal('cards');

      fetchStub.restore();
      const revisited = await renderFlows();
      expect(revisited.shadowRoot?.querySelector('.flows-grid')).to.exist;
    });

    it('renders cards on a phone even though list is the stored choice', async () => {
      localStorage.setItem('preloop.flows.view_mode', 'list');
      const matchMedia = sinon.stub(window, 'matchMedia').callsFake(
        (query: string) =>
          ({
            matches: query.includes('max-width: 640px'),
            media: query,
            addEventListener: () => {},
            removeEventListener: () => {},
            addListener: () => {},
            removeListener: () => {},
            onchange: null,
            dispatchEvent: () => false,
          }) as unknown as MediaQueryList
      );
      try {
        const element = await renderFlows();
        expect(element.shadowRoot?.querySelector('.flows-grid')).to.exist;
        expect(element.shadowRoot?.querySelector('table.flows-table')).to.not
          .exist;
        // The phone borrowed the view; it did not overwrite the preference.
        expect(localStorage.getItem('preloop.flows.view_mode')).to.equal(
          'list'
        );
      } finally {
        matchMedia.restore();
      }
    });

    it('sorts by last run first and marks the sorted header', async () => {
      const element = await renderFlows();

      const headers = [
        ...(element.shadowRoot?.querySelectorAll('thead th') || []),
      ];
      const lastRun = headers.find((th) =>
        (th.textContent || '').includes('Last run')
      );
      expect(lastRun?.getAttribute('aria-sort')).to.equal('descending');
      // Newest run first, and the flow that never ran last.
      expect(rowNames(element)).to.deep.equal([
        'Pull Request Reviewer',
        'Issue Triage',
        'Nightly Report',
      ]);
    });

    it('sorts by name when the Flow header is clicked, and flips on a second click', async () => {
      const element = await renderFlows();
      const flowSort = element.shadowRoot?.querySelector(
        'button[data-sort-key="flow"]'
      ) as HTMLElement;

      flowSort.click();
      await element.updateComplete;
      expect(rowNames(element)).to.deep.equal([
        'Issue Triage',
        'Nightly Report',
        'Pull Request Reviewer',
      ]);
      expect(flowSort.closest('th')?.getAttribute('aria-sort')).to.equal(
        'ascending'
      );

      flowSort.click();
      await element.updateComplete;
      expect(rowNames(element)).to.deep.equal([
        'Pull Request Reviewer',
        'Nightly Report',
        'Issue Triage',
      ]);
      expect(flowSort.closest('th')?.getAttribute('aria-sort')).to.equal(
        'descending'
      );
    });

    it('opens a flow when Enter is pressed on its focused row', async () => {
      const element = await renderFlows();
      const go = sinon.stub(Router, 'go');
      try {
        const row =
          element.shadowRoot!.querySelector<HTMLElement>('tbody tr.flow-row')!;
        row.focus();
        row.dispatchEvent(
          new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
        );
        expect(go.calledOnce, 'Enter navigated').to.equal(true);
        expect(String(go.firstCall.args[0])).to.match(/^\/console\/flows\//);
      } finally {
        go.restore();
      }
    });

    it('gives every row a real link to its flow', async () => {
      const element = await renderFlows();
      const links = [
        ...(element.shadowRoot?.querySelectorAll<HTMLAnchorElement>(
          'tbody .flow-cell .row-link'
        ) || []),
      ];
      expect(links.map((link) => link.getAttribute('href'))).to.deep.equal([
        '/console/flows/flow-review',
        '/console/flows/flow-triage',
        '/console/flows/flow-nightly',
      ]);
    });

    it('advances the Last run cell when a run starts over the websocket', async () => {
      const ctor = customElements.get('flows-view') as unknown as {
        summaryRefreshDelayMs: number;
      };
      const delay = ctor.summaryRefreshDelayMs;
      const original = FLOWS[0].execution_stats;
      ctor.summaryRefreshDelayMs = 0;
      try {
        const element = await renderFlows();
        const firstRowText = () =>
          (
            element.shadowRoot?.querySelector('tbody tr.flow-row')
              ?.textContent || ''
          ).replace(/\s+/g, ' ');
        expect(firstRowText()).to.contain('Ran 10m ago');
        const summaryCalls = () =>
          fetchStub.getCalls().filter((call) => {
            const url = String(call.args[0]);
            return (
              url.includes('/api/v1/flows') &&
              !url.includes('/executions') &&
              !url.includes('/presets')
            );
          }).length;
        const before = summaryCalls();
        const presetsBefore = fetchStub
          .getCalls()
          .filter((call) => String(call.args[0]).includes('/presets')).length;

        // The server now reports a run that started just now.
        FLOWS[0].execution_stats = windowStats(2, 0, 1.2345, minutesAgo(0));
        const ws = element as unknown as {
          handleWebSocketMessage: (m: unknown) => void;
        };
        // A burst of events collapses into one summary request.
        ws.handleWebSocketMessage({
          type: 'execution_started',
          payload: { flow_id: 'flow-review' },
        });
        ws.handleWebSocketMessage({
          type: 'status_update',
          execution_id: 'exec-unknown',
          payload: { status: 'RUNNING' },
        });
        await waitUntil(
          () => !firstRowText().includes('Ran 10m ago'),
          'Last run did not advance'
        );
        await element.updateComplete;
        expect(firstRowText()).to.match(/Ran (just now|0m ago|<1m ago)/);
        expect(summaryCalls() - before).to.equal(1);
        expect(
          fetchStub
            .getCalls()
            .filter((call) => String(call.args[0]).includes('/presets')).length
        ).to.equal(presetsBefore);
      } finally {
        FLOWS[0].execution_stats = original;
        ctor.summaryRefreshDelayMs = delay;
      }
    });

    it('links the last run with its status from the summary (#1695)', async () => {
      const original = FLOWS[0].execution_stats;
      (FLOWS[0] as any).execution_stats = {
        ...windowStats(1, 0, 1.2345, minutesAgo(10)),
        last_run: {
          id: 'exec-from-summary',
          status: 'FAILED',
          start_time: minutesAgo(10),
          end_time: minutesAgo(9),
          trigger_subject: 'PR #77 Tighten the lexer',
          trigger_subject_url: null,
          trigger_subject_ci: 'GitHub Actions',
          trigger_subject_ci_url: null,
        },
      };
      try {
        const element = await renderFlows();
        const link = element.shadowRoot?.querySelector<HTMLAnchorElement>(
          'tbody tr.flow-row a.last-run'
        );
        expect(link?.getAttribute('href')).to.equal(
          '/console/flows/executions/exec-from-summary'
        );
        const text = (link?.textContent || '').replace(/\s+/g, ' ');
        expect(text).to.contain('PR #77 Tighten the lexer');
        expect(link?.querySelector('sl-badge')).to.exist;
        const row = element.shadowRoot?.querySelector('tbody tr.flow-row');
        expect((row?.textContent || '').replace(/\s+/g, ' ')).to.contain(
          'GitHub Actions'
        );
        // A narrow cell cuts the CI hint with an ellipsis, never mid-word
        // ("GitHub Ac") with nothing to say it was cut (B-10).
        const hint = link!.querySelector(
          '.execution-subject-ci'
        ) as HTMLElement;
        expect(getComputedStyle(hint).textOverflow).to.equal('ellipsis');
        expect(getComputedStyle(hint).overflow).to.equal('hidden');
        expect(
          fetchStub
            .getCalls()
            .some((call) => String(call.args[0]).includes('limit=200'))
        ).to.equal(false);
      } finally {
        FLOWS[0].execution_stats = original;
      }
    });

    it('shows the last run, the counts in range and the estimated spend', async () => {
      const element = await renderFlows();
      await waitUntil(
        () =>
          element.rows.some(
            (row: FlowListRow) => row.cost != null && row.cost > 0
          ),
        'Costs did not load'
      );
      await element.updateComplete;

      const firstRow = element.shadowRoot?.querySelector('tbody tr.flow-row');
      const text = (firstRow?.textContent || '').replace(/\s+/g, ' ');
      // The server's last run time, not a 200-run sample (#1695).
      expect(text).to.contain('Ran 10m ago');
      // Above a cent, two decimals (DESIGN.md, "Money").
      expect(text).to.contain('$1.23');

      const triage = element.rows.find(
        (row: FlowListRow) => row.id === 'flow-triage'
      );
      expect(triage?.runs).to.equal(2);
      expect(triage?.failed).to.equal(1);
    });

    it('states tokens before cost over the same window', async () => {
      const element = await renderFlows();
      await waitUntil(
        () =>
          element.rows.some(
            (row: FlowListRow) => row.cost != null && row.cost > 0
          ),
        'Costs did not load'
      );
      await element.updateComplete;

      const headers = [
        ...(element.shadowRoot?.querySelectorAll('thead th') || []),
      ].map((th) => (th.textContent || '').trim());
      expect(headers.indexOf('Tokens')).to.be.greaterThan(-1);
      expect(headers.indexOf('Tokens')).to.be.lessThan(
        headers.indexOf('$ est.')
      );

      const cells = [
        ...(element.shadowRoot?.querySelectorAll('tbody tr.flow-row td') || []),
      ];
      const tokenIndex = cells.findIndex((cell) =>
        cell.querySelector('token-figures')
      );
      const costIndex = cells.findIndex((cell) =>
        (cell.textContent || '').includes('$1.23')
      );
      expect(tokenIndex, 'tokens before cost').to.be.lessThan(costIndex);

      const figures = cells[tokenIndex].querySelector('token-figures')!;
      await (figures as unknown as { updateComplete: Promise<unknown> })
        .updateComplete;
      // One total in the list; the breakdown is a hover away and on the
      // flow's own page.
      const text = (figures.shadowRoot?.textContent || '')
        .replace(/\s+/g, ' ')
        .trim();
      expect(text).to.equal('15.5K');
      expect(
        figures.shadowRoot?.querySelector('.figures')?.getAttribute('title')
      ).to.contain('12,400 input tokens');
    });

    it('states no tokens beside a flow with no run in the range', async () => {
      const element = await renderFlows();
      const row = [
        ...(element.shadowRoot?.querySelectorAll('tbody tr.flow-row') || []),
      ].find((tr) => (tr.textContent || '').includes('Nightly Report'));
      const figures = row?.querySelector('token-figures')!;
      await (figures as unknown as { updateComplete: Promise<unknown> })
        .updateComplete;
      // Unknown, not zero: the same rule the spend cell follows.
      expect((figures.shadowRoot?.textContent || '').trim()).to.equal('-');
    });

    it('asks the server for the counts of the range it names', async () => {
      await renderFlows();
      const flowsCall = fetchStub
        .getCalls()
        .map((call) => String(call.args[0]))
        .find(
          (url) =>
            url.includes('/api/v1/flows') &&
            !url.includes('presets') &&
            !url.includes('executions')
        );
      expect(flowsCall, 'the flows request names the window').to.contain(
        'stats_since='
      );
    });

    it('states no spend beside a flow with no run in the range', async () => {
      const element = await renderFlows();
      const nightly = element.rows.find(
        (row: FlowListRow) => row.id === 'flow-nightly'
      );
      // The server reported spend against the flow but zero runs started in
      // the window. One period, one story: the cell says nothing rather than
      // printing money next to "No run in the last 30d".
      expect(nightly?.runs).to.equal(0);
      expect(nightly?.cost).to.equal(null);

      const row = [
        ...(element.shadowRoot?.querySelectorAll('tbody tr.flow-row') || []),
      ].find((tr) => (tr.textContent || '').includes('Nightly Report'));
      const text = (row?.textContent || '').replace(/\s+/g, ' ');
      expect(text).to.contain('No run in the last 30d');
      expect(text).to.not.contain('$0.33');
      expect(text).to.not.contain('$0.00');
    });

    it('states no spend when the server did not measure this window', async () => {
      // A server without `stats_since` answers lifetime stats only, so the
      // runs are counted from the executions sample and there is no figure
      // for this window. "-" says that; "$0.00" would claim the flow spent
      // nothing, which the page has no way of knowing.
      fetchStub = sinon
        .stub(window, 'fetch')
        .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = typeof input === 'string' ? input : input.toString();
          const method = (init?.method || 'GET').toUpperCase();
          const json = (data: unknown) =>
            new Response(JSON.stringify(data), {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            });
          if (url.endsWith('/auth/users/me'))
            return json({
              id: 'member',
              account_id: 'account',
              permissions: null,
            });
          if (url.includes('/api/v1/flows/presets')) return json([]);
          if (url.includes('/api/v1/flows/executions')) {
            return json(url.includes('status=') ? [] : EXECUTIONS);
          }
          if (url.includes('/api/v1/flows') && method === 'GET') {
            return json([
              {
                id: 'flow-review',
                name: 'Pull Request Reviewer',
                is_enabled: true,
                trigger_event_source: 'webhook',
                execution_stats: {
                  total_execs: 9,
                  running_execs: 0,
                  estimated_cost: 4.5,
                },
              },
            ]);
          }
          if (url.includes('/api/v1/trackers')) return json([]);
          return json({ detail: `Unhandled: ${method} ${url}` });
        });
      const element = (await fixture(
        html`<flows-view></flows-view>`
      )) as FlowsView;
      await waitUntil(
        () => !(element as any).isLoading,
        'Flows view did not finish loading'
      );
      // Without server window stats the runs come from the executions
      // sample, which can land after the list itself.
      const reviewRow = () =>
        element.rows.find(
          (candidate: FlowListRow) => candidate.id === 'flow-review'
        );
      await waitUntil(
        () => (reviewRow()?.runs ?? 0) > 0,
        'executions sample did not load'
      );
      await element.updateComplete;

      const row = reviewRow();
      expect(row?.countsFromServer).to.equal(false);
      expect(row?.runs).to.be.greaterThan(0);

      const cells = [
        ...(element.shadowRoot?.querySelectorAll(
          'tbody tr.flow-row td.numeric'
        ) || []),
      ];
      const cost = cells[cells.length - 1];
      expect((cost?.textContent || '').trim()).to.equal('-');
    });

    it('offers open, run, edit, pause and a separated danger delete in the kebab', async () => {
      const element = await renderFlows();
      const actions = element.shadowRoot?.querySelector(
        'tbody tr.flow-row resource-actions'
      ) as HTMLElement & { updateComplete: Promise<unknown> };
      await reachMenu(actions);
      const items = [
        ...(actions.shadowRoot?.querySelectorAll('sl-menu-item') || []),
      ];
      const labels = items.map((item) => (item.textContent || '').trim());
      expect(labels).to.deep.equal([
        'Open',
        'Run now',
        'Edit',
        'Pause',
        'Delete',
      ]);
      const del = items[items.length - 1];
      expect(del.classList.contains('danger-item'), 'Delete is the danger item')
        .to.be.true;
    });

    it('offers Resume, not Pause, on a paused flow and will not run it', async () => {
      const element = await renderFlows();
      const paused = element.rows.find(
        (row: FlowListRow) => row.id === 'flow-nightly'
      )!;
      const actions = (element as any).getRowActions(paused);
      expect(actions.map((action: any) => action.label)).to.include('Resume');
      expect(actions.find((action: any) => action.id === 'run-now').disabled).to
        .be.true;
    });

    it('disables Run now on a read-only review row and says why', async () => {
      const element = await renderFlows();
      const row = element.rows.find(
        (candidate: FlowListRow) => candidate.id !== 'flow-nightly'
      )!;
      const ciRow = { ...row, source: { ...row.source, ci_only: true } };
      const run = (element as any)
        .getRowActions(ciRow)
        .find((action: any) => action.id === 'run-now');
      expect(run.disabled).to.be.true;
      expect(run.tooltip).to.contain('CI identity');
    });

    it('keeps the kebab button inside its own cell', async () => {
      await loadShoelaceTokens();
      const element = await renderFlows();
      const cell = element.shadowRoot?.querySelector<HTMLElement>(
        'table.flows-table tbody td.actions-cell'
      );
      expect(cell, 'the actions cell renders').to.exist;
      const kebab = cell
        ?.querySelector('resource-actions')
        ?.shadowRoot?.querySelector<HTMLElement>('sl-dropdown > sl-button');
      expect(kebab, 'the kebab trigger renders').to.exist;

      const cellBox = cell!.getBoundingClientRect();
      const buttonBox = kebab!.getBoundingClientRect();
      expect(buttonBox.width, 'the kebab has its real width').to.be.greaterThan(
        30
      );
      expect(
        buttonBox.left,
        'the kebab is not cut off the left edge of its cell'
      ).to.be.at.least(cellBox.left);
      expect(
        buttonBox.right,
        'the kebab is not cut off the right edge of its cell'
      ).to.be.at.most(cellBox.right);
    });

    it('never paints an ellipsis beside the select box', async () => {
      await loadShoelaceTokens();
      const element = await renderFlows();
      const root = element.shadowRoot!;
      // The view's cell rule clips with an ellipsis; the shared select-cell
      // rule must win, or the checkbox plus template whitespace overruns the
      // 40px cell and the row shows a ".." beside the box.
      const cell = root.querySelector<HTMLElement>(
        'table.flows-table tbody td.select-cell'
      )!;
      expect(cell, 'the select cell renders').to.exist;
      expect(getComputedStyle(cell).overflow).to.equal('visible');
      expect(getComputedStyle(cell).textOverflow).to.equal('clip');

      // Header and row boxes on one x, though the view zeroes th padding.
      const head = root.querySelector(
        'table.flows-table thead th.select-cell list-select-checkbox'
      )!;
      const row = root.querySelector(
        'table.flows-table tbody td.select-cell list-select-checkbox'
      )!;
      expect(Math.round(head.getBoundingClientRect().left)).to.equal(
        Math.round(row.getBoundingClientRect().left)
      );
    });
  });

  describe('helpers', () => {
    function makeRow(overrides: Partial<FlowListRow> = {}): FlowListRow {
      return {
        id: 'flow-1',
        name: 'Alpha',
        presetLabel: 'Custom flow',
        presetValue: 'custom',
        icon: 'diagram-3',
        description: '',
        detailUrl: '/console/flows/flow-1',
        triggerLabel: 'Webhook',
        triggerTitle: 'Webhook',
        status: 'enabled',
        statusLabel: 'Enabled',
        lastRun: null,
        lastRunAt: null,
        runs: 0,
        failed: 0,
        cost: 0,
        tokenUsage: null,
        countsFromServer: true,
        source: { id: 'flow-1', name: 'Alpha' } as any,
        ...overrides,
      };
    }

    it('defaults to the list and only trusts a value it knows', () => {
      expect(loadInitialFlowsViewMode()).to.equal('list');
      localStorage.setItem('preloop.flows.view_mode', 'cards');
      expect(loadInitialFlowsViewMode()).to.equal('cards');
      localStorage.setItem('preloop.flows.view_mode', 'carousel');
      expect(loadInitialFlowsViewMode()).to.equal('list');
    });

    it('reads a flow status from what can start it', () => {
      expect(flowStatusOf({ is_enabled: false } as any)).to.equal('paused');
      expect(
        flowStatusOf({
          is_enabled: true,
          trigger_event_source: 'schedule',
          schedule_state: { active: false },
        } as any)
      ).to.equal('paused');
      expect(flowStatusOf({ is_enabled: true } as any)).to.equal('draft');
      expect(
        flowStatusOf({
          is_enabled: true,
          execution_stats: { total_execs: 3 },
        } as any)
      ).to.equal('enabled');
      expect(
        flowStatusOf({
          is_enabled: true,
          trigger_event_source: 'webhook',
        } as any)
      ).to.equal('enabled');
    });

    it('summarises a trigger on one line and never shows a raw id', () => {
      expect(
        flowTriggerSummary({
          trigger_event_source: 'webhook',
          trigger_event_types: ['pull_request_updated'],
        } as any).label
      ).to.equal('Webhook · Pull request updated');
      expect(
        flowTriggerSummary(
          {
            trigger_event_source: 'tracker-uuid',
            trigger_event_types: ['issue_created'],
          } as any,
          { 'tracker-uuid': 'Acme Jira' }
        ).label
      ).to.equal('Acme Jira · Issue created');
      expect(flowTriggerSummary({} as any).label).to.equal('Manual');
      expect(
        flowTriggerSummary({
          trigger_event_source: 'schedule',
          schedule_state: { active: true, description: 'Daily at 09:00' },
        } as any).label
      ).to.equal('Daily at 09:00');
    });

    it('sorts by a column and falls back to the name so rows never shuffle', () => {
      const rows = [
        makeRow({ id: 'b', name: 'Beta', runs: 2 }),
        makeRow({ id: 'a', name: 'Alpha', runs: 2 }),
        makeRow({ id: 'c', name: 'Gamma', runs: 9 }),
      ];
      expect(
        sortFlowListRows(rows, 'runs', 'desc').map((row) => row.name)
      ).to.deep.equal(['Gamma', 'Alpha', 'Beta']);
      expect(
        sortFlowListRows(rows, 'flow', 'asc').map((row) => row.name)
      ).to.deep.equal(['Alpha', 'Beta', 'Gamma']);
    });

    it('sorts tokens by the total the cell states', () => {
      // The list cell shows one total, and the column sorts by it, including
      // the in+out fallback when the payload has directions and no total.
      const rows = [
        makeRow({
          id: 'b',
          name: 'Beta',
          tokenUsage: { total_tokens: 15500, input_tokens: 12400 } as any,
        }),
        makeRow({
          id: 'c',
          name: 'Gamma',
          tokenUsage: { total_tokens: 900000, input_tokens: 100 } as any,
        }),
        makeRow({
          id: 'd',
          name: 'Delta',
          tokenUsage: {
            input_tokens: 400,
            output_tokens: 100,
            total_tokens: 0,
          } as any,
        }),
        makeRow({ id: 'a', name: 'Alpha', tokenUsage: null }),
      ];
      expect(
        sortFlowListRows(rows, 'tokens', 'desc').map((row) => row.name)
      ).to.deep.equal(['Gamma', 'Beta', 'Delta', 'Alpha']);
      expect(
        sortFlowListRows(rows, 'tokens', 'asc').map((row) => row.name)
      ).to.deep.equal(['Alpha', 'Delta', 'Beta', 'Gamma']);
    });

    it('matches the search against everything the row shows', () => {
      const rows = [
        makeRow({ id: 'a', name: 'Alpha', presetLabel: 'PR Review' }),
        makeRow({ id: 'b', name: 'Beta', triggerLabel: 'Daily at 09:00' }),
      ];
      const names = (query: string) =>
        filterFlowRows(rows, {
          query,
          presets: [],
          statuses: [],
        }).map((row) => row.name);
      expect(names('pr rev')).to.deep.equal(['Alpha']);
      expect(names('daily')).to.deep.equal(['Beta']);
      expect(names('')).to.deep.equal(['Alpha', 'Beta']);
    });

    it('treats "has failures" as its own status filter', () => {
      const rows = [
        makeRow({ id: 'a', name: 'Alpha', failed: 2 }),
        makeRow({ id: 'b', name: 'Beta', status: 'paused' }),
      ];
      expect(
        filterFlowRows(rows, {
          query: '',
          presets: [],
          statuses: ['failing'],
        }).map((row) => row.name)
      ).to.deep.equal(['Alpha']);
    });
  });

  describe('wave 7 review fixes', () => {
    const FLOWS = [
      {
        id: 'flow-review',
        name: 'Pull Request Reviewer',
        is_enabled: true,
        trigger_event_source: 'webhook',
        trigger_event_types: ['pull_request_updated'],
      },
    ];

    /** A backend timestamp without a zone, which is UTC. */
    const naive = (ms: number) =>
      new Date(ms).toISOString().replace('Z', '').replace('.000', '');

    function stubApi(options: { executions: unknown[]; flowsStatus?: number }) {
      return sinon
        .stub(window, 'fetch')
        .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = typeof input === 'string' ? input : input.toString();
          const method = (init?.method || 'GET').toUpperCase();
          const json = (data: unknown, status = 200) =>
            new Response(JSON.stringify(data), {
              status,
              headers: { 'Content-Type': 'application/json' },
            });

          if (url.endsWith('/api/v1/auth/users/me'))
            return json({
              id: 'member',
              account_id: 'account',
              permissions: ['view_flows'],
            });
          if (url.includes('/api/v1/flows/presets')) return json([]);
          if (url.includes('/api/v1/flows/executions')) {
            return json(url.includes('status=') ? [] : options.executions);
          }
          if (url.includes('/api/v1/flows/summary') && method === 'GET') {
            const status = options.flowsStatus ?? 200;
            return status === 200
              ? json(FLOWS)
              : json({ detail: 'Gateway timeout' }, status);
          }
          if (url.includes('/api/v1/account/gateway-usage/summary')) {
            return json({ usage_by_flow: [] });
          }
          if (url.includes('/api/v1/trackers')) return json([]);
          return json({ detail: `Unhandled: ${method} ${url}` });
        });
    }

    async function renderFlows(options: {
      executions: unknown[];
      flowsStatus?: number;
    }): Promise<FlowsView> {
      fetchStub = stubApi(options);
      const element = (await fixture(
        html`<flows-view></flows-view>`
      )) as FlowsView;
      await waitUntil(
        () => !(element as any).isLoading,
        'Flows view did not finish loading'
      );
      // The list deliberately renders before its execution sample arrives.
      // Date-window assertions need that separate read to finish as well.
      if (options.executions.length && (options.flowsStatus ?? 200) === 200)
        await waitUntil(
          () =>
            (element as any).executions.length === options.executions.length,
          'Flow execution fixtures did not finish loading'
        );
      await element.updateComplete;
      return element;
    }

    it('reads a zoneless run timestamp as UTC when it ranks the last run', async () => {
      const now = Date.now();
      const element = await renderFlows({
        executions: [
          {
            id: 'exec-zoneless-older',
            flow_id: 'flow-review',
            status: 'SUCCEEDED',
            // No zone: UTC, two hours back. Read as local time this run
            // jumps by the browser offset and can outrank the newer one.
            start_time: naive(now - 2 * 60 * 60 * 1000),
          },
          {
            id: 'exec-newer',
            flow_id: 'flow-review',
            status: 'SUCCEEDED',
            start_time: new Date(now - 60 * 60 * 1000).toISOString(),
          },
        ],
      });

      const row = element.rows.find(
        (candidate: FlowListRow) => candidate.id === 'flow-review'
      );
      expect(row?.runs).to.equal(2);
      expect(row?.lastRun?.id).to.equal('exec-newer');
    });

    it('keeps a zoneless run inside the window it belongs to', async () => {
      const element = await renderFlows({
        executions: [
          {
            id: 'exec-23h',
            flow_id: 'flow-review',
            status: 'SUCCEEDED',
            start_time: naive(Date.now() - 23 * 60 * 60 * 1000),
          },
        ],
      });
      (element as unknown as { range: string }).range = 'day';
      await element.updateComplete;

      const row = element.rows.find(
        (candidate: FlowListRow) => candidate.id === 'flow-review'
      );
      expect(row?.runs, '23h back is inside 24h in any timezone').to.equal(1);
    });

    it('cuts 30d at thirty days, not at a calendar month', async () => {
      const day = 24 * 60 * 60 * 1000;
      const element = await renderFlows({
        executions: [
          {
            id: 'exec-29d',
            flow_id: 'flow-review',
            status: 'SUCCEEDED',
            start_time: new Date(Date.now() - 29 * day).toISOString(),
          },
          {
            id: 'exec-30d-and-a-half',
            flow_id: 'flow-review',
            status: 'SUCCEEDED',
            start_time: new Date(Date.now() - 30.5 * day).toISOString(),
          },
        ],
      });

      const row = element.rows.find(
        (candidate: FlowListRow) => candidate.id === 'flow-review'
      );
      // A 31 day month used to stretch "30d" to 31 days.
      expect(row?.runs).to.equal(1);
      expect(row?.lastRun?.id).to.equal('exec-29d');
    });

    it('says which window the failures filter counts', async () => {
      const element = await renderFlows({ executions: [] });
      const option = [
        ...(element.shadowRoot?.querySelectorAll('sl-option') || []),
      ].find((candidate) => candidate.getAttribute('value') === 'failing');

      expect((option?.textContent || '').replace(/\s+/g, ' ').trim()).to.equal(
        'Failed in the last 30d'
      );
    });

    it('says the flows fetch failed instead of showing an empty account', async () => {
      const element = await renderFlows({
        executions: [],
        flowsStatus: 500,
      });

      const text = (element.shadowRoot?.textContent || '').replace(/\s+/g, ' ');
      expect(text).to.contain('Could not load your flows');
      expect(text).to.not.contain('No flows yet');
      // The reason, said once, with no odd aside about the list.
      expect(text.match(/Could not load your flows/g)).to.have.length(1);
      expect(text).to.not.contain('not empty');
      expect(text).to.contain('Try again in a moment.');
      // The failure no longer escapes loadData, so the rest of the page ran.
      expect((element as any).isLoading).to.be.false;
    });

    it('reloads the flows when the failure card is retried', async () => {
      const options = { executions: [], flowsStatus: 500 };
      const clock = sinon.useFakeTimers({ now: Date.now(), toFake: ['Date'] });
      try {
        const element = await renderFlows(options);
        const root = element.shadowRoot!;
        const windows = () =>
          fetchStub
            .getCalls()
            .map((call) => new URL(String(call.args[0]), location.origin))
            .filter((url) => url.pathname === '/api/v1/flows/summary')
            .map((url) => url.searchParams.get('stats_since'));
        const since = new Date(Date.now() - 30 * 86400000).toISOString();
        const address = location.href;
        expect(windows()).to.deep.equal([since]);
        expect(root.textContent).to.contain('Could not load your flows');
        const retry = root.querySelector<HTMLElement>(
          '.empty-card .empty-cta-btn'
        );
        expect(retry, 'the failure card offers a retry').to.exist;
        expect(retry!.textContent).to.contain('Try again');

        // The server recovers while the same authenticated reader stays put.
        options.flowsStatus = 200;
        retry!.click();
        await waitUntil(
          () => !element['isLoading'] && element.rows.length === 1
        );
        await element.updateComplete;

        expect(windows()).to.deep.equal([since, since]);
        expect(location.href).to.equal(address);
        expect(root.textContent).not.to.contain('Could not load your flows');
        expect(root.querySelector('table.flows-table')?.textContent).to.contain(
          FLOWS[0].name
        );
      } finally {
        clock.restore();
      }
    });
  });

  describe('Classic flow card navigation', () => {
    const viewport = { width: innerWidth, height: innerHeight };
    const detail = '/console/flows/flow-1';
    const options = { bubbles: true, composed: true, cancelable: true };
    const sandbox = sinon.createSandbox();
    let router: Router;
    let shell: Element;
    let view: FlowsView;
    let card: HTMLElement;
    let render: sinon.SinonSpy;
    let run: sinon.SinonStub;

    beforeEach(async () => {
      await setViewport({ width: 390, height: 844 });
      sandbox.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
      sandbox.stub(history, 'pushState');
      fetchStub = createFetchStub([
        {
          id: 'flow-1',
          name: 'Review changes',
          is_enabled: true,
          execution_stats: {
            since: '2026-01-01',
            runs: 1,
            last_run: {
              id: 'run-1',
              status: 'SUCCEEDED',
              start_time: '2026-01-02T00:00:00Z',
            },
          },
        },
      ]);
      const outlet = await fixture(html`<div></div>`);
      router = new Router(outlet);
      await router.setRoutes(
        [
          {
            path: '/console',
            component: 'section',
            children: [
              { path: 'flows', component: 'flows-view' },
              { path: 'flows/:id', component: 'article' },
              { path: 'flows/executions/:id', component: 'article' },
            ],
          },
        ],
        true
      );
      await router.render('/console/flows');
      shell = outlet.firstElementChild!;
      view = shell.querySelector<FlowsView>('flows-view')!;
      run = sandbox
        .stub(
          view as unknown as { triggerRun: FlowsView['triggerRun'] },
          'triggerRun'
        )
        .resolves();
      await waitUntil(() => !!view.shadowRoot!.querySelector('.flow-card'));
      card = view.shadowRoot!.querySelector<HTMLElement>('.flow-card')!;
      render = sandbox.spy(router, 'render');
    });

    afterEach(async () => {
      router.unsubscribe();
      sandbox.restore();
      await setViewport(viewport);
    });

    async function expectDestination(path: string): Promise<void> {
      expect(render.callCount).to.equal(1);
      await render.firstCall.returnValue;
      expect(router.location!.pathname + router.location!.search).to.equal(
        path
      );
      expect(router.getOutlet()!.firstElementChild).to.equal(shell);
      expect(shell.querySelector('article')?.isConnected).to.equal(true);
      expect(run.called).to.equal(false);
    }

    for (const [input, path] of [
      ['click', detail],
      ['touch', detail],
      ['Enter', detail],
      ['Edit', detail + '?edit=true'],
      ['last run', '/console/flows/executions/run-1'],
    ]) {
      it(`keeps the mounted parent on ${input} through the document router`, async () => {
        const root =
          input === 'Edit'
            ? card.querySelector('sl-button[href]')!.shadowRoot!
            : card;
        const link = root.querySelector<HTMLAnchorElement>(
          `a[href="${path}"]`
        )!;
        const go = sandbox.spy(Router, 'go');
        const click = oneEvent(link, 'click');
        if (input === 'Enter') {
          link.focus();
          await sendKeys({ press: 'Enter' });
        } else if (input === 'touch') {
          link.dispatchEvent(
            new PointerEvent('click', { ...options, pointerType: 'touch' })
          );
        } else link.click();
        expect((await click).defaultPrevented).to.equal(true);
        expect(go.called, 'card handled an anchor').to.equal(false);
        await expectDestination(path);
      });
    }

    it('leaves modified and auxiliary link gestures to the browser', () => {
      const link = card.querySelector<HTMLAnchorElement>('.flow-title a')!;
      const body = card.querySelector<HTMLElement>('.card-meta')!;
      for (const [type, init] of [
        ['click', { ctrlKey: true }],
        ['click', { metaKey: true }],
        ['click', { shiftKey: true }],
        ['click', { altKey: true }],
        ['click', { button: 1 }],
        ['auxclick', { button: 1 }],
        ['contextmenu', { button: 2 }],
      ] as const) {
        // Observe after the router, then keep the browser in the test document.
        let claimed: boolean | undefined;
        const observe = (event: Event): void => {
          claimed = event.defaultPrevented;
          event.preventDefault();
        };
        document.addEventListener(type, observe);
        link.dispatchEvent(new MouseEvent(type, { ...options, ...init }));
        document.removeEventListener(type, observe);
        expect(claimed).to.equal(false);
        body.dispatchEvent(new MouseEvent(type, { ...options, ...init }));
      }
      expect(render.called || run.called).to.equal(false);
    });

    it('opens the card background once and respects cancellation', async () => {
      const link = card.querySelector<HTMLAnchorElement>('.flow-title a')!;
      const body = card.querySelector<HTMLElement>('.card-meta')!;
      for (const target of [link, body]) {
        target.addEventListener('click', (event) => event.preventDefault(), {
          once: true,
        });
        target.click();
      }
      expect(render.called).to.equal(false);
      body.click();
      await expectDestination(detail);
    });

    it('only invokes Run now for its own uncancelled click', () => {
      const button = card
        .querySelector('sl-button[outline]')!
        .shadowRoot!.querySelector('button')!;
      button.addEventListener('click', (event) => event.preventDefault(), {
        once: true,
      });
      button.click();
      expect(run.called).to.equal(false);
      button.click();
      expect(run.calledOnce).to.equal(true);
      expect(render.called).to.equal(false);
    });

    for (const id of ['open', 'edit']) {
      it(`isolates selection and routes the menu's ${id} once`, async () => {
        card
          .querySelector('list-select-checkbox')!
          .shadowRoot!.querySelector('sl-checkbox')!
          .shadowRoot!.querySelector('input')!
          .click();
        await view.updateComplete;
        expect(view.selection.count).to.equal(1);
        const menu = card.querySelector('resource-actions')!;
        await reachMenu(menu);
        const actions = menu.shadowRoot!;
        actions.querySelector<HTMLElement>('sl-button[slot=trigger]')!.click();
        expect(render.called).to.equal(false);
        actions.querySelector<HTMLElement>(`[data-action="${id}"]`)!.click();
        await expectDestination(id === 'edit' ? detail + '?edit=true' : detail);
      });
    }
  });

  describe('card footer', () => {
    async function renderCards(flows: unknown[], executions: unknown[]) {
      localStorage.setItem('preloop.flows.view_mode', 'cards');
      fetchStub = sinon
        .stub(window, 'fetch')
        .callsFake(async (input: RequestInfo | URL) => {
          const url = typeof input === 'string' ? input : input.toString();
          const body = url.includes('/api/v1/flows/executions')
            ? url.includes('status=')
              ? []
              : executions
            : url.includes('/api/v1/flows/presets')
              ? []
              : flows;
          return new Response(JSON.stringify(body), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        });
      const element = fixtureSync<FlowsView>(html`<flows-view></flows-view>`);
      // The list renders before the fallback sample arrives, even when empty.
      const initialExecutions = (element as any).executions;
      await waitUntil(
        () =>
          !(element as any).isLoading &&
          (element as any).executions !== initialExecutions,
        'Flows and the separate execution sample did not finish loading'
      );
      await element.updateComplete;
      return element;
    }

    const FLOWS = [{ id: 'flow-1', name: 'Nightly Sync', is_enabled: true }];

    it('keeps private history out of cards, table links and in-flight actions', async () => {
      const sample = {
        id: 'private-run',
        flow_id: 'flow-1',
        status: 'RUNNING',
        start_time: new Date().toISOString(),
      };
      const element = await renderCards(
        [
          { ...FLOWS[0], execution_stats: null },
          { id: 'legacy', name: 'Legacy', is_enabled: true },
        ],
        [sample, { ...sample, id: 'visible-run', flow_id: 'legacy' }]
      );
      element['activeExecutions'] = [sample];
      await element.updateComplete;
      const root = element.shadowRoot!;
      const card = root.querySelector('[data-selection-id="flow-1"]')!;
      expect(card.querySelector('a[href="/console/flows/flow-1"]')).to.exist;
      expect(card.textContent).to.contain('Last run unavailable');
      expect(card.textContent).not.to.match(/\d+\s+runs|No run yet/);
      expect(root.querySelector('[href*="private-run"]')).to.be.null;
      expect(root.querySelector('[href*="visible-run"]')).to.exist;
      element['currentView'] = 'list';
      await element.updateComplete;
      const row = Array.from(root.querySelectorAll('tbody tr')).find((tr) =>
        tr.textContent?.includes('Nightly Sync')
      )!;
      expect(row.textContent).to.include('Last run unavailable');
      const numbers = Array.from(row.querySelectorAll('td.numeric'), (cell) =>
        cell.textContent?.trim()
      );
      expect(numbers.slice(0, 2)).to.deep.equal(['—', '—']);
      expect(element['executionActions'](sample)).to.deep.equal([]);
      expect(root.querySelector('[href*="private-run"]')).to.be.null;
      expect(root.querySelector('[href*="visible-run"]')).to.exist;
    });

    it('keeps one primary button on the page when cards are shown', async () => {
      const element = await renderCards(FLOWS, []);

      const cards = element.shadowRoot!.querySelectorAll('.flow-card');
      expect(cards.length).to.equal(1);
      // Every card carrying a filled Run now made the grid all-primary; the
      // page's single primary is Create flow in the header.
      const primaries = Array.from(
        element.shadowRoot!.querySelectorAll('sl-button[variant="primary"]')
      ).filter((button) => !button.closest('sl-dialog'));
      expect(primaries.length).to.equal(1);
      expect((primaries[0].textContent || '').trim()).to.contain('Create flow');
      const runNow = Array.from(
        element.shadowRoot!.querySelectorAll('.flow-card sl-button')
      ).find((button) => (button.textContent || '').includes('Run now'))!;
      expect(runNow.hasAttribute('outline')).to.be.true;
      expect(runNow.getAttribute('variant')).to.not.equal('primary');
    });

    it('shows the last run outcome and subject in the card footer', async () => {
      const element = await renderCards(FLOWS, [
        {
          id: 'exec-1',
          flow_id: 'flow-1',
          flow_name: 'Nightly Sync',
          status: 'SUCCEEDED',
          start_time: new Date(Date.now() - 31 * 60 * 1000).toISOString(),
          end_time: new Date(Date.now() - 30 * 60 * 1000).toISOString(),
          trigger_subject: 'preloop/preloop #138',
        },
      ]);

      const footer = element.shadowRoot!.querySelector('.card-last-run')!;
      expect(footer).to.exist;
      expect(footer.textContent).to.contain('Succeeded');
      expect(footer.textContent).to.contain('preloop/preloop #138');
      expect(footer.getAttribute('href')).to.contain(
        '/console/flows/executions/exec-1'
      );
    });

    it('says a flow has never run rather than inventing an outcome', async () => {
      const element = await renderCards(FLOWS, []);

      const footer = element.shadowRoot!.querySelector('.card-last-run')!;
      expect((footer.textContent || '').trim()).to.equal('No run yet');
    });
  });

  it('names the type and status filters for a screen reader', async () => {
    fetchStub = createFetchStub(
      [{ id: 'flow-1', name: 'Nightly sweep', is_enabled: true }],
      []
    );
    const element = (await fixture(
      html`<flows-view></flows-view>`
    )) as FlowsView;
    await waitUntil(() => !(element as any).isLoading);
    await element.updateComplete;

    const type = element.shadowRoot!.querySelector('sl-select.preset-filter');
    const status = element.shadowRoot!.querySelector('sl-select.status-filter');
    expect(type?.getAttribute('label')).to.equal('Flow type');
    expect(status?.getAttribute('label')).to.equal('Flow status');
  });

  it('asks before removing a saved preset and reports a failure', async () => {
    resetConfirmDialogForTests();
    const deletes: string[] = [];
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();
        const json = (data: unknown, status = 200) =>
          new Response(JSON.stringify(data), {
            status,
            headers: { 'Content-Type': 'application/json' },
          });
        if (method === 'DELETE') {
          deletes.push(url);
          return json({ detail: 'Preset is in use' }, 500);
        }
        if (url.includes('/api/v1/flows/presets')) {
          return json([
            { id: 'preset-1', name: 'Team triage', account_id: 'acct-1' },
          ]);
        }
        return json([]);
      });
    const element = (await fixture(
      html`<flows-view></flows-view>`
    )) as FlowsView;
    await waitUntil(() => (element as any).presets?.length === 1);
    await element.updateComplete;

    const remove = () =>
      [...element.shadowRoot!.querySelectorAll('.flow-card sl-button')]
        .map((button) => button as HTMLElement)
        .find((button) => button.textContent?.trim() === 'Remove')!;
    const answer = async (label: string) => {
      let target: HTMLElement | undefined;
      let dialog: Element | null = null;
      await waitUntil(() => {
        dialog = document.body.querySelector('confirm-dialog');
        target = [
          ...((dialog as Element | null)?.shadowRoot?.querySelectorAll(
            'sl-button'
          ) || []),
        ]
          .map((button) => button as HTMLElement)
          .find((button) => button.textContent?.trim() === label);
        return Boolean(target);
      });
      const text = (dialog as Element | null)?.shadowRoot?.textContent || '';
      target!.click();
      return text;
    };

    try {
      remove().click();
      const asked = await answer('Cancel');
      expect(asked).to.contain('Remove "Team triage"?');
      await new Promise((resolve) => setTimeout(resolve, 20));
      expect(deletes, 'nothing is deleted on Cancel').to.have.length(0);

      remove().click();
      await answer('Remove preset');
      await waitUntil(() =>
        [...document.body.querySelectorAll('sl-alert')].some((alert) =>
          alert.textContent?.includes('Could not remove the preset')
        )
      );
      expect(deletes).to.have.length(1);
    } finally {
      resetConfirmDialogForTests();
      // Hide rather than remove: a toast removes itself from the toast stack
      // once hidden, and pulling it out first makes that removal throw.
      await Promise.all(
        [...document.body.querySelectorAll('sl-alert')].map((alert) =>
          (alert as HTMLElement & { hide: () => Promise<void> }).hide()
        )
      );
    }
  });

  it('labels the preset card action Use preset', async () => {
    fetchStub = createFetchStub(
      [],
      [{ id: 'preset-1', name: 'Office Reviewer' }]
    );
    const element = (await fixture(
      html`<flows-view></flows-view>`
    )) as FlowsView;

    await waitUntil(
      () => !(element as any).isLoading,
      'Flows view did not finish loading'
    );
    await waitUntil(
      () => (element as any).presets?.length === 1,
      'Presets did not load'
    );
    await element.updateComplete;

    const buttons = Array.from(
      element.shadowRoot!.querySelectorAll('.flow-card sl-button')
    );
    expect(
      buttons.some((button) =>
        (button.textContent || '').includes('Use preset')
      )
    ).to.be.true;
    expect(element.shadowRoot!.textContent).to.not.include('Use template');
  });
  /**
   * The runs in flight on the Flows page: what is shown, what can be stopped,
   * and whether the numbers keep up with the database.
   */
  describe('runs in flight', () => {
    const FLOW = {
      id: 'flow-1',
      name: 'Automated runs',
      description: '',
      trigger_event_source: 'github',
      trigger_event_types: ['issue_labeled'],
      is_active: true,
    };

    const run = (id: string, status: string) => ({
      id,
      flow_id: 'flow-1',
      flow_name: 'Automated runs',
      status,
      start_time: '2026-09-15T15:25:00Z',
      end_time: null,
    });

    let active: unknown[];
    let stopped: string[];

    async function view(): Promise<FlowsView> {
      // Give the run actions their real width even when this suite runs alone.
      await loadShoelaceTokens();
      // The summary can finish before the independent runs request. Exercise
      // that order even when both stubbed responses would resolve immediately.
      const summaryReady = sinon.promise<void>();
      fetchStub = sinon
        .stub(window, 'fetch')
        .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = typeof input === 'string' ? input : input.toString();
          const method = (init?.method || 'GET').toUpperCase();
          const json = (data: unknown) =>
            new Response(JSON.stringify(data), {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            });
          if (url.includes('/command') && method === 'POST') {
            stopped.push(url);
            return json({ status: 'stopped' });
          }
          if (url.includes('/api/v1/flows/executions') && method === 'GET') {
            if (!url.includes('status=')) return json([]);
            await summaryReady;
            return json(active);
          }
          if (url.includes('/api/v1/flows/presets')) return json([]);
          if (url.includes('/api/v1/flows') && method === 'GET') {
            return json([FLOW]);
          }
          if (url.includes('/api/v1/trackers')) return json([]);
          return json({ detail: `Unhandled: ${method} ${url}` });
        });

      const element = await fixture<FlowsView>(html`<flows-view></flows-view>`);
      try {
        await waitUntil(
          () => !element['isLoading'],
          'Flows view did not finish loading'
        );
      } finally {
        summaryReady.resolve(undefined);
      }
      await waitUntil(
        () => element['activeExecutions'].length === active.length,
        'Runs in flight did not load'
      );
      await element.updateComplete;
      return element;
    }

    async function confirmStop(): Promise<void> {
      await new Promise((resolve) => setTimeout(resolve, 20));
      const dialog = document.body.querySelector('confirm-dialog') as
        (HTMLElement & { updateComplete: Promise<unknown> }) | null;
      expect(dialog, 'confirm-dialog is mounted').to.exist;
      await dialog!.updateComplete;
      const button = [
        ...(dialog!.shadowRoot?.querySelectorAll('sl-button') || []),
      ].find((candidate) => candidate.textContent?.trim() === 'Cancel run');
      expect(button, 'the dialog offers Cancel run').to.exist;
      (button as HTMLElement).click();
      await new Promise((resolve) => setTimeout(resolve, 20));
    }

    const items = (element: FlowsView) =>
      Array.from(element.shadowRoot!.querySelectorAll('.execution-item'));

    beforeEach(() => {
      active = [];
      stopped = [];
      resetConfirmDialogForTests();
    });

    afterEach(() => {
      resetConfirmDialogForTests();
      document.body
        .querySelectorAll('confirm-dialog')
        .forEach((d) => d.remove());
    });

    it('lists a queued run, not just the ones already started', async () => {
      active = [run('exec-pending', 'PENDING'), run('exec-running', 'RUNNING')];
      const element = await view();

      expect(items(element).length, 'a queued run is a run in flight').to.equal(
        2
      );
      expect(element.shadowRoot!.textContent).to.contain('Pending');
    });

    it('offers Stop on a run that has not started yet', async () => {
      active = [run('exec-pending', 'PENDING')];
      const element = await view();

      const ids = (
        element as unknown as {
          executionActions: (e: unknown) => { id: string }[];
        }
      )
        .executionActions(active[0])
        .map((action) => action.id);
      expect(ids).to.contain('cancel');
    });

    it('reads STOPPED straight after the stop, without a reload', async () => {
      active = [run('exec-pending', 'PENDING')];
      const element = await view();

      // The server now answers with nothing in flight, as the database does.
      const stopping = (
        element as unknown as {
          stopExecution: (e: unknown) => Promise<void>;
        }
      ).stopExecution(active[0]);
      active = [];
      await confirmStop();
      await stopping;
      await element.updateComplete;

      expect(stopped.length, 'the stop command was sent').to.equal(1);
      expect(stopped[0]).to.contain('exec-pending');
      expect(
        (
          element as unknown as { activeExecutions: { status: string }[] }
        ).activeExecutions.every((e) => e.status !== 'PENDING')
      ).to.equal(true);
      expect(items(element).length).to.equal(0);
    });

    it('drops a finished run from the in-flight list on a status update', async () => {
      active = [run('exec-pending', 'PENDING')];
      const element = await view();
      expect(items(element).length).to.equal(1);

      (
        element as unknown as {
          handleWebSocketMessage: (m: unknown) => void;
        }
      ).handleWebSocketMessage({
        type: 'status_update',
        execution_id: 'exec-pending',
        payload: { status: 'STOPPED', end_time: '2026-09-15T15:30:00Z' },
      });
      await element.updateComplete;

      expect(
        (element as unknown as { activeExecutions: unknown[] }).activeExecutions
          .length,
        'a stopped run is not in flight'
      ).to.equal(0);
      expect(items(element).length).to.equal(0);
    });

    it('opens a run in flight through a real link and a labelled arrow', async () => {
      active = [run('exec-running', 'RUNNING')];
      const element = await view();

      const item = items(element)[0];
      const link = item.querySelector('a.row-link');
      expect(link?.getAttribute('href')).to.equal(
        '/console/flows/executions/exec-running'
      );
      expect(link?.textContent?.trim()).to.equal('Automated runs');
      const arrow = item.querySelector('sl-icon-button[name="arrow-right"]');
      expect(arrow?.getAttribute('href')).to.equal(
        '/console/flows/executions/exec-running'
      );
      expect(arrow?.getAttribute('label')).to.equal(
        'Open run of Automated runs'
      );
      expect(item.querySelector('sl-button')).to.equal(null);
    });

    it('colours run status the way the executions pages do', async () => {
      active = [run('exec-running', 'RUNNING'), run('exec-pending', 'PENDING')];
      const element = await view();

      const chips = items(element).map((item) =>
        item.querySelector('sl-badge.status-chip')
      );
      // Neutral in flight, as on the executions pages (DESIGN.md Chips).
      expect(chips[0]?.getAttribute('variant')).to.equal('neutral');
      expect(chips[0]?.textContent?.trim()).to.equal('Running');
      expect(chips[1]?.getAttribute('variant')).to.equal('neutral');
      expect(chips[1]?.textContent?.trim()).to.equal('Pending');
      const chip = (
        element as unknown as {
          renderRunStatusChip: (status: string) => unknown;
        }
      ).renderRunStatusChip('TIMEOUT') as { values: unknown[] };
      expect(chip.values).to.include('danger');
    });

    it('recounts the runs in flight when the tab becomes visible again', async () => {
      active = [run('exec-pending', 'PENDING')];
      const element = await view();
      expect(items(element).length).to.equal(1);

      // Stopped from somewhere else: no websocket update ever arrives for a
      // run that was never dispatched.
      active = [];
      skipTime();
      document.dispatchEvent(new Event('visibilitychange'));

      await waitUntil(
        () =>
          (element as unknown as { activeExecutions: unknown[] })
            .activeExecutions.length === 0,
        'the Flows page kept counting stopped runs'
      );
      await element.updateComplete;
      expect(items(element).length).to.equal(0);
    });
  });
});
