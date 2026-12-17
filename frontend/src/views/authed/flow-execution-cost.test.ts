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
      if (path.endsWith('/users/me')) return profile();
      if (path.endsWith('/executions')) return Response.json([row]);
      if (path.endsWith('/executions/run')) return Response.json(row);
      if (path.endsWith('/flows/flow'))
        return Response.json({
          id: 'flow',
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
    await waitUntil(() => text().includes('220'));
    await element.updateComplete;
  }

  for (const list of [false, true]) {
    const name = list ? 'list' : 'detail';
    for (const withheld of [false, true]) {
      it(`keeps ${name} tokens and links without spend on ${withheld ? 'server refusal' : 'legacy priced rows'}`, async () => {
        session(withheld ? full : ['view_flows']);
        row.cost_withheld = withheld;
        row.result = { gateway_metered: false };
        await mount(list);
        expect(text()).not.to.match(/\$0\.42|\$0\.68|not metered|not priced/i);
        expect(
          element.shadowRoot!.querySelector('[data-testid="resume-of-link"]')
        ).to.exist;
        expect(count()).to.equal(0);
        if (!list) {
          expect(
            element.shadowRoot!.querySelector('[data-testid="strip-cost"]')
          ).not.to.exist;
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
          expect(tree.textContent).not.to.match(/\$0\.42|\$0\.36/);
        }
      });
    }
    it(`keeps authorized OSS ${name} costs`, async () => {
      session(null);
      await mount(list);
      expect(text()).to.include('$0.42');
      expect(text()).to.include('$0.68');
      expect(count()).to.equal(list ? 0 : 1);
    });
  }

  it('does not turn a failed profile into unrestricted access', async () => {
    profile = async () => Response.json({}, { status: 403 });
    await mount();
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
    expect(JSON.stringify(view.logs)).to.include('110');
    expect(JSON.stringify(view.logs)).not.to.match(/0\.45|pricing_available/);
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
        response: { usage: { total_tokens: 110, cost: 0.45 } },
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
      row.result = result;
      logs = [event];
      await mount();
      const view = element as unknown as {
        logs: unknown[];
        execution: typeof row;
        handleWebSocketMessage(event: unknown): void;
      };
      await waitUntil(() => view.logs.length === 1);
      const visible = allowed
        ? result
        : { ...ordinary, response: { usage: { total_tokens: 110 } } };
      const payload = allowed ? event.payload : { ...status, result: visible };
      expect(view.execution.result).to.deep.equal(visible);
      expect(view.logs[0]).to.deep.equal({ ...event, payload });
      view.handleWebSocketMessage({ ...event, seq: 1 });
      expect(view.logs[1]).to.deep.equal({ ...event, seq: 1, payload });
      expect(view.execution.result).to.deep.equal(visible);
      expect(result.response.usage.cost).to.equal(0.45);
    });

    it(`keeps report content and counters on a result-only update (cost access=${allowed})`, () => {
      const ordinary = {
        schema: 'preloop.delivery_report/v1',
        invoice_usd: 12,
        cost: '123',
        usage: { rent_usd: 4 },
        summary: { shipped: 1 },
      };
      const spend = {
        total_tokens: 15,
        source: 'gateway',
        skipped_for_budget: ['example/app#2'],
      };
      const result = {
        ...ordinary,
        spend: { ...spend, cost_usd: 0, limit_usd: 7 },
        shipped: [{ ref: 'example/app#1', cost_usd: 0.25 }],
        delta: { previous_report: { shipped: 2, spend_usd: 1.5 } },
        report_markdown: '## What this run spent\n\n$0.00 of a $7.00 ceiling.',
        choices: [{ delta: { usage: { total_tokens: 15, cost: '0' } } }],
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
        choices: [{ delta: { usage: { total_tokens: 15 } } }],
        stream_events: [
          {
            data: {
              usage: {
                input_tokens: 10,
                input_tokens_details: { cached_tokens: 2 },
              },
            },
          },
        ],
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
        premium_requests: 2,
      };
      const result = {
        ...ordinary,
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
    ]) {
      view.handleWebSocketMessage({
        type,
        execution_id: 'run',
        timestamp: run.start_time,
        payload: {
          total_tokens: 110,
          estimated_cost: 0.45,
          budget_used: 0.45,
          response: { usage: { cost: 0.45, total_tokens: 110 } },
        },
      });
    }
    await element.updateComplete;
    expect(JSON.stringify(view.execution)).not.to.include('0.45');
    expect(JSON.stringify(view.execution)).to.include('preloop.ai/tokens');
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

  it('keeps a legacy OSS profile distinct from an absent profile', async () => {
    profile = async () =>
      Response.json({ id: 'member', account_id: 'account' });
    await mount();
    expect(count()).to.equal(1);
    expect(text()).to.include('$0.42');
  });
});
