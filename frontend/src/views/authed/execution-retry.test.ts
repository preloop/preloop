import { setViewport } from '@web/test-runner-commands';
import { aTimeout, expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { resetConfirmDialogForTests } from '../../components/confirm-dialog';
import type { ResourceAction } from '../../components/resource-actions';
import { ConsoleReadCache } from '../../console-read-cache';
import {
  currentConsoleSession,
  setConsoleSession,
} from '../../console-session';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import { FlowExecutionView } from './flow-execution-view';
import './flow-executions-view';
import type { FlowExecutionsView } from './flow-executions-view';
import { retryDisplayedRun } from './execution-retry';

describe('Classic repair retry', () => {
  let permissions: string[];
  let requests: string[];
  let status: string;
  let reason: string;
  const flow = { id: 'flow', name: 'Example flow', agent_type: 'example' };
  const row = () => ({
    id: 'repair',
    flow_id: flow.id,
    start_time: '2026-03-01T10:00:00Z',
    end_time: '2026-03-01T10:02:00Z',
    status,
    resume_of: 'publisher',
    cost_withheld: true,
  });

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-only');
    permissions = ['view_flows', 'execute_flows'];
    setConsoleSession({
      enabled: false,
      permissions,
      cache: new ConsoleReadCache({
        account: 'example',
        person: 'member',
        effectivePerson: 'member',
        scope: 'scope',
        accessRevision: 'one',
      }),
    });
    requests = [];
    status = 'FAILED';
    reason = 'repair_runtime_failed';
    sinon.stub(unifiedWebSocketManager, 'connect').resolves();
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const path = new URL(String(input), location.origin).pathname;
      if (path.endsWith('/auth/users/me'))
        return Response.json({
          id: 'member',
          account_id: 'example',
          permissions,
        });
      if (path.endsWith('/refinalize'))
        return Response.json({ eligible: false });
      if (init?.method === 'POST' && path.endsWith('/retry')) {
        requests.push(path);
        return Response.json({ detail: 'Head changed' }, { status: 401 });
      }
      if (path.endsWith('/flows/summary')) return Response.json([flow]);
      if (path.endsWith('/flows/flow')) return Response.json(flow);
      if (path.endsWith('/executions'))
        return Response.json([{ ...row(), repair_stop_reason: reason }]);
      if (path.endsWith('/executions/repair'))
        return Response.json({
          ...row(),
          trigger_event_details: {
            type: 'implementation_feedback',
            _resume: { thread_id: 'thread', resume_root: 'publisher' },
          },
          result: { continuation: { stop_reason: reason } },
        });
      if (path.endsWith('/logs') || path.endsWith('/gateway-events'))
        return Response.json({ logs: [], source: 'database' });
      return Response.json({});
    });
  });
  afterEach(() => {
    sinon.restore();
    resetConfirmDialogForTests();
    document.querySelectorAll('sl-alert').forEach((alert) => alert.remove());
    setConsoleSession(null);
    localStorage.clear();
  });

  async function mount(detail: boolean) {
    const view = detail
      ? await fixture<FlowExecutionView>(
          html`<flow-execution-view
            .executionId=${'repair'}
          ></flow-execution-view>`
        )
      : await fixture<FlowExecutionsView>(
          html`<flow-executions-view></flow-executions-view>`
        );
    const action = () =>
      view.shadowRoot
        ?.querySelector<HTMLElement & { actions: ResourceAction[] }>(
          detail ? '.header-actions resource-actions' : 'tbody resource-actions'
        )
        ?.actions.find((item) => item.id === 'retry');
    await waitUntil(() => !!action() && !action()?.disabled, 'retry action');
    return { view, retry: action()! };
  }

  async function dialog() {
    const root = () => document.querySelector('confirm-dialog')?.shadowRoot;
    await waitUntil(
      () => !!root()?.querySelector('[data-testid=confirm-dialog-confirm]')
    );
    return root()!;
  }

  for (const detail of [false, true]) {
    const page = detail ? 'detail' : 'list';
    for (const stop of ['repair_runtime_failed', 'turn_budget_exhausted']) {
      for (const outcome of ['FAILED', 'TIMED_OUT']) {
        it(`confirms one ${page} attempt for ${outcome} and ${stop} without replay`, async () => {
          status = outcome;
          reason = stop;
          const { retry } = await mount(detail);
          retry.onClick?.();
          retry.onClick?.();
          const root = await dialog();
          expect(root.textContent).to.contain('automatic turns unchanged');
          expect(root.textContent).to.contain('normal spending limits');
          // A refreshed frame for the same reader can retain the grant.
          setConsoleSession({
            ...currentConsoleSession()!,
            permissions: [...permissions],
          });
          root
            .querySelector<HTMLElement>('[data-testid=confirm-dialog-confirm]')!
            .click();
          await waitUntil(() => requests.length > 0);
          await aTimeout(0);
          expect(requests).to.eql(['/api/v1/flows/executions/repair/retry']);
        });
      }
    }
    for (const change of [
      'selection',
      'permission',
      'updated grant',
      'identity',
      'cancel',
    ]) {
      it(`refuses a stale ${page} confirmation after ${change}`, async () => {
        const { view, retry } = await mount(detail);
        retry.onClick?.();
        const root = await dialog();
        if (change === 'permission') permissions.splice(1);
        if (change === 'updated grant') {
          setConsoleSession({
            ...currentConsoleSession()!,
            permissions: ['view_flows'],
          });
        }
        if (change === 'identity')
          localStorage.setItem('accessToken', 'different-test-reader');
        if (change === 'selection') {
          if (view instanceof FlowExecutionView) view.executionId = 'another';
          else await view.loadExecutions();
        }
        root
          .querySelector<HTMLElement>(
            change === 'cancel'
              ? 'sl-button.cancel'
              : '[data-testid=confirm-dialog-confirm]'
          )!
          .click();
        await aTimeout(10);
        expect(requests).to.be.empty;
      });
    }
  }

  it('keeps the detail retry control reachable on a phone', async () => {
    const viewport = { width: window.innerWidth, height: window.innerHeight };
    try {
      await setViewport({ width: 390, height: 844 });
      status = 'TIMED_OUT';
      const { view } = await mount(true);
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

  it('only opens a returned child of the captured flow', async () => {
    const opened: string[] = [];
    const failures: string[] = [];
    const stub = window.fetch as sinon.SinonStub;
    for (const result of [
      {},
      { id: 'repair' },
      { id: 'child', flow_id: 'other' },
      { id: 'child', flow_id: 'flow' },
    ]) {
      stub.resolves(Response.json(result));
      const pending = retryDisplayedRun(
        rowForRetry(),
        flow,
        new AbortController().signal,
        () => true,
        () => false,
        (id) => opened.push(id),
        (message) => failures.push(message)
      );
      (await dialog())
        .querySelector<HTMLElement>('[data-testid=confirm-dialog-confirm]')!
        .click();
      await pending;
      resetConfirmDialogForTests();
    }
    expect(opened).to.eql(['child']);
    expect(failures).to.have.length(3);
  });

  function rowForRetry() {
    return { ...row(), repair_stop_reason: reason };
  }
});
