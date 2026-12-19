import { expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import {
  getUserProfile,
  invalidateApiCaches,
  onUserProfileRead,
} from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import {
  visibleDeliveryReport,
  visibleEvent,
  visibleExecution,
} from './execution-cost';
import { detail as reportDetail } from './test-delivery-report';
import './flow-execution-view';
import './flow-executions-view';
import type { FlowExecutionView } from './flow-execution-view';
import type { FlowExecutionsView } from './flow-executions-view';

describe('execution cost access', () => {
  const originalTitle = document.title;
  const full = ['view_flows', 'view_cost'];
  const run = {
    id: 'run',
    flow_id: 'flow',
    flow_name: 'Example',
    status: 'STOPPED',
    start_time: '2026-03-10T10:00:00Z',
    end_time: '2026-03-10T10:10:00Z',
    estimated_cost: 0.42,
    total_tokens: 110,
    tool_calls_count: 3,
    resume_of: 'original',
    resume_totals: { estimated_cost: 0.68, total_tokens: 220 },
  };
  let reads: string[];
  let row: Record<string, unknown>;
  let logs: unknown[];
  let flowId: string;
  let evidence: () => Promise<Response>;
  let refused: boolean;
  let refusedPath: string;
  let metrics: () => Promise<Response>;
  let gateway: () => Promise<Response>;
  let detail: () => Promise<Response>;
  let lifecycle: () => Promise<Response>;
  let treeWithheld: boolean;
  let caseRead: (() => Promise<Response>) | undefined;
  let profile: () => Promise<Response>;
  let element: FlowExecutionView | FlowExecutionsView;

  function session(permissions: string[] | null, enabled = false): void {
    setConsoleSession({
      enabled,
      permissions,
      cache: new ConsoleReadCache({
        account: 'account',
        person: 'person',
        effectivePerson: 'member',
        scope: 'scope',
        accessRevision: permissions?.join(',') ?? '*',
      }),
    });
  }

  beforeEach(() => {
    localStorage.setItem('accessToken', 'inert');
    history.replaceState({}, '', '/console/flows/executions');
    reads = [];
    logs = [];
    flowId = 'flow';
    refused = false;
    refusedPath = '';
    evidence = async () => Response.json({}, { status: 404 });
    invalidateApiCaches();
    row = { ...run };
    treeWithheld = false;
    caseRead = undefined;
    lifecycle = async () => Response.json({}, { status: 404 });
    detail = async () => Response.json(row);
    gateway = async () =>
      Response.json({
        logs: [
          {
            id: 'event',
            timestamp: run.start_time,
            execution_id: 'run',
            type: 'model_gateway_call',
            payload: { estimated_cost: 0.31, total_tokens: 110 },
          },
        ],
      });
    profile = async () => Response.json({ permissions: full });
    metrics = async () =>
      Response.json({
        tool_calls: 3,
        estimated_cost: 0.42,
        has_pricing: true,
        token_usage: { total_tokens: 110 },
      });
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(unifiedWebSocketManager, 'onStateChange').returns(() => {});
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const path = new URL(String(input), location.origin).pathname;
      reads.push(path);
      if ((init?.method ?? 'GET') !== 'GET')
        throw new Error('Unexpected write');
      if (refusedPath && path.endsWith(refusedPath))
        return Response.json({}, { status: 403 });
      if (path.endsWith('/users/me')) return profile();
      if (path.endsWith('/runtime-sessions')) {
        const first = reads.filter((p) => p === path).length === 1;
        return Response.json({
          items: [
            {
              id: 'session',
              flow_execution_id: run.id,
              cost_is_known: true,
              estimated_cost: first ? 2.45 : 3.67,
            },
          ],
          total: 1,
        });
      }
      if (path.endsWith('/cases/run/run') && caseRead) return caseRead();
      if (path.endsWith('/cases/run/run'))
        return Response.json({
          kind: 'run',
          id: run.id,
          flow_id: run.flow_id,
          status: run.status,
          attempts: [],
          links: [],
          publications: [],
          cost: {
            metered: true,
            estimated_cost: run.estimated_cost,
            spend_href: '/console/spend?flow_execution_id=run',
          },
        });
      if (path.endsWith('/executions')) return Response.json([row]);
      if (path.endsWith('/executions/run'))
        return refused ? Response.json({}, { status: 403 }) : detail();
      if (path.endsWith('/evidence-status')) return evidence();
      if (path.endsWith('/lifecycle')) return lifecycle();
      if (path.endsWith('/flows/flow'))
        return Response.json({
          id: flowId,
          name: 'Example',
          agent_config: { limits: { max_usd: 10 } },
        });
      if (path.endsWith('/tree'))
        return Response.json({
          execution_id: run.id,
          root_execution_id: run.id,
          execution: treeWithheld
            ? { ...run, cost_withheld: true, total_tokens: null }
            : run,
          executions: [
            {
              ...run,
              id: 'child',
              parent_execution_id: run.id,
              flow_name: 'Delegated',
              estimated_cost: 0.36,
            },
          ],
          rollup: {
            total: 1,
            by_status: { STOPPED: 1 },
            total_tokens: treeWithheld ? undefined : 110,
            total_estimated_cost: 0.36,
          },
        });
      if (path.endsWith('/metrics')) return metrics();
      if (path.endsWith('/flows/summary')) return Response.json([]);
      if (path.endsWith('/logs')) return Response.json({ logs });
      if (path.endsWith('/gateway-events')) return gateway();
      return Response.json({}, { status: 404 });
    });
  });

  afterEach(() => {
    element?.remove();
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    document.title = originalTitle;
    sinon.restore();
    localStorage.clear();
  });

  const text = (): string => element.shadowRoot!.textContent ?? '';
  const count = (): number =>
    reads.filter((path) => path.endsWith('/metrics')).length;
  async function mount(list = false, modern = false): Promise<void> {
    if (list) {
      element = document.createElement(
        'flow-executions-view'
      ) as FlowExecutionsView;
    } else {
      element = document.createElement(
        'flow-execution-view'
      ) as FlowExecutionView;
      element.executionId = 'run';
    }
    document.body.append(element);
    await waitUntil(
      () =>
        !!element.shadowRoot!.querySelector(
          modern
            ? 'work-case preloop-execution-tree'
            : '[data-testid="resume-of-link"]'
        )
    );
    await element.updateComplete;
  }

  for (const list of [false, true]) {
    const name = list ? 'list' : 'detail';
    it(`keeps the ${name} continuation link without inventing a missing count`, async () => {
      session(full);
      row.resume_totals = { estimated_cost: 0.68 };
      await mount(list);
      const line = element.shadowRoot!.querySelector(
        '[data-testid="resume-line"]'
      )!;
      expect(line.textContent).to.include('$0.68');
      expect(line.textContent).not.to.match(/·\s*0\s*·/);
    });
    for (const withheld of [false, true]) {
      it(`keeps ${name} links without usage on ${withheld ? 'server refusal' : 'legacy priced rows'}`, async () => {
        session(withheld ? full : ['view_flows']);
        row.cost_withheld = withheld;
        row.result = { gateway_metered: false };
        await mount(list);
        expect(text()).not.to.match(
          /\$0\.42|\$0\.68|not metered|not priced|220|110/i
        );
        expect(
          element.shadowRoot!.querySelector('[data-testid="resume-of-link"]')
        ).to.exist;
        expect(count()).to.equal(0);
        if (!list) {
          expect(
            element.shadowRoot!.querySelector('[data-testid="strip-cost"]')
          ).not.to.exist;
          await waitUntil(
            () => !!element.shadowRoot!.querySelector('preloop-gateway-event')
          );
          const event = element.shadowRoot!.querySelector(
            'preloop-gateway-event'
          );
          expect(event).to.exist;
          expect(event!.shadowRoot!.textContent).not.to.include('$0.31');
          expect(event!.shadowRoot!.textContent).not.to.include('110 tokens');
          const tree = element.shadowRoot!.querySelector(
            'preloop-execution-tree'
          )!.shadowRoot!;
          await waitUntil(
            () => !!tree.querySelector('[data-testid="execution-tree"]')
          );
          expect(tree.textContent).to.include('Delegated');
          expect(tree.textContent).not.to.match(/\$0\.42|\$0\.36|110 tokens/);
          expect(
            element.shadowRoot!.querySelector('[data-testid="strip-tools"]')
          ).to.exist;
        }
      });
    }
    it(`keeps authorized OSS ${name} costs`, async () => {
      session(null);
      await mount(list);
      expect(text()).to.include('$0.42');
      expect(text()).to.include('$0.68');
      expect(text()).to.include('220');
      expect(count()).to.equal(list ? 0 : 1);
    });
  }

  it('rejects foreign live status and clears a hidden token sort even without status', async () => {
    session(full);
    await mount(true);
    const list = element as FlowExecutionsView;
    list['table'].setSorting([{ id: 'tokens-in', desc: true }]);
    const send = (payload: Record<string, unknown>) =>
      list.handleWebSocketMessage({
        type: 'status_update',
        execution_id: run.id,
        payload,
      });
    send({ flow_id: 'other', status: 'RUNNING', cost_withheld: true });
    send({ execution_id: 'other', status: 'RUNNING', cost_withheld: true });
    expect(list['executions'][0]!.status).to.equal('STOPPED');
    expect(list['executions'][0]!.estimated_cost).to.equal(0.42);
    send({ cost_withheld: true });
    await list.updateComplete;
    expect(list['table'].sorting).to.deep.equal([]);
    expect(text()).not.to.match(/\$0\.42|\$0\.68|220/);
  });

  it('drops the sort, token fields and picker on a newly withheld page', async () => {
    session(full);
    await mount(true);
    const list = element as FlowExecutionsView;
    list['table'].setSorting([{ id: 'cost', desc: true }]);
    row.cost_withheld = true;
    await list.loadExecutions();
    await list.updateComplete;
    expect(list['table'].sorting).to.deep.equal([]);
    expect(list['executions'][0]!.estimated_cost).to.equal(null);
    expect(list['executions'][0]!.resume_totals).to.equal(null);
    expect(
      list
        .shadowRoot!.querySelector('column-picker')!
        .shadowRoot!.querySelector('[data-column="cost"]')
    ).to.equal(null);
    expect(text()).not.to.match(/\$0\.42|220/);
  });

  for (const list of [true, false]) {
    for (const amount of [0, 0.42]) {
      it(
        'keeps measured zero distinct from a subtotal on the ' +
          (list ? 'list' : 'detail') +
          ' at ' +
          amount,
        async () => {
          session(full);
          row.estimated_cost = amount;
          row.cost_priced_at = run.end_time;
          row.cost_is_partial = amount > 0;
          metrics = async () =>
            Response.json({
              has_pricing: true,
              estimated_cost: amount,
              cost_is_partial: amount > 0,
              tool_calls: 3,
              token_usage: { total_tokens: 110 },
            });
          await mount(list);
          expect(text()).to.include(amount ? '$0.42 (partial)' : '$0.00');
        }
      );
    }
  }

  it('rejects different flow metadata and foreign log, evidence and metrics IDs', async () => {
    session(full);
    flowId = 'other';
    evidence = async () =>
      Response.json({ execution_id: 'other', status: 'available' });
    logs = [
      {
        execution_id: 'other',
        type: 'agent_log_line',
        payload: { line: 'foreign' },
      },
    ];
    metrics = async () =>
      Response.json({
        execution_id: 'other',
        estimated_cost: 99,
        tool_calls: 98,
        token_usage: { total_tokens: 99 },
      });
    await mount();
    const view = element as FlowExecutionView;
    await waitUntil(() => !view['isLoadingLogs'] && count() === 1);
    expect(view['flow']).to.equal(null);
    expect(view['evidenceStatus']).to.equal(null);
    expect(view['toolCalls']).to.equal(3);
    expect(JSON.stringify(view['logs'])).not.to.include('foreign');
  });

  it('retires the selected run and its held evidence after a detail refusal', async () => {
    session(full);
    let release!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => (release = resolve));
    evidence = () => pending;
    await mount();
    const view = element as FlowExecutionView;
    refused = true;
    await view.fetchExecution();
    release(Response.json({ execution_id: 'run', status: 'available' }));
    await new Promise((resolve) => requestAnimationFrame(resolve));
    expect(view['execution']).to.equal(null);
    expect(view['evidenceStatus']).to.equal(null);
    expect(view['gatewayEvents']).to.be.empty;
    expect(text()).not.to.include('$0.42');
  });

  for (const endpoint of [
    '/logs',
    '/gateway-events',
    '/gateway-events/event',
  ]) {
    it(
      'retires a visible run on a later refusal from ' + endpoint,
      async () => {
        session(full);
        await mount();
        const view = element as FlowExecutionView;
        await waitUntil(
          () => !view['isLoadingLogs'] && view['gatewayEvents'].length === 1
        );
        refusedPath = endpoint;
        if (endpoint === '/logs') {
          view['hasMoreLogs'] = true;
          await view.loadPreviousLogs();
        } else if (endpoint === '/gateway-events') {
          await view['loadTranscript']();
        } else {
          await view.handleGatewayEventExpand('event');
        }
        await view.updateComplete;
        expect(view['execution']).to.equal(null);
        expect(view['gatewayEvents']).to.be.empty;
        expect(text()).not.to.include('$0.42');
      }
    );
  }

  const split = { total_tokens: 110, input_tokens: 80, output_tokens: 30 };
  const strip = (field: string): HTMLElement | null =>
    element.shadowRoot!.querySelector(`[data-testid="strip-${field}"]`);

  function expectWithdrawn(modern = false): void {
    expect(strip('cost')).not.to.exist;
    expect(strip('token-figures')).not.to.exist;
    expect(strip('tokens')?.title ?? '').not.to.match(/\d/);
    expect(strip('tools')?.textContent?.trim()).to.equal('3');
    expect(text()).not.to.match(/\$0\.42|\$0\.68|220/);
    if (modern) {
      expect(
        element.shadowRoot!.querySelector('work-case')?.shadowRoot?.textContent
      ).not.to.match(/Open Spend|\$0\.42/);
    } else {
      expect(
        element.shadowRoot!.querySelector('[data-testid="resume-of-link"]')
      ).to.exist;
    }
    const tree = element.shadowRoot!.querySelector(
      'preloop-execution-tree'
    )!.shadowRoot!;
    expect(tree.textContent).to.include('Delegated');
    expect(tree.textContent).not.to.match(/tokens|\$/);
    for (const card of element.shadowRoot!.querySelectorAll(
      'preloop-gateway-event'
    )) {
      expect(card.shadowRoot!.textContent).not.to.match(/\d+ tokens|\$/);
    }
  }

  const member = { id: 'member', account_id: 'account', person_id: 'person' };
  const flowOnly = ['view_flows'];
  const treeText = (): string =>
    element.shadowRoot!.querySelector('preloop-execution-tree')?.shadowRoot
      ?.textContent ?? '';
  const details = (): number =>
    reads.filter((path) => path.endsWith('/executions/run')).length;

  async function settledDetails(total: number): Promise<void> {
    const view = element as FlowExecutionView;
    await waitUntil(
      () => details() === total && !view['metadataRefreshRunning']
    );
    await view.updateComplete;
  }

  async function renew(
    permissions: string[] | null | undefined,
    identity = member
  ): Promise<void> {
    profile = async () => Response.json({ ...identity, permissions });
    invalidateApiCaches('refresh');
    await getUserProfile();
    await element.updateComplete;
  }

  it('keeps the active run on matching renewal and clears spend before a restricted read returns', async () => {
    row = { ...run, status: 'RUNNING', end_time: null, token_usage: split };
    gateway = async () => Response.json({ logs: [] });
    profile = async () => Response.json({ ...member, permissions: full });
    lifecycle = async () =>
      Response.json({ execution_id: run.id, seq: 1, status: 'RUNNING' });
    await mount();
    await settledDetails(2);
    const tools = strip('tools');
    await renew(full);
    expect(strip('cost')?.textContent).to.include('$0.42');
    expect(treeText()).to.include('$0.36');
    expect(details()).to.equal(2);
    let release!: (response: Response) => void;
    detail = () => new Promise((resolve) => (release = resolve));
    await renew(flowOnly);
    expect(strip('tools') === tools).to.equal(true);
    expectWithdrawn();
    await waitUntil(() => !!release);
    release(
      Response.json({ ...row, estimated_cost: null, cost_withheld: true })
    );
    await settledDetails(3);
    expectWithdrawn();
    expect(count()).to.equal(1);
  });

  it('renews a scoped reader on verified role changes and requires fresh figures after a grant', async () => {
    session(full);
    await mount();
    const stop = onUserProfileRead((next) => session(next.permissions ?? null));
    try {
      const tools = strip('tools');
      let release!: (response: Response) => void;
      metrics = async () => Response.json({}, { status: 503 });
      row = {
        ...run,
        estimated_cost: null,
        total_tokens: null,
        cost_withheld: true,
      };
      await renew(flowOnly);
      await settledDetails(2);
      expect(strip('tools') === tools).to.equal(true);
      expectWithdrawn();
      detail = () => new Promise((resolve) => (release = resolve));
      await renew([...full, 'edit_flows']);
      await waitUntil(() => !!release);
      expectWithdrawn();
      release(Response.json({ ...run, estimated_cost: 0.81 }));
      await waitUntil(() => !!strip('cost'));
      expect(strip('cost')?.textContent).to.include('$0.81');
      expect(strip('tools') === tools).to.equal(true);
      expect((element as FlowExecutionView)['canEditFlows']).to.equal(true);
      await renew(flowOnly);
      expect(strip('cost')).not.to.exist;
      expect((element as FlowExecutionView)['canEditFlows']).to.equal(false);
    } finally {
      stop();
    }
  });

  it('keeps explicit OSS access until an allow-list narrows the run', async () => {
    profile = async () => Response.json({ ...member, permissions: null });
    await mount();
    const tools = strip('tools');
    await renew(null);
    expect(strip('cost')?.textContent).to.include('$0.42');
    expect(details()).to.equal(1);
    // An older server still returns the unmarked, priced detail.
    await renew(flowOnly);
    await settledDetails(2);
    expect(strip('tools') === tools).to.equal(true);
    expectWithdrawn();
    expect(count()).to.equal(1);
    await renew(null);
    expect(text()).to.include('Your access changed');
  });

  for (const scoped of [false, true]) {
    it(`rejects missing permissions after a known reduction (scoped=${scoped})`, async () => {
      if (scoped) session(full);
      profile = async () => Response.json({ ...member, permissions: full });
      await mount();
      const stop = onUserProfileRead((next) => {
        if (scoped && next.permissions) session(next.permissions);
      });
      try {
        await renew(flowOnly);
        await settledDetails(2);
        expectWithdrawn();
        await renew(undefined);
        expect(text()).to.include('Your access changed');
        expect(count()).to.equal(1);
      } finally {
        stop();
      }
    });
  }

  for (const source of ['tree', 'status', 'case']) {
    it(`keeps a ${source} veto ahead of a delayed grant detail`, async () => {
      const modern = source === 'case';
      setNewConsoleForTest(modern);
      session(flowOnly, modern);
      await mount(false, modern);
      const view = element as FlowExecutionView;
      const tree = view.shadowRoot!.querySelector('preloop-execution-tree');
      const stop = onUserProfileRead((next) =>
        session(next.permissions!, modern)
      );
      try {
        let release!: (response: Response) => void;
        detail = () => new Promise((resolve) => (release = resolve));
        treeWithheld = source === 'tree';
        caseRead = async () =>
          Response.json({
            kind: 'run',
            id: run.id,
            flow_id: run.flow_id,
            status: run.status,
            attempts: [],
            links: [],
            publications: [],
            cost: null,
          });
        await renew(full);
        await waitUntil(() => !!release);
        if (source === 'status')
          view['handleWebSocketMessage']({
            type: 'status_update',
            execution_id: run.id,
            payload: { cost_withheld: true },
          });
        release(Response.json(run));
        await settledDetails(2);
        expect(
          view.shadowRoot!.querySelector('preloop-execution-tree') === tree
        ).to.equal(true);
        expectWithdrawn(modern);
        expect(count()).to.equal(0);
        if (modern) expect(view['runCase']?.cost).to.equal(null);
      } finally {
        stop();
      }
    });
  }

  it('restores session prices only from a new investigation read', async () => {
    const allowed = [...full, 'view_runtime_sessions'];
    profile = async () => Response.json({ ...member, permissions: allowed });
    await mount();
    const investigation = (): string =>
      element.shadowRoot!.querySelector('run-investigation')?.shadowRoot
        ?.textContent ?? '';
    await waitUntil(() => investigation().includes('$2.45'));
    const tree = element.shadowRoot!.querySelector('preloop-execution-tree');
    await renew([...flowOnly, 'view_runtime_sessions']);
    await settledDetails(2);
    expect(investigation()).not.to.include('$2.45');
    await renew(allowed);
    await settledDetails(3);
    expect(investigation()).not.to.include('$2.45');
    await waitUntil(() => investigation().includes('$3.67'));
    expect(
      element.shadowRoot!.querySelector('preloop-execution-tree') === tree
    ).to.equal(true);
  });

  it('projects a held gateway page across reduction and recovery', async () => {
    profile = async () => Response.json({ ...member, permissions: full });
    let finish!: (response: Response) => void;
    const previous = gateway;
    gateway = () => new Promise((resolve) => (finish = resolve));
    await mount();
    await waitUntil(() => !!finish);
    await renew(flowOnly);
    await settledDetails(2);
    await renew(full);
    await settledDetails(3);
    finish(await previous());
    const view = element as FlowExecutionView;
    await waitUntil(() => view['gatewayEvents'].length === 1);
    expect(JSON.stringify(view['gatewayEvents'])).not.to.match(
      /0\.31|total_tokens/
    );
    expect(strip('cost')?.textContent).to.include('$0.42');
  });

  it('does not paint an initial price received after an unscoped permission change', async () => {
    profile = async () => Response.json({ ...member, permissions: full });
    let release!: (response: Response) => void;
    detail = () => new Promise((resolve) => (release = resolve));
    const mounted = mount();
    await waitUntil(() => !!release);
    detail = async () =>
      Response.json({ ...run, cost_withheld: true, total_tokens: null });
    await renew(flowOnly);
    release(Response.json(run));
    await mounted;
    expectWithdrawn();
    expect(count()).to.equal(0);
  });

  it('ignores old metrics and live detail across loss and restoration', async () => {
    profile = async () => Response.json({ ...member, permissions: full });
    gateway = async () => Response.json({ logs: [] });
    row.status = 'RUNNING';
    let finishMetrics!: (response: Response) => void;
    metrics = () => new Promise((resolve) => (finishMetrics = resolve));
    lifecycle = () => new Promise(() => {});
    await mount();
    const view = element as FlowExecutionView;
    let release!: (response: Response) => void;
    detail = () => new Promise((resolve) => (release = resolve));
    const pending = view['refreshExecutionMetadata']();
    await waitUntil(() => !!release && !!finishMetrics);
    detail = async () =>
      Response.json({ ...row, cost_withheld: true, total_tokens: null });
    await renew(flowOnly);
    await settledDetails(3);
    detail = async () => Response.json({ ...row, estimated_cost: 0.81 });
    metrics = async () => Response.json({}, { status: 503 });
    await renew(full);
    await waitUntil(() => !!strip('cost'));
    release(Response.json({ ...row, estimated_cost: 8 }));
    finishMetrics(
      Response.json({
        estimated_cost: 9,
        has_pricing: true,
        token_usage: split,
      })
    );
    await pending;
    await new Promise((resolve) => requestAnimationFrame(resolve));
    expect(strip('cost')?.textContent).to.include('$0.81');
  });

  for (const change of ['flows', 'person', 'account', 'member', 'login']) {
    it(`retires an unscoped run on a change of ${change}`, async () => {
      profile = async () => Response.json({ ...member, permissions: full });
      await mount();
      const next = { ...member };
      if (change === 'member') next.id = 'other';
      if (change === 'person') next.person_id = 'other';
      if (change === 'account') next.account_id = 'other';
      if (change === 'login')
        localStorage.setItem('accessToken', 'another-inert-marker');
      await renew(change === 'flows' ? ['view_cost'] : full, next);
      expect(strip('tools')?.textContent).to.be.undefined;
      expect(text()).to.include('Your access changed');
      expect(details()).to.equal(1);
    });
  }

  it('keeps a server refusal through a matching profile and unmounts without reloading', async () => {
    profile = async () => Response.json({ ...member, permissions: full });
    row.cost_withheld = true;
    await mount();
    await renew(full);
    expect(strip('cost')).not.to.exist;
    expect(strip('tools')).to.exist;
    element.remove();
    await renew(flowOnly);
    await new Promise((resolve) => setTimeout(resolve, 150));
    expect(details()).to.equal(1);
    expect(count()).to.equal(0);
  });

  it('respects a fresh server veto even after the profile grants cost access', async () => {
    profile = async () => Response.json({ ...member, permissions: flowOnly });
    row = { ...run, cost_withheld: true, token_usage: split };
    await mount();
    await renew(full);
    await settledDetails(2);
    expectWithdrawn();
    expect(strip('cost')).not.to.exist;
    expect(treeText()).not.to.include('$');
    expect(count()).to.equal(0);
    row = { ...run };
    await (element as FlowExecutionView)['refreshExecutionMetadata']();
    await element.updateComplete;
    expect(strip('cost')).not.to.exist;
    expect(treeText()).not.to.include('$');
  });

  for (const kind of ['measured', 'unpriced', 'partial', 'missing']) {
    it(`keeps ${kind} usage distinct on automatic metadata refresh`, async () => {
      session(full);
      row = {
        ...run,
        status: 'RUNNING',
        end_time: null,
        estimated_cost: 0,
        token_usage: split,
      };
      gateway = async () => Response.json({ logs: [] });
      metrics = async () =>
        Response.json({
          estimated_cost: kind === 'missing' ? null : 0,
          has_pricing: kind !== 'unpriced',
          cost_is_partial: kind === 'partial',
          token_usage: split,
        });
      let release!: (response: Response) => void;
      lifecycle = () => new Promise((resolve) => (release = resolve));
      await mount();
      await waitUntil(() => !!release);
      const check = (): void => {
        if (kind === 'measured')
          expect(strip('cost')?.textContent).to.include('$0.00');
        else if (kind === 'partial')
          expect(strip('cost')?.textContent)
            .to.include('(partial)')
            .and.not.to.include('$0.00');
        else expect(strip('cost')?.textContent).to.include('Not priced');
        expect(strip('tokens')?.title).to.include('80 input');
      };
      check();
      release(
        Response.json({ execution_id: run.id, seq: 1, status: 'RUNNING' })
      );
      await settledDetails(2);
      check();
      row = { ...row, estimated_cost: null, total_tokens: 123 };
      await (element as FlowExecutionView)['refreshExecutionMetadata']();
      await element.updateComplete;
      expect(strip('cost')?.textContent).to.include('Not priced');
    });
  }

  it('keeps a metrics-only partial subtotal on the same detail snapshot', async () => {
    session(full);
    gateway = async () => Response.json({ logs: [] });
    metrics = async () =>
      Response.json({
        estimated_cost: 0.42,
        has_pricing: true,
        cost_is_partial: true,
        token_usage: split,
      });
    await mount();
    expect(strip('cost')?.textContent).to.include('$0.42 (partial)');
    await (element as FlowExecutionView)['refreshExecutionMetadata']();
    await element.updateComplete;
    expect(strip('cost')?.textContent).to.include('$0.42 (partial)');
  });

  it('discards zero evidence when the token count changes before new metrics', async () => {
    session(full);
    row = { ...run, estimated_cost: 0, token_usage: split };
    gateway = async () => Response.json({ logs: [] });
    metrics = async () =>
      Response.json({
        estimated_cost: 0,
        has_pricing: true,
        token_usage: split,
      });
    await mount();
    expect(strip('cost')?.textContent).to.include('$0.00');
    row = { ...row, total_tokens: 111, token_usage: null };
    metrics = async () =>
      Response.json({
        estimated_cost: 0,
        has_pricing: false,
        token_usage: { total_tokens: 111 },
      });
    await (element as FlowExecutionView)['refreshExecutionMetadata']();
    await element.updateComplete;
    expect(strip('cost')?.textContent).to.include('Not priced');
    expect(count()).to.equal(2);
  });

  it('withdraws the mounted tree and strip on automatic lifecycle recovery', async () => {
    session(full);
    row = { ...run, status: 'RUNNING', end_time: null, token_usage: split };
    let release!: (response: Response) => void;
    lifecycle = () => new Promise((resolve) => (release = resolve));
    await mount();
    await waitUntil(() => !!release);
    const tree = element.shadowRoot!.querySelector('preloop-execution-tree')!;
    expect(tree.shadowRoot!.textContent).to.match(/110\s+tokens/);
    expect(strip('tokens')?.title).to.include('80 input');
    row = {
      ...row,
      estimated_cost: null,
      total_tokens: null,
      token_usage: null,
      resume_totals: null,
      cost_withheld: true,
    };
    release(Response.json({ execution_id: run.id, seq: 1, status: 'RUNNING' }));
    await waitUntil(() => !strip('cost'));
    expectWithdrawn();
    expect(
      element.shadowRoot!.querySelector('preloop-execution-tree')
    ).to.equal(tree);
    expect(reads.filter((path) => path.endsWith('/tree'))).to.have.length(1);
    expect(
      reads.filter((path) => path.endsWith('/executions/run'))
    ).to.have.length(2);
    expect(count()).to.equal(1);
  });

  it('honors a delayed refusal without rolling back newer status or accepting old usage', async () => {
    session(full);
    row.token_usage = split;
    await mount();
    const view = element as FlowExecutionView;
    let release!: (response: Response) => void;
    detail = () => new Promise((resolve) => (release = resolve));
    const pending = view['refreshExecutionMetadata']();
    await waitUntil(() => !!release);
    view['handleWebSocketMessage']({
      type: 'snapshot',
      execution_id: run.id,
      seq: 1,
      status: 'FAILED',
    });
    release(
      Response.json({
        id: run.id,
        flow_id: run.flow_id,
        status: 'RUNNING',
        cost_withheld: true,
      })
    );
    await pending;
    await view.updateComplete;
    expect(view['execution']?.status).to.equal('FAILED');
    expectWithdrawn();
    detail = async () => Response.json(run);
    await view['refreshExecutionMetadata']();
    await view.updateComplete;
    expectWithdrawn();
  });

  it('ignores a late gateway page from the previous read of the same run', async () => {
    session(full);
    const previous = gateway;
    let release!: (response: Response) => void;
    gateway = () => new Promise((resolve) => (release = resolve));
    await mount();
    await waitUntil(() => !!release);
    row = { ...run, total_tokens: undefined, estimated_cost: undefined };
    gateway = async () => Response.json({ logs: [] });
    metrics = async () => Response.json({});
    await (element as FlowExecutionView).fetchExecution();
    release(await previous());
    await new Promise((resolve) => requestAnimationFrame(resolve));
    expect(strip('tokens')?.title).not.to.match(/\d/);
    expect(strip('cost')?.textContent).not.to.include('$0.31');
    expect(strip('tools')?.textContent?.trim()).to.equal('3');
  });

  it('clears the previous strip when the same run returns unknown usage', async () => {
    session(full);
    row.token_usage = split;
    await mount();
    expect(strip('tokens')?.title).to.include('80 input');
    expect(strip('cost')?.textContent).to.include('$0.42');
    row = { ...run, total_tokens: null, estimated_cost: null };
    gateway = async () => Response.json({ logs: [] });
    metrics = async () => Response.json({}, { status: 503 });
    await (element as FlowExecutionView).fetchExecution();
    await element.updateComplete;
    expect(strip('token-figures')).not.to.exist;
    expect(strip('tokens')?.title).not.to.match(/\d/);
    expect(strip('cost')?.textContent).not.to.include('$0.42');
    expect(strip('tools')?.textContent?.trim()).to.equal('3');
  });

  it('updates the strip on an unpriced metadata refresh with no gateway totals', async () => {
    session(full);
    row.token_usage = split;
    gateway = async () => Response.json({ logs: [] });
    await mount();
    expect(strip('cost')?.textContent).to.include('$0.42');
    row = { ...run, total_tokens: 47, estimated_cost: null };
    const view = element as FlowExecutionView;
    await view['refreshExecutionMetadata']();
    await view.updateComplete;
    expect(strip('tokens')?.title).to.equal('47 tokens');
    expect(strip('cost')?.textContent).to.include('Not priced');
    row = { ...run, total_tokens: 0, estimated_cost: 0 };
    await view['refreshExecutionMetadata']();
    await view.updateComplete;
    expect(strip('tokens')?.textContent?.trim()).to.equal('-');
    expect(strip('cost')?.textContent).not.to.include('$0.42');
  });

  for (const status of [403, 404, 503]) {
    it(`does not display the previous strip after a failed full read (${status})`, async () => {
      session(full);
      await mount();
      detail = async () => Response.json({}, { status });
      await (element as FlowExecutionView).fetchExecution();
      await element.updateComplete;
      expect(strip('cost')).not.to.exist;
      expect(strip('tokens')).not.to.exist;
      expect(text()).to.include(
        status === 503
          ? 'Failed to fetch flow execution'
          : 'Your access changed.'
      );
      expect(count()).to.equal(1);
    });
  }

  it('withholds even a reported count on a cost-only refusal', async () => {
    session(full);
    row.token_usage = split;
    await mount();
    row = { ...run, cost_withheld: true, total_tokens: 47 };
    await (element as FlowExecutionView).fetchExecution();
    await element.updateComplete;
    expect(strip('tokens')).not.to.exist;
    expect(strip('token-figures')).not.to.exist;
    expect(strip('cost')).not.to.exist;
    expect(text()).not.to.include('220');
    expect(count()).to.equal(1);
  });

  for (const source of ['detail', 'metadata', 'tree', 'status', 'metrics']) {
    it(`retires usage on ${source} refusal despite late metrics and old events`, async () => {
      session(full);
      row.token_usage = split;
      let release!: (response: Response) => void;
      metrics = () => new Promise((resolve) => (release = resolve));
      await mount();
      const view = element as FlowExecutionView;
      const tree = view.shadowRoot!.querySelector('preloop-execution-tree')!;
      await waitUntil(() => !!tree.shadowRoot!.querySelector('.totals'));
      expect(strip('tokens')?.title).to.include('80 input');
      expect(strip('cost')?.textContent).to.include('$0.42');
      row = {
        ...run,
        cost_withheld: true,
        total_tokens: null,
        resume_totals: null,
      };
      if (source === 'detail') await view.fetchExecution();
      if (source === 'metadata') await view['refreshExecutionMetadata']();
      if (source === 'tree') {
        treeWithheld = true;
        await tree.load();
      }
      if (source === 'status') {
        view['handleWebSocketMessage']({
          type: 'status_update',
          execution_id: run.id,
          payload: { cost_withheld: true },
        });
      }
      release(
        source === 'metrics'
          ? Response.json({}, { status: 403 })
          : Response.json({
              tool_calls: 3,
              token_usage: split,
              estimated_cost: 0.42,
              has_pricing: true,
            })
      );
      await new Promise((resolve) => requestAnimationFrame(resolve));
      if (source === 'metrics') await waitUntil(() => !strip('cost'));
      expectWithdrawn();
      for (const type of [
        'token_usage_update',
        'model_gateway_call',
        'budget_update',
      ]) {
        view['handleWebSocketMessage']({
          type,
          execution_id: run.id,
          timestamp: run.end_time,
          payload: {
            total_tokens: 987,
            estimated_cost: 1.23,
            budget_used: 1.23,
          },
        });
      }
      await view.updateComplete;
      expectWithdrawn();
      expect(count()).to.equal(1);
    });
  }

  it('does not turn a failed profile into unrestricted access', async () => {
    profile = async () => Response.json({}, { status: 403 });
    const host = document.createElement(
      'flow-execution-view'
    ) as FlowExecutionView;
    element = host;
    host.executionId = 'run';
    document.body.append(host);
    await waitUntil(() => text().includes('access changed'));
    expect(reads.some((path) => path.endsWith('/executions/run'))).to.be.false;
    expect(text()).not.to.include('$0.42');
    expect(count()).to.equal(0);
  });

  it('retires same-run metrics and clears rendered figures on scope loss', async () => {
    session(full);
    let release!: (response: Response) => void;
    metrics = () => new Promise((resolve) => (release = resolve));
    await mount();
    await waitUntil(() => count() === 1);
    session(['view_flows']);
    release(
      Response.json({
        estimated_cost: 3,
        has_pricing: true,
        tool_calls: 4,
        token_usage: { total_tokens: 125 },
      })
    );
    await element.updateComplete;
    expect(text()).not.to.match(/\$0\.42|\$0\.68|\$3\.00/);
    expect(element.shadowRoot!.querySelector('[data-testid="summary-strip"]'))
      .not.to.exist;
  });

  it('ignores a late profile after identity invalidation', async () => {
    let release!: (response: Response) => void;
    profile = () => new Promise((resolve) => (release = resolve));
    element = document.createElement(
      'flow-execution-view'
    ) as FlowExecutionView;
    element.executionId = 'run';
    document.body.append(element);
    await waitUntil(() => !!release);
    invalidateApiCaches();
    release(Response.json({ permissions: full }));
    await new Promise((resolve) => requestAnimationFrame(resolve));
    expect(count()).to.equal(0);
    expect(text()).not.to.include('$0.42');
  });

  it('does not request executions or metrics from a denied frame', async () => {
    session([]);
    for (const tag of ['flow-execution-view', 'flow-executions-view']) {
      const host = document.createElement(tag) as FlowExecutionView;
      host.executionId = 'run';
      document.body.append(host);
      await host.updateComplete;
      await new Promise((resolve) => requestAnimationFrame(resolve));
      host.remove();
    }
    expect(reads.filter((path) => path.startsWith('/api/'))).to.deep.equal([]);
  });

  it('does not request metrics for a mismatched detail response', async () => {
    session(full);
    row.id = 'another-run';
    const host = document.createElement(
      'flow-execution-view'
    ) as FlowExecutionView;
    element = host;
    host.executionId = 'run';
    document.body.append(host);
    await waitUntil(() => text().includes('Unexpected execution'));
    expect(count()).to.equal(0);
    expect(text()).not.to.include('$0.42');
  });

  for (const status of [200, 403]) {
    it(`removes amounts when metrics withdraws access with ${status}`, async () => {
      session(full);
      metrics = async () =>
        Response.json(
          {
            tool_calls: 3,
            token_usage: { total_tokens: 110 },
            estimated_cost: null,
            cost_withheld: true,
          },
          { status }
        );
      await mount();
      await waitUntil(
        () =>
          count() === 1 &&
          !element.shadowRoot!.querySelector('[data-testid="strip-cost"]')
      );
      expect(text()).not.to.include('$0.68');
      const event = element.shadowRoot!.querySelector('preloop-gateway-event');
      expect(event!.shadowRoot!.textContent).not.to.include('$0.31');
    });
  }

  it('keeps the restricted log search and copy source free of stored spend', async () => {
    session(['view_flows']);
    logs = [
      {
        execution_id: run.id,
        timestamp: run.start_time,
        type: 'token_usage_update',
        payload: {
          total_tokens: 110,
          token_usage: { cost: 0.45 },
          pricing_available: true,
        },
      },
    ];
    await mount();
    const view = element as unknown as { logs: typeof logs };
    await waitUntil(() => view.logs.length > 0);
    expect(JSON.stringify(view.logs)).not.to.include('110');
    expect(JSON.stringify(view.logs)).not.to.match(/0\.45|pricing_available/);
  });

  for (const allowed of [true, false]) {
    it(
      'projects nested-only legacy detail and status for cost access ' +
        allowed,
      async () => {
        session(allowed ? full : ['view_flows']);
        const content = {
          summary: 'Finished',
          tool_calls: [{ arguments: { cost: 'low', max_tokens: 40 } }],
        };
        const result = {
          ...content,
          usage: { cost: 0, input_tokens: 10 },
          response: { text: 'OK', cost_details: { amount: 0 } },
          stream_events: [{ data: { cost_usd: 0, output_tokens: 5 } }],
        };
        row.result = result;
        const source = structuredClone(result);
        const expected = allowed
          ? source
          : {
              ...content,
              response: { text: 'OK' },
              stream_events: [{ data: {} }],
            };
        await mount();
        const view = element as FlowExecutionView;
        expect(view['execution']?.result).to.deep.equal(expected);
        const event = {
          type: 'status_update',
          execution_id: run.id,
          timestamp: run.end_time,
          payload: { result: { ...result, summary: 'Updated' } },
        };
        view['handleWebSocketMessage'](event);
        expect(view['execution']?.result).to.deep.equal({
          ...expected,
          summary: 'Updated',
        });
        expect(view['logs'].at(-1)?.payload.result).to.deep.equal({
          ...expected,
          summary: 'Updated',
        });
        expect(event.payload.result).to.deep.equal({
          ...source,
          summary: 'Updated',
        });
        expect(result).to.deep.equal(source);
      }
    );
  }

  it('protects provider metadata on an older gateway copy', () => {
    const event = {
      type: 'model_gateway_call',
      meta_data: { token_metadata: { tokens: 9 }, estimated_cost: 1 },
      payload: {
        meta_data: { usage_details: { tokens: 7 }, premium_requests: 1 },
        request: { max_tokens: 40 },
        response: { meta_data: { token_usage: { total_tokens: 10 } } },
      },
    };
    const original = structuredClone(event);
    expect(visibleEvent(event, false)).to.deep.equal({
      type: event.type,
      meta_data: {},
      payload: {
        meta_data: {},
        request: event.payload.request,
        response: { meta_data: {} },
      },
    });
    expect(visibleEvent(event, true)).to.deep.equal(original);
  });

  it('filters metering on an older status envelope without changing its input', () => {
    const event = {
      type: 'status_update',
      seq: 5,
      estimated_cost: 0.1,
      payload: {
        tool_calls_count: 7,
        result: { cost: '0.10', response: { cost: '0.10', text: 'Done' } },
      },
    };
    const original = structuredClone(event);
    expect(visibleEvent(event, false)).to.deep.equal({
      type: event.type,
      seq: 5,
      payload: { tool_calls_count: 7, result: { response: { text: 'Done' } } },
    });
    expect(visibleEvent(event, true)).to.deep.equal(original);
  });

  for (const allowed of [false, true]) {
    it(`projects legacy detail, stored and live status results (cost access=${allowed})`, async () => {
      session(allowed ? full : ['view_flows']);
      const ordinary = {
        cost: 'label',
        invoice_usd: 12,
        budget: { hours: 4 },
        usage: 'indoor',
        data: [{ refund_usd: 3 }],
        choices: [{ invoice_usd: 8 }],
        request: { max_usd: 5, budget: 4 },
        spend: { cost_usd: 10, limit_usd: 15, source: 'gateway' },
        report_markdown: 'Invoice total $12',
        text: 'The cost is an input',
        tool_calls: [{ arguments: { cost: 23 } }],
      };
      const result = {
        ...ordinary,
        response: {
          choices: [
            {
              message: { text: 'OK', usage: { total_tokens: 110, cost: 0.45 } },
            },
          ],
          stream_events: [
            {
              data: { delta: { text: 'part', output_tokens: 4, cost_usd: 0 } },
            },
          ],
        },
      };
      const status = {
        status: 'STOPPED',
        tool_calls_count: 3,
        fleet_context: { parent_execution_id: 'parent' },
      };
      const event = {
        execution_id: run.id,
        type: 'status_update',
        timestamp: run.end_time,
        payload: { ...status, result, estimated_cost: 0 },
      };
      const original = structuredClone(event);
      row.result = result;
      logs = [event];
      await mount();
      const view = element as FlowExecutionView;
      await waitUntil(() => view['logs'].length === 1);
      const visible = allowed
        ? result
        : {
            ...ordinary,
            response: {
              choices: [{ message: { text: 'OK' } }],
              stream_events: [{ data: { delta: { text: 'part' } } }],
            },
          };
      const payload = allowed ? event.payload : { ...status, result: visible };
      expect(view['execution']?.result).to.deep.equal(visible);
      expect(view['logs'][0]).to.deep.equal({ ...event, payload });
      view['handleWebSocketMessage']({ ...event, seq: 1 });
      expect(view['logs'][1]).to.deep.equal({ ...event, seq: 1, payload });
      expect(view['execution']?.result).to.deep.equal(visible);
      expect(event).to.deep.equal(original);
    });

    it(`renders the Delivery Report with current cost access=${allowed}`, async () => {
      session(allowed ? full : ['view_flows']);
      const ordinary = {
        schema: 'preloop.delivery_report/v1',
        invoice_usd: 12,
        cost: 'label',
        usage: { rent_usd: 4 },
        budget: { hours: 2 },
        data: [{ refund_usd: 5, usage: 'indoor' }],
        tool_calls: [{ arguments: { cost_usd: 3, total_tokens: 1 } }],
        summary: { shipped: 1 },
      };
      const spend = {
        source: 'gateway',
        skipped_for_budget: ['example/app#2'],
      };
      const result = {
        ...ordinary,
        premium_requests: 2,
        lifetime_cost_usd: 1.5,
        token_metadata: { input_tokens: 5 },
        spend: { ...spend, total_tokens: 15, cost_usd: 0, limit_usd: 7 },
        shipped: [{ ref: 'example/app#1', cost_usd: 0.25 }],
        delta: { previous_report: { shipped: 2, spend_usd: 1.5 } },
        report_markdown: '## What this run spent\n\n$0.00 of a $7.00 ceiling.',
        choices: [{ delta: { usage: { total_tokens: 15, cost: '0' } } }],
        response: { usage: [{ cache_write_tokens: 3, provider_fee_usd: 0 }] },
        stream_events: [
          {
            data: {
              usage: {
                total_cost_usd: 0,
                provider_fee_usd: 0,
                input_tokens: 10,
                input_tokens_details: { cached_tokens: 2, cost: '0' },
              },
            },
          },
        ],
      };
      const limited = {
        ...ordinary,
        spend,
        shipped: [{ ref: 'example/app#1' }],
        delta: { previous_report: { shipped: 2 } },
        choices: [{ delta: {} }],
        response: {},
        stream_events: [{ data: {} }],
      };
      const expected = allowed ? result : limited;
      const event = { type: 'status_update', payload: { result } };
      expect(visibleEvent(event, allowed).payload.result).to.deep.equal(
        expected
      );
      expect(visibleExecution({ result }, allowed).result).to.deep.equal(
        expected
      );
      expect(
        visibleExecution({ result, cost_withheld: true }, allowed).result
      ).to.deep.equal(limited);
      expect(visibleExecution({ result: limited }, false).result).to.deep.equal(
        limited
      );
      row.result = result;
      await mount();
      const tree = element.shadowRoot!.querySelector('.output-panel json-tree');
      expect(tree).to.have.property('data').that.deep.equals(expected);
      expect(result.spend.cost_usd).to.equal(0);
    });
  }

  const feedback = {
    thread_id: '00000000-0000-4000-8000-000000000001',
    state: 'stopped',
    stop_reason: 'repair_runtime_failed',
    repair_turns: 2,
    max_turns: 5,
    pending_feedback: 1,
    head_sha: null,
    expires_at: '2026-01-02T00:00:00',
  };

  for (const enabled of [false, true]) {
    for (const allowed of [false, true]) {
      it(`projects feedback in ${enabled ? 'Run case' : 'Classic'} (cost access=${allowed})`, async () => {
        setNewConsoleForTest(enabled);
        session(allowed ? full : ['view_flows'], enabled);
        history.replaceState({}, '', '?tab=output');
        evidence = async () =>
          Response.json({ execution_id: run.id, status: 'expired' });
        const limited = {
          continuation: feedback,
          resume_count: 1,
          data: { continuation: { ...feedback, estimated_cost: 23 } },
        };
        const result = {
          ...limited,
          continuation: { ...feedback, estimated_cost: 4.625 },
        };
        const event = {
          type: 'status_update',
          execution_id: run.id,
          timestamp: run.end_time,
          payload: { result },
        };
        row.result = result;
        row.retry_of_execution_id = 'prior';
        logs = [event];
        const view = document.createElement(
          'flow-execution-view'
        ) as FlowExecutionView;
        element = view;
        view.executionId = run.id;
        document.body.append(view);
        const output = () =>
          view.shadowRoot!.querySelector('.output-panel json-tree');
        await waitUntil(() => !!output() && view['logs'].length === 1);
        expect(view.shadowRoot!.querySelector('work-case') !== null).to.equal(
          enabled
        );
        expect(output())
          .to.have.property('data')
          .that.deep.equals(allowed ? result : limited);
        expect(view['logs'][0].payload.result).to.deep.equal(
          allowed ? result : limited
        );
        if (allowed) {
          view['handleWebSocketMessage']({
            ...event,
            seq: 1,
            payload: { cost_withheld: true },
          });
          await view.updateComplete;
          expect(output()).to.have.property('data').that.deep.equals(limited);
          expect(view['logs'][0].payload.result).to.deep.equal(limited);
        }
        view['handleWebSocketMessage']({ ...event, seq: allowed ? 2 : 1 });
        await view.updateComplete;
        expect(output()).to.have.property('data').that.deep.equals(limited);
        expect(view['logs'].at(-1)?.payload.result).to.deep.equal(limited);
        expect(view['execution']).to.have.property(
          'retry_of_execution_id',
          'prior'
        );
        await waitUntil(() => view['showReportTab']());
        view['openReportTab']();
        await view.updateComplete;
        expect(view.shadowRoot!.querySelector('execution-report-panel'))
          .to.have.property('result')
          .that.deep.equals(limited);
        expect(result.continuation.estimated_cost).to.equal(4.625);
      });
    }
  }

  it('distinguishes measured zero from refusal and application estimates', () => {
    const result = { continuation: { ...feedback, estimated_cost: 0 } };
    expect(visibleExecution({ result }, true).result).to.deep.equal(result);
    expect(
      visibleExecution({ result, cost_withheld: true }, true).result
    ).to.deep.equal({ continuation: feedback });
    const stored = reportDetail();
    const report = { ...stored.report, ...result };
    const copy = visibleDeliveryReport(
      { ...stored, report, cost_withheld: true },
      true
    );
    expect(copy.report.continuation).to.deep.equal(feedback);
    expect(report.continuation.estimated_cost).to.equal(0);
    expect(visibleExecution({ result: [result] }, false).result).to.deep.equal([
      result,
    ]);
    const application = {
      continuation: { thread_id: 'invoice', state: 'open', estimated_cost: 23 },
    };
    expect(
      visibleExecution({ result: application }, false).result
    ).to.deep.equal(application);
  });

  for (const access of ['viewer', 'refused', 'allowed']) {
    it(`projects portfolio detail and result-only status for ${access}`, async () => {
      session(access === 'viewer' ? ['view_flows'] : full);
      const context = {
        ceiling_source: 'human',
        measurement: 'execution_cost',
        ceiling_hit: true,
        stopped_after: 'app',
      };
      const child = { state: 'SUCCEEDED', label: 'app|docs-currency-review' };
      const lens = { lens_status: 'ran', counts: { high: 1 } };
      const skipped = {
        lens_status: 'not_run',
        reason: 'run ceiling',
        child: null,
      };
      const ordinary = {
        schema: 'preloop.review.portfolio/v1',
        invoice_usd: 12,
        summary: 'Agency cost for this invoice is $12.',
        tool_calls: [{ arguments: { cost_usd: 3, max_cost_usd_per_child: 4 } }],
        data: [{ invoice_usd: 5, usage: 'indoor', budget: { hours: 2 } }],
      };
      const result = {
        ...ordinary,
        premium_requests: 2,
        lifetime_cost_usd: 1.5,
        token_metadata: { input_tokens: 5 },
        budget: { ...context, max_cost_usd: 1.5, spent_usd: 1.1 },
        inputs_declared: {
          depth: 'standard',
          max_cost_usd: 5,
          max_cost_usd_per_child: 2,
        },
        fan_out: { children_started: 1, max_cost_usd_per_child: 2 },
        projects: [
          {
            path: 'app',
            cost_usd: 0.412,
            lenses: [{ ...lens, child: { ...child, cost_usd: 0.412 } }],
          },
          { path: 'api', cost_usd: 0, lenses: [skipped] },
        ],
        rollup: { children_succeeded: 1, children_cost_usd: 0.412 },
      };
      const limited = {
        ...ordinary,
        budget: context,
        inputs_declared: { depth: 'standard' },
        fan_out: { children_started: 1 },
        projects: [
          { path: 'app', lenses: [{ ...lens, child }] },
          { path: 'api', lenses: [skipped] },
        ],
        rollup: { children_succeeded: 1 },
      };
      const original = structuredClone(result);
      const event = {
        type: 'status_update',
        execution_id: run.id,
        timestamp: run.end_time,
        payload: { result },
      };
      row.result = result;
      row.cost_withheld = access === 'refused';
      logs = [event];
      await mount();
      const view = element as unknown as {
        logs: unknown[];
        execution: typeof row;
        handleWebSocketMessage(event: unknown): void;
      };
      await waitUntil(() => view.logs.length === 1);
      const expected = access === 'allowed' ? original : limited;
      const payload = { result: expected };
      expect(view.execution.result).to.deep.equal(expected);
      expect(view.logs[0]).to.deep.equal({ ...event, payload });
      view.handleWebSocketMessage({ ...event, seq: 1 });
      expect(view.logs[1]).to.deep.equal({ ...event, seq: 1, payload });
      expect(view.execution.result).to.deep.equal(expected);
      await element.updateComplete;
      const tree = element.shadowRoot!.querySelector('.output-panel json-tree');
      expect(tree).to.have.property('data').that.deep.equals(expected);
      expect(result).to.deep.equal(original);
    });
  }

  it('preserves application data resembling a portfolio without the exact schema', () => {
    const data = {
      projects: [{ cost_usd: 3, lenses: [{ child: { cost_usd: 3 } }] }],
      rollup: { children_cost_usd: 3 },
      fan_out: { max_cost_usd_per_child: 5 },
      inputs_declared: { max_cost_usd: 10, max_cost_usd_per_child: 5 },
    };
    for (const result of [
      data,
      { ...data, schema: 'preloop.review.portfolio/v2' },
    ]) {
      expect(visibleExecution({ result }, false).result).to.deep.equal(result);
    }
  });

  it('keeps spend hidden through live updates and a legacy delegated response', async () => {
    session(['view_flows']);
    row.trigger_event_details = {
      _children: {},
      _children_prompt: 'Child spend $0.45',
      _stop_coverage: {
        tree_cost_usd: 0.45,
        children: [{ cost_usd: 0.45, status: 'STOPPED' }],
      },
      payload: {
        children: {
          task: {
            metadata: { 'preloop.ai/cost': 0.45, 'preloop.ai/tokens': 3 },
          },
        },
      },
    };
    row.resolved_input_prompt = 'Check. Child spend $0.45';
    await mount();
    const view = element as unknown as {
      handleWebSocketMessage(event: unknown): void;
      execution: typeof row;
      formatMetadataMessage(event: unknown): string;
    };
    for (const type of [
      'model_gateway_call',
      'token_usage_update',
      'budget_update',
      'status_update',
    ]) {
      view.handleWebSocketMessage({
        type,
        execution_id: 'run',
        timestamp: run.start_time,
        payload: {
          total_tokens: 110,
          estimated_cost: 0.45,
          budget_used: 0.45,
          result: {
            usage: { total_tokens: 110 },
            pricing_available: true,
            cost: 0.45,
            outcome: 'completed',
          },
          response: { usage: { cost: 0.45, total_tokens: 110 } },
        },
      });
    }
    await element.updateComplete;
    expect(JSON.stringify(view.execution)).to.include('completed');
    expect(JSON.stringify(view.execution)).not.to.match(
      /0\.45|pricing_available|110/
    );
    expect(JSON.stringify(view.execution)).not.to.include('preloop.ai/tokens');
    expect(
      view.formatMetadataMessage({
        type: 'milestone',
        payload: {
          milestone: 'tree_stopped',
          message: 'One stopped; tree cost $0.45',
        },
      })
    ).to.equal('One stopped');
    expect(text()).not.to.match(/\$0\.45|\$0\.00/);
    expect(count()).to.equal(0);
  });

  it('does not interpret missing permissions as explicit OSS authorization', async () => {
    profile = async () =>
      Response.json({ id: 'member', account_id: 'account' });
    await mount();
    expect(count()).to.equal(0);
    expect(text()).not.to.include('$0.42');
  });

  it('honors an explicit unrestricted OSS profile outside a prepared frame', async () => {
    profile = async () =>
      Response.json({ id: 'member', account_id: 'account', permissions: null });
    await mount();
    expect(count()).to.equal(1);
    expect(text()).to.include('$0.42');
  });
});
