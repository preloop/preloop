import { expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import { invalidateApiCaches } from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import { visibleEvent, visibleExecution } from './execution-cost';
import './flow-execution-view';
import './flow-executions-view';
import type { FlowExecutionView } from './flow-execution-view';
import type { FlowExecutionsView } from './flow-executions-view';

describe('execution cost access', () => {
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
  let profile: () => Promise<Response>;
  let element: FlowExecutionView | FlowExecutionsView;

  function session(permissions: string[] | null): void {
    setConsoleSession({
      enabled: false,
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
    profile = async () => Response.json({ permissions: full });
    metrics = async () =>
      Response.json({
        tool_calls: 3,
        estimated_cost: 0.42,
        has_pricing: true,
        token_usage: { total_tokens: 110 },
      });
    sinon.stub(unifiedWebSocketManager, 'subscribe').returns(() => {});
    sinon.stub(window, 'fetch').callsFake(async (input, init) => {
      const path = new URL(String(input), location.origin).pathname;
      reads.push(path);
      if ((init?.method ?? 'GET') !== 'GET')
        throw new Error('Unexpected write');
      if (refusedPath && path.endsWith(refusedPath))
        return Response.json({}, { status: 403 });
      if (path.endsWith('/users/me')) return profile();
      if (path.endsWith('/executions')) return Response.json([row]);
      if (path.endsWith('/executions/run'))
        return refused
          ? Response.json({}, { status: 403 })
          : Response.json(row);
      if (path.endsWith('/evidence-status')) return evidence();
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
          execution: run,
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
            total_tokens: 110,
            total_estimated_cost: 0.36,
          },
        });
      if (path.endsWith('/metrics')) return metrics();
      if (path.endsWith('/flows/summary')) return Response.json([]);
      if (path.endsWith('/logs')) return Response.json({ logs });
      if (path.endsWith('/gateway-events'))
        return Response.json({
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
      return Response.json({}, { status: 404 });
    });
  });

  afterEach(() => {
    element?.remove();
    setConsoleSession(null);
    sinon.restore();
    localStorage.clear();
  });

  const text = (): string => element.shadowRoot!.textContent ?? '';
  const count = (): number =>
    reads.filter((path) => path.endsWith('/metrics')).length;
  async function mount(list = false): Promise<void> {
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
    await waitUntil(() =>
      element.shadowRoot!.querySelector('[data-testid="resume-of-link"]')
    );
    await element.updateComplete;
  }

  for (const list of [false, true]) {
    const name = list ? 'list' : 'detail';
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
