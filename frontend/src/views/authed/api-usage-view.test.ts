import { render } from 'lit';
import { fixture, html, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import { resolveTimeRange } from '../../utils/time-range';
import type { GatewayUsageByModel } from '../../types';

import './api-usage-view';
import type { ApiUsageView } from './api-usage-view';
import {
  API_USAGE_BREAKDOWN_PAGE,
  API_USAGE_SESSION_PAGE,
} from './api-usage-view';

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function searchResponseWithExcerpt(excerpt: string) {
  return {
    period_start: '2026-02-08T00:00:00Z',
    period_end: '2026-03-09T23:59:59Z',
    query: 'rollback',
    total: 1,
    limit: 10,
    offset: 0,
    items: [
      {
        api_usage_id: 'usage-range-probe',
        timestamp: '2026-03-09T19:15:00Z',
        status_code: 200,
        outcome: 'success',
        endpoint: '/openai/v1/responses',
        method: 'POST',
        provider_name: 'OpenAI',
        model_alias: 'openai/gpt-5',
        flow_id: 'flow-1',
        flow_name: 'Triage Assistant',
        flow_execution_id: 'execution-1',
        runtime_session_id: 'runtime-session-1',
        session_source_type: 'flow_execution',
        session_source_id: 'execution-1',
        session_reference: 'session-abc123',
        runtime_principal_type: 'flow_execution',
        runtime_principal_id: 'execution-1',
        runtime_principal_name: 'Triage Assistant',
        estimated_cost: 0.27,
        token_usage: {
          prompt_tokens: 250,
          completion_tokens: 80,
          total_tokens: 330,
        },
        excerpt,
        meta_data: {
          source: 'gateway_interaction',
          endpoint_kind: 'responses',
        },
      },
    ],
  };
}

describe('ApiUsageView', () => {
  let fetchStub: sinon.SinonStub;
  let originalUrl: string;
  let defaultUsageFetch: (input: RequestInfo | URL) => Promise<Response>;

  beforeEach(() => {
    originalUrl = window.location.href;
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');

    defaultUsageFetch = async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();

      if (url.startsWith('/api/v1/account/gateway-usage/summary')) {
        return new Response(
          JSON.stringify({
            period_start: '2026-02-08T00:00:00Z',
            period_end: '2026-03-09T23:59:59Z',
            total_requests: 42,
            successful_requests: 39,
            failed_requests: 3,
            token_usage: {
              prompt_tokens: 12000,
              completion_tokens: 4500,
              total_tokens: 16500,
            },
            estimated_cost: 3.456,
            budget: {
              monthly_limit_usd: 50,
              soft_limit_usd: 25,
              current_spend_usd: 12.5,
              soft_limit_exceeded: false,
              hard_limit_exceeded: false,
            },
            requests_by_day: [
              {
                date: '2026-03-08',
                request_count: 12,
                estimated_cost: 1.23,
                total_tokens: 5000,
              },
              {
                date: '2026-03-09',
                request_count: 30,
                estimated_cost: 2.226,
                total_tokens: 11500,
              },
            ],
            usage_by_model: [
              {
                ai_model_id: 'model-1',
                model_alias: 'openai/gpt-5',
                provider_name: 'OpenAI',
                request_count: 28,
                token_usage: {
                  prompt_tokens: 8000,
                  completion_tokens: 3200,
                  total_tokens: 11200,
                },
                estimated_cost: 2.75,
              },
              {
                ai_model_id: 'model-2',
                model_alias: 'anthropic/claude-sonnet-4',
                provider_name: 'Anthropic',
                request_count: 14,
                token_usage: {
                  prompt_tokens: 4000,
                  completion_tokens: 1300,
                  total_tokens: 5300,
                },
                estimated_cost: 0.706,
              },
            ],
            usage_by_flow: [
              {
                flow_id: 'flow-1',
                flow_name: 'Triage Assistant',
                request_count: 24,
                token_usage: {
                  prompt_tokens: 7000,
                  completion_tokens: 2500,
                  total_tokens: 9500,
                },
                estimated_cost: 1.98,
              },
              {
                flow_id: 'flow-2',
                flow_name: 'PR Reviewer',
                request_count: 18,
                token_usage: {
                  prompt_tokens: 5000,
                  completion_tokens: 2000,
                  total_tokens: 7000,
                },
                estimated_cost: 1.476,
              },
            ],
            usage_by_session: [
              {
                runtime_session_id: 'runtime-session-seat',
                session_source_type: 'api_key',
                session_source_id: 'key-1:seat-session-1',
                runtime_principal_type: 'api_key',
                runtime_principal_id: 'key-1',
                runtime_principal_name: 'Claude organization: Example Team',
                claude_seat_email: 'jane.doe@example.com',
                flow_execution_id: null,
                flow_id: null,
                flow_name: null,
                model_alias: 'anthropic/claude-opus-5-5',
                provider_name: 'anthropic',
                request_count: 3,
                token_usage: {
                  prompt_tokens: 40500,
                  completion_tokens: 19,
                  total_tokens: 40519,
                },
                estimated_cost: 0,
                last_activity_at: '2026-03-09T18:15:00Z',
                last_request_at: '2026-03-09T18:15:00Z',
              },
              {
                runtime_session_id: 'runtime-session-1',
                runtime_session_name: 'Triage Assistant',
                session_source_type: 'flow_execution',
                session_source_id: 'execution-1',
                runtime_principal_type: 'flow_execution',
                runtime_principal_id: 'execution-1',
                runtime_principal_name: 'Triage Assistant',
                flow_execution_id: 'execution-1',
                flow_id: 'flow-1',
                flow_name: 'Triage Assistant',
                session_reference: 'session-abc123',
                model_alias: 'openai/gpt-5',
                provider_name: 'OpenAI',
                request_count: 16,
                token_usage: {
                  prompt_tokens: 5000,
                  completion_tokens: 1900,
                  total_tokens: 6900,
                },
                estimated_cost: 1.64,
                last_activity_at: '2026-03-09T19:15:00Z',
                last_request_at: '2026-03-09T19:15:00Z',
              },
              {
                runtime_session_id: 'runtime-session-2',
                runtime_session_name: 'Workspace Agent',
                session_source_type: 'codex',
                session_source_id: 'codex-run-1',
                runtime_principal_type: 'codex',
                runtime_principal_id: 'workspace-agent',
                runtime_principal_name: 'Workspace Agent',
                flow_execution_id: null,
                flow_id: null,
                flow_name: null,
                session_reference: 'terminal-session-42',
                model_alias: 'anthropic/claude-sonnet-4',
                provider_name: 'Anthropic',
                request_count: 4,
                token_usage: {
                  prompt_tokens: 1000,
                  completion_tokens: 400,
                  total_tokens: 1400,
                },
                estimated_cost: 0.12,
                started_at: '2026-03-09T18:00:00Z',
                last_activity_at: '2026-03-09T20:00:00Z',
                last_request_at: '2026-03-09T20:00:00Z',
                ended_at: null,
              },
              {
                runtime_session_id: 'runtime-session-3',
                runtime_session_name: 'Nightly Reviewer',
                session_source_type: 'flow_execution',
                session_source_id: '2f1c8d9a-4b7e-4c21-9f3a-6d0e5b8c1a77',
                runtime_principal_type: 'flow_execution',
                runtime_principal_id: '2f1c8d9a-4b7e-4c21-9f3a-6d0e5b8c1a77',
                runtime_principal_name: 'Nightly Reviewer',
                flow_execution_id: '2f1c8d9a-4b7e-4c21-9f3a-6d0e5b8c1a77',
                flow_id: 'flow-2',
                flow_name: 'PR Reviewer',
                session_reference: 'session-def456',
                model_alias: 'openai/gpt-5',
                provider_name: 'OpenAI',
                request_count: 9,
                token_usage: {
                  prompt_tokens: 3000,
                  completion_tokens: 900,
                  total_tokens: 3900,
                },
                estimated_cost: 0.41,
                last_activity_at: '2026-03-09T21:00:00Z',
                last_request_at: '2026-03-09T21:00:00Z',
              },
            ],
          }),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }
        );
      }

      if (url.startsWith('/api/v1/account/gateway-usage/search')) {
        return new Response(
          JSON.stringify({
            period_start: '2026-02-08T00:00:00Z',
            period_end: '2026-03-09T23:59:59Z',
            query: null,
            total: 2,
            limit: 10,
            offset: 0,
            items: [
              {
                api_usage_id: 'usage-1',
                timestamp: '2026-03-09T19:15:00Z',
                status_code: 200,
                outcome: 'success',
                endpoint: '/openai/v1/responses',
                method: 'POST',
                provider_name: 'OpenAI',
                model_alias: 'openai/gpt-5',
                flow_id: 'flow-1',
                flow_name: 'Triage Assistant',
                flow_execution_id: 'execution-1',
                runtime_session_id: 'runtime-session-1',
                session_source_type: 'flow_execution',
                session_source_id: 'execution-1',
                session_reference: 'session-abc123',
                runtime_principal_type: 'flow_execution',
                runtime_principal_id: 'execution-1',
                runtime_principal_name: 'Triage Assistant',
                estimated_cost: 0.27,
                token_usage: {
                  prompt_tokens: 250,
                  completion_tokens: 80,
                  total_tokens: 330,
                },
                excerpt:
                  'request.input: Please review the production rollback checklist response.output_text: Rollback checklist reviewed successfully',
                meta_data: {
                  source: 'gateway_interaction',
                  endpoint_kind: 'responses',
                },
              },
              {
                api_usage_id: 'usage-2',
                timestamp: '2026-03-09T20:00:00Z',
                status_code: 500,
                outcome: 'error',
                endpoint: '/anthropic/v1/messages',
                method: 'POST',
                provider_name: 'Anthropic',
                model_alias: 'anthropic/claude-sonnet-4',
                flow_id: null,
                flow_name: null,
                flow_execution_id: null,
                runtime_session_id: 'runtime-session-2',
                session_source_type: 'codex',
                session_source_id: 'codex-run-1',
                session_reference: 'terminal-session-42',
                runtime_principal_type: 'codex',
                runtime_principal_id: 'workspace-agent',
                runtime_principal_name: 'Workspace Agent',
                estimated_cost: 0.03,
                token_usage: {
                  prompt_tokens: 120,
                  completion_tokens: 0,
                  total_tokens: 120,
                },
                excerpt:
                  'request.input: Diagnose failed deployment response.error: provider timeout',
                meta_data: {
                  source: 'gateway_interaction',
                  endpoint_kind: 'messages',
                },
              },
            ],
          }),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }
        );
      }

      return new Response(
        JSON.stringify({ detail: `Unhandled request: ${url}` }),
        {
          status: 500,
          headers: { 'Content-Type': 'application/json' },
        }
      );
    };

    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(defaultUsageFetch);
  });

  afterEach(() => {
    window.history.replaceState(window.history.state, '', originalUrl);
    fetchStub.restore();
    localStorage.clear();
  });

  it('shows scoped matches before the summary and keeps them on a summary error', async () => {
    const bounds =
      'start_date=2026-03-01T00:00:00.123456Z&end_date=2026-03-10T00:00:00Z';
    history.replaceState(
      {},
      '',
      '/console/cost/gateway?model=model%2Fa&provider=example&agent=worker&' +
        bounds
    );
    let release!: () => void;
    const pending = new Promise<void>((resolve) => (release = resolve));
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/agents/worker?'))
        return jsonResponse({
          agent: { id: 'worker', session_source_id: 'source' },
        });
      if (url.includes('/gateway-usage/summary')) {
        await pending;
        return jsonResponse({}, 503);
      }
      if (url.includes('/gateway-usage/search'))
        return jsonResponse(searchResponseWithExcerpt('indexed sample'));
      if (url.includes('/gateway-usage/export')) return jsonResponse({}, 413);
      return defaultUsageFetch(input);
    });
    const el = await fixture<ApiUsageView>(
      html`<api-usage-view></api-usage-view>`
    );
    const root = el.shadowRoot!;
    try {
      await waitUntil(
        () => root.querySelector('.search-row')?.getBoundingClientRect().height
      );
      expect(el['loading']).to.equal(true);
      expect(root.textContent).to.contain('indexed sample');
      await el['exportUsage']();
      const calls = fetchStub
        .getCalls()
        .map((c) => new URL(String(c.args[0]), location.origin))
        .filter((u) => u.pathname.includes('/gateway-usage/'));
      expect(
        calls.filter((u) => u.pathname.endsWith('/export'))
      ).to.have.length(1);
      expect(
        calls.filter((u) => u.pathname.endsWith('/search'))
      ).to.have.length(1);
      for (const url of calls) {
        const q = url.searchParams;
        expect(q.get('start_date')).to.equal('2026-03-01T00:00:00.123456Z');
        expect(q.get('end_date')).to.equal('2026-03-10T00:00:00Z');
        const search = url.pathname.endsWith('/search');
        expect(q.get('model_alias')).to.equal(search ? 'model/a' : null);
        expect(q.get('provider_name')).to.equal(search ? 'example' : null);
        expect(q.get('runtime_principal_id')).to.equal(
          search ? 'source' : null
        );
        if (search) {
          expect(q.get('limit')).to.equal('10');
          expect(q.get('include_total')).to.equal('false');
        }
      }
    } finally {
      release();
    }
    await waitUntil(() => !el['loading']);
    expect(root.textContent).to.contain('indexed sample');
    expect(root.querySelector('.stats-grid')).to.equal(null);
  });

  it('never widens an unavailable agent to an account search', async () => {
    history.replaceState({}, '', '/console/cost/gateway?agent=missing');
    const el = await fixture<ApiUsageView>(
      html`<api-usage-view></api-usage-view>`
    );
    await waitUntil(() => !!el['searchError'] && !!el['summary']);
    expect(
      fetchStub
        .getCalls()
        .some((c) => String(c.args[0]).includes('/gateway-usage/search'))
    ).to.equal(false);
  });

  it('blocks reads and export on a mismatched account link', async () => {
    history.replaceState(
      {},
      '',
      '/console/cost/gateway?account_id=00000000-0000-0000-0000-000000000001&start_date=2026-03-01T00:00:00Z&end_date=2026-03-02T00:00:00Z'
    );
    fetchStub.callsFake(async (input: RequestInfo | URL) =>
      String(input).endsWith('/account/details')
        ? jsonResponse({ id: 'other' })
        : defaultUsageFetch(input)
    );
    const el = await fixture<ApiUsageView>(
      html`<api-usage-view></api-usage-view>`
    );
    await waitUntil(() => !el['loading']);
    await el['exportUsage']();
    expect(el['error']).to.contain('active account');
    expect(
      fetchStub
        .getCalls()
        .some((c) => String(c.args[0]).includes('/gateway-usage/'))
    ).to.equal(false);
  });

  it('restores a shared gateway range, replaces it in the URL and reads Back state', async () => {
    history.replaceState(
      {},
      '',
      '/console/cost/gateway?range=last-7&source=shared#detail'
    );
    const element = await fixture<ApiUsageView>(
      html`<api-usage-view></api-usage-view>`
    );
    const select = element.shadowRoot!.querySelector('time-range-select')!;
    expect(select.value).to.equal('last-7');
    const gatewayRequests = fetchStub
      .getCalls()
      .map(({ args }) => String(args[0]));
    const initial = gatewayRequests.find(
      (url) =>
        url.startsWith('/api/v1/account/gateway-usage/summary') &&
        url.includes('include_breakdown=true')
    );
    const params = new URL(initial!, window.location.origin).searchParams;
    const end = new Date(params.get('end_date')!);
    expect(params.get('start_date')).to.equal(
      resolveTimeRange('last-7', end).startDate
    );

    const historyLength = history.length;
    select.dispatchEvent(
      new CustomEvent('range-change', { detail: { value: 'last-90' } })
    );
    await element.updateComplete;
    expect(select.value).to.equal('last-90');
    expect(new URLSearchParams(location.search).get('range')).to.equal(
      'last-90'
    );
    expect(new URLSearchParams(location.search).get('source')).to.equal(
      'shared'
    );
    expect(location.hash).to.equal('#detail');
    expect(history.length).to.equal(historyLength);

    history.replaceState({}, '', '/console/cost/gateway?range=last-7');
    window.dispatchEvent(new PopStateEvent('popstate'));
    await element.updateComplete;
    expect(select.value).to.equal('last-7');
  });

  it('offers a usage export for the current reporting window', async () => {
    const element = await fixture<ApiUsageView>(
      html`<api-usage-view></api-usage-view>`
    );
    await element.updateComplete;
    const button = element.shadowRoot!.querySelector('[data-export-usage]');
    expect(button).to.exist;
    expect(button!.textContent).to.contain('Export usage');
  });

  it('renders usage totals while captured interactions and telemetry are pending', async () => {
    let release!: () => void;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        if (
          input.toString().includes('/gateway-usage/search') ||
          input.toString().includes('/rate-limit')
        )
          await held;
        return defaultUsageFetch(input, init);
      }
    );
    const el = await fixture<ApiUsageView>(
      html`<api-usage-view></api-usage-view>`
    );
    try {
      await waitUntil(() => !(el as any).loading && !!(el as any).summary);
      await el.updateComplete;
      expect((el as any).summary.total_requests).to.equal(42);
      expect(el.shadowRoot!.textContent).to.include(
        'Loading captured interactions'
      );
      expect(el.shadowRoot!.textContent).not.to.include(
        'No captured gateway interactions'
      );
      const summaryCall = fetchStub
        .getCalls()
        .find(
          (call) =>
            call.args[0].toString().includes('include_breakdown=true') &&
            !call.args[0].toString().includes('session_limit')
        )!;
      expect(summaryCall.args[0].toString()).to.include('breakdown=models');
      // Sessions page on their own request (#1585).
      expect(summaryCall.args[0].toString()).not.to.include(
        'breakdown=sessions'
      );
      expect(summaryCall.args[0].toString()).not.to.include('breakdown=tools');
    } finally {
      release();
    }
    await waitUntil(() => !(el as any).searchLoading);
  });

  it('renders current usage while the totals-only comparison request is pending', async () => {
    let release!: () => void;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      if (input.toString().includes('include_breakdown=false')) await pending;
      return defaultUsageFetch(input);
    });
    const el = (await fixture(
      html`<api-usage-view></api-usage-view>`
    )) as ApiUsageView;
    try {
      await waitUntil(() => !(el as any).loading && !!(el as any).summary);
      await el.updateComplete;
      expect((el as any).summary.total_requests).to.equal(42);
      expect((el as any).previousSummary).to.equal(null);
      const comparisons = fetchStub
        .getCalls()
        .filter((call) =>
          call.args[0].toString().includes('include_breakdown=false')
        );
      expect(comparisons).to.have.length(1);
      expect(comparisons[0].args[0].toString()).to.include('start_date=');
      expect(comparisons[0].args[0].toString()).to.include('end_date=');
    } finally {
      release();
    }
    await waitUntil(() => !!(el as any).previousSummary);
    expect((el as any).previousSummary.total_requests).to.equal(42);
  });

  it('renders account gateway usage totals with runtime session breakdowns', async () => {
    const element = (await fixture(
      html`<api-usage-view></api-usage-view>`
    )) as ApiUsageView;

    await waitUntil(
      () => !(element as any).loading && (element as any).summary !== null,
      'API usage view did not finish loading'
    );
    await element.updateComplete;

    const content = element.shadowRoot?.textContent || '';

    const names = Array.from(
      element.shadowRoot!.querySelectorAll('sl-button sl-visually-hidden'),
      (node) => node.textContent?.trim()
    );
    expect(names).to.include('for openai/gpt-5 · OpenAI');
    expect(new Set(names).size).to.equal(2);
    expect(content).to.contain('Requests · 30d');
    expect(content).to.contain('42');
    expect(content).to.contain('$3.46');
    expect(content).to.contain('16.5K');
    expect(content).to.contain('92.9%');
    expect(content).to.contain('3 failed');
    expect(content).to.contain('openai/gpt-5');
    expect(content).to.contain('Triage Assistant');
    expect(content).to.contain('Recent runtime sessions');
    expect(content).to.contain('Workspace Agent');
    expect(content).to.contain('Codex');
    // A Claude seat routed through a connected organization is funded by
    // the seat's own subscription, not by the connection's binding key.
    const seatRow = [
      ...(element.shadowRoot?.querySelectorAll('.session-primary') ?? []),
    ].find((row) => row.textContent?.includes('Example Team'));
    const seatText = seatRow?.textContent?.replace(/\s+/g, ' ') ?? '';
    expect(seatText).to.contain('Claude subscription · jane.doe@example.com');
    expect(seatText).not.to.contain('Api Key');
    expect(content).to.contain('Budget snapshot');
    expect(content).to.contain('$12.50');
    expect(content).to.contain('Captured interactions');
    expect(content).to.contain('production rollback checklist');
    expect(content).to.contain('provider timeout');

    const flowExecutionLink = element.shadowRoot?.querySelector(
      'a[href="/console/flows/executions/execution-1"]'
    );
    const nonFlowLink = element.shadowRoot?.querySelector(
      'a[href="/console/flows/executions/codex-run-1"]'
    );

    expect(flowExecutionLink).to.not.equal(null);
    expect(nonFlowLink).to.equal(null);

    const summaryCall = fetchStub
      .getCalls()
      .find((call) =>
        String(call.args[0]).startsWith('/api/v1/account/gateway-usage/summary')
      );

    expect(summaryCall).to.not.equal(undefined);
    expect(String(summaryCall?.args[0])).to.contain('start_date=');
    expect(String(summaryCall?.args[0])).to.contain('end_date=');

    const searchCall = fetchStub
      .getCalls()
      .find((call) =>
        String(call.args[0]).startsWith('/api/v1/account/gateway-usage/search')
      );

    expect(searchCall).to.not.equal(undefined);
    expect(String(searchCall?.args[0])).to.contain('limit=10');
  });

  for (const useNew of [false, true]) {
    it(`distinguishes model price gaps from measured zero in ${useNew ? 'New' : 'Classic'}`, async () => {
      setNewConsoleForTest(useNew);
      try {
        const element = await fixture<ApiUsageView>(
          html`<api-usage-view></api-usage-view>`
        );
        await waitUntil(() => !!element['summary']);
        const root = element.shadowRoot!;
        if (useNew)
          root.querySelector<HTMLElement>('.console-more > summary')!.click();
        const summary = element['summary']!;
        const model = (
          alias: string,
          cost: number,
          unpriced: number,
          zero: number
        ): GatewayUsageByModel => ({
          ...summary.usage_by_model[0],
          model_alias: alias,
          request_count: unpriced + zero + Number(cost > 0),
          estimated_cost: cost,
          unpriced_request_count: unpriced,
          zero_priced_request_count: zero,
        });
        const models = [
          model('missing', 0, 1, 0),
          model('zero', 0, 0, 1),
          model('mixed zero', 0, 1, 1),
          model('mixed paid', 0.0012, 2, 0),
          model('paid', 2, 0, 0),
        ];
        const original = structuredClone(models);
        element['summary'] = { ...summary, usage_by_model: models };
        await element.updateComplete;
        const costs = (): string[] =>
          Array.from(
            root.querySelectorAll('.model-breakdown tr[data-row]'),
            (row) =>
              row.lastElementChild!.textContent!.trim().replace(/\s+/g, ' ')
          );
        expect(costs()).to.deep.equal([
          '$2.00',
          '< $0.01 Partial · 2 unpriced',
          'Unpriced',
          '$0.00',
          '$0.00 Partial · 1 unpriced',
        ]);
        expect(root.querySelector('.model-breakdown [title="$0.0012"]')).to
          .exist;
        await loadShoelaceTokens();
        const table = root.querySelector<HTMLElement>('.model-breakdown')!;
        table.style.width = '318px';
        const scroll = table.querySelector('.table-scroll')!;
        expect(scroll.clientWidth).to.be.greaterThan(0);
        expect(scroll.scrollWidth).to.equal(scroll.clientWidth);
        element.modelTable.setSearch('mixed');
        element.modelTable.toggleSort('cost');
        await element.updateComplete;
        expect(costs()).to.deep.equal([
          '$0.00 Partial · 1 unpriced',
          '< $0.01 Partial · 2 unpriced',
        ]);
        expect(models).to.deep.equal(original);
      } finally {
        resetConsolePreferencesForTest();
      }
    });
  }

  it('keeps older amounts and avoids inferring zero from missing or failed usage', async () => {
    const element = await fixture<ApiUsageView>(
      html`<api-usage-view></api-usage-view>`
    );
    await waitUntil(() => !!element['summary']);
    const summary = element['summary']!;
    const legacy = { ...summary.usage_by_model[0], estimated_cost: 0 };
    const empty = {
      ...legacy,
      request_count: 0,
      token_usage: { prompt_tokens: 0, completion_tokens: 0, total_tokens: 0 },
      unpriced_request_count: 0,
      zero_priced_request_count: 0,
    };
    element['summary'] = {
      ...summary,
      usage_by_model: [
        summary.usage_by_model[1],
        legacy,
        {
          ...empty,
          model_alias: 'failed',
          request_count: 1,
          failed_request_count: 1,
        },
        { ...empty, model_alias: 'idle' },
      ],
    };
    await element.updateComplete;
    const cells = element.shadowRoot!.querySelectorAll(
      '.model-breakdown tr[data-row] td:last-child'
    );
    expect(Array.from(cells, (cell) => cell.textContent!.trim())).to.deep.equal(
      ['$0.71', 'Unknown', 'Unknown', 'No requests']
    );
    expect(cells[1].querySelector('[title]')).to.be.null;
  });

  it('windows long lists, takes the full page width, and lays out rate-limit rows', async () => {
    const element = (await fixture(
      html`<api-usage-view></api-usage-view>`
    )) as ApiUsageView;
    await waitUntil(
      () => !(element as any).loading && (element as any).summary !== null,
      'API usage view did not finish loading'
    );
    const base = (element as any).summary;
    const usage = { prompt_tokens: 1, completion_tokens: 1, total_tokens: 2 };
    (element as any).summary = {
      ...base,
      requests_by_day: Array.from({ length: 30 }, (_, i) => ({
        date: `2026-03-${String(i + 1).padStart(2, '0')}`,
        request_count: i,
        estimated_cost: i,
        total_tokens: 0,
      })),
      usage_by_model: Array.from({ length: 15 }, (_, i) => ({
        ai_model_id: `m-${i}`,
        model_alias: `example/model-${i}`,
        provider_name: 'Example',
        request_count: i,
        token_usage: usage,
        estimated_cost: i,
      })),
    };
    (element as any).rateLimitReport = {
      totals: {
        rate_limited_requests: 0,
        blocked_ms: 0,
        last_rate_limited_at: null,
        quota_exhausted_count: 0,
        transient_count: 0,
      },
      latest_snapshots: [
        {
          model_alias: 'example/model-1',
          provider_name: 'Example provider',
          observed_at: '2026-03-09T00:00:00Z',
          rate_limit: { requests_remaining: 90, requests_limit: 100 },
        },
      ],
    };
    await element.updateComplete;
    const root = element.shadowRoot!;
    // No dashboard grid with an empty side column: the page fills the shell.
    expect(root.querySelector('.column-layout.dashboard')).to.equal(null);
    expect(
      root.querySelector('view-header')!.getAttribute('headertext')
    ).to.equal('Gateway traffic');

    expect(root.querySelectorAll('.daily-row')).to.have.length(14);
    // The collapsed list keeps the most recent days.
    expect(root.querySelector('.daily-list')!.textContent).to.contain('30');
    // Models page at five on the shared table (#1585), most expensive first.
    const modelRows = () =>
      root.querySelectorAll('.model-breakdown tbody tr[data-row]');
    expect(modelRows()).to.have.length(API_USAGE_BREAKDOWN_PAGE);
    const pager = root.querySelector(
      '.model-breakdown table-pagination'
    ) as HTMLElement & { updateComplete: Promise<unknown> };
    await pager.updateComplete;
    expect(
      pager.shadowRoot!.querySelector('.range')!.textContent!.trim()
    ).to.equal('1-5 of 15 models');
    (pager.shadowRoot!.querySelector('sl-button.next') as HTMLElement).click();
    await element.updateComplete;
    expect(modelRows()).to.have.length(5);
    element.modelTable.setPageIndex(0);
    window.history.replaceState(null, '', window.location.pathname);

    // Provider snapshots get their own flexible row, not the 4-track grid
    // that squeezed the name to one letter per line.
    const snapshotsSection = root.querySelector(
      'collapsible-section[storage-key="api-usage:snapshots"]'
    ) as HTMLElement & { open: boolean; updateComplete: Promise<unknown> };
    expect(snapshotsSection.open).to.equal(false);
    snapshotsSection.shadowRoot!.querySelector('button')!.click();
    await snapshotsSection.updateComplete;
    const snapshot = root.querySelector('.snapshot-row')!;
    expect(snapshot).to.exist;
    expect(snapshot.classList.contains('breakdown-row')).to.equal(false);
    const name = snapshot.querySelector('.breakdown-primary') as HTMLElement;
    expect(name.getBoundingClientRect().width).to.be.greaterThan(60);
  });

  it('states tokens before cost, split in and out, and stays quiet on unreported cache', async () => {
    const element = (await fixture(
      html`<api-usage-view></api-usage-view>`
    )) as ApiUsageView;

    await waitUntil(
      () => !(element as any).loading && (element as any).summary !== null,
      'API usage view did not finish loading'
    );
    await element.updateComplete;

    const headers = [
      ...Array.from(element.shadowRoot!.querySelectorAll('.breakdown-header')),
      ...Array.from(element.shadowRoot!.querySelectorAll('data-table thead')),
    ].map((header) => (header.textContent || '').replace(/\s+/g, ' ').trim());
    expect(headers.length).to.be.greaterThan(0);
    for (const header of headers) {
      expect(header.indexOf('Tokens')).to.be.greaterThan(-1);
      expect(header.indexOf('Tokens')).to.be.lessThan(header.indexOf('Cost'));
    }

    const figures = element.shadowRoot!.querySelector(
      '.model-breakdown token-figures'
    ) as HTMLElement & { updateComplete: Promise<unknown> };
    expect(figures).to.exist;
    await figures.updateComplete;
    const text = () =>
      (figures.shadowRoot?.textContent || '').replace(/\s+/g, ' ');
    expect(text()).to.contain('8K in');
    expect(text()).to.contain('3.2K out');
    // This provider reported no cache fields, so the cell claims no hit rate
    // rather than printing a measured looking zero.
    expect(text()).to.not.contain('hit');

    // Once the provider does report a split, the cache segment appears.
    const summary = (element as any).summary;
    summary.usage_by_model[0].token_usage = {
      ...summary.usage_by_model[0].token_usage,
      input_tokens: 8000,
      output_tokens: 3200,
      cache_read_tokens: 6000,
      uncached_input_tokens: 2000,
      cache_hit_ratio: 0.75,
    };
    (element as any).summary = { ...summary };
    await element.updateComplete;
    const updated = element.shadowRoot!.querySelector(
      '.model-breakdown token-figures'
    ) as HTMLElement & { updateComplete: Promise<unknown> };
    await updated.updateComplete;
    expect(
      (updated.shadowRoot?.textContent || '').replace(/\s+/g, ' ')
    ).to.contain('6K hit');
  });

  it('carries the shared range control and restates the window it resolved', async () => {
    const element = (await fixture(
      html`<api-usage-view></api-usage-view>`
    )) as ApiUsageView;

    await waitUntil(
      () => !(element as any).loading && (element as any).summary !== null,
      'API usage view did not finish loading'
    );
    await element.updateComplete;

    // One range vocabulary per page: the shared control, not a select plus
    // two date inputs plus Apply.
    const range = element.shadowRoot?.querySelector('time-range-select');
    expect(range).to.exist;
    expect((range as any).value).to.equal('last-30');
    expect(
      element.shadowRoot?.querySelector('sl-select[label="Date range"]')
    ).to.equal(null);
    expect(element.shadowRoot?.querySelector('sl-input[type="date"]')).to.equal(
      null
    );

    const content = element.shadowRoot?.textContent || '';
    expect(content).to.not.contain('Gateway Usage Filters');
    expect(content).to.not.contain('Apply');

    // The window the numbers cover is restated beside the control that
    // chose it, because the sibling pages used to disagree about "30 days".
    const window = element.shadowRoot
      ?.querySelector('.range-window')
      ?.textContent?.trim();
    expect(window).to.contain(' to ');

    // Four stats, each labelled with the range they cover.
    const labels = Array.from(
      element.shadowRoot?.querySelectorAll('.stat-label') || []
    ).map((node) => node.textContent?.trim());
    expect(labels).to.deep.equal([
      'Requests · 30d',
      '$ est. · 30d',
      'Tokens · 30d',
      'Success rate · 30d',
    ]);
  });

  it('reduces a session row to who ran, on what model, and a short run link', async () => {
    const element = (await fixture(
      html`<api-usage-view></api-usage-view>`
    )) as ApiUsageView;

    await waitUntil(
      () => !(element as any).loading && (element as any).summary !== null,
      'API usage view did not finish loading'
    );
    await element.updateComplete;

    const uuid = '2f1c8d9a-4b7e-4c21-9f3a-6d0e5b8c1a77';
    const link = element.shadowRoot?.querySelector(
      `a[href="/console/flows/executions/${uuid}"]`
    );
    const row = link?.closest('tr');
    const text = row?.textContent?.replace(/\s+/g, ' ').trim() || '';

    expect(text).to.contain('Nightly Reviewer');
    expect(text).to.contain('openai/gpt-5');

    // The run is a short handle that links to the run, with the full id in
    // the title: never a bare UUID where a link was available.
    expect(link?.textContent?.trim()).to.equal('2f1c8d9a');
    expect(link?.getAttribute('title')).to.equal(uuid);

    // The lines that repeated the id in two other spellings are gone.
    expect(text).to.not.contain('Source:');
    expect(text).to.not.contain('Session reference:');
    expect(text).to.not.contain('session-def456');
  });

  // "All time" survived the Filters card: the shared util resolves it to a
  // window with no bounds, so the page asks the server for everything.
  it('offers All time and asks for it without date bounds', async () => {
    const element = (await fixture(
      html`<api-usage-view></api-usage-view>`
    )) as ApiUsageView;

    await waitUntil(
      () => !(element as any).loading && (element as any).summary !== null,
      'API usage view did not finish loading'
    );
    await element.updateComplete;

    const range = element.shadowRoot?.querySelector('time-range-select');
    expect(
      ((range as any).options as { value: string; label: string }[]).map(
        (option) => option.value
      )
    ).to.contain('all');

    const before = fetchStub
      .getCalls()
      .map((call) => String(call.args[0]))
      .filter((url) =>
        url.startsWith('/api/v1/account/gateway-usage/summary')
      ).length;
    range?.dispatchEvent(
      new CustomEvent('range-change', {
        detail: { value: 'all' },
        bubbles: true,
        composed: true,
      })
    );
    await waitUntil(
      () => !(element as any).loading,
      'the All time reload never settled',
      { timeout: 3000 }
    );
    await element.updateComplete;

    const summaryCalls = fetchStub
      .getCalls()
      .map((call) => String(call.args[0]))
      .filter((url) => url.startsWith('/api/v1/account/gateway-usage/summary'))
      .slice(before);
    expect(summaryCalls.length).to.be.greaterThan(0);
    summaryCalls.forEach((url) => {
      expect(url).to.not.contain('start_date=');
      expect(url).to.not.contain('end_date=');
    });
    // No prior window exists, so no comparison request and no false delta:
    // one summary and its first page of sessions.
    expect(summaryCalls.length).to.equal(2);
    expect(
      summaryCalls.filter((url) =>
        url.includes(`session_limit=${API_USAGE_SESSION_PAGE}`)
      ).length
    ).to.equal(1);
    expect(element.shadowRoot?.textContent).to.contain(
      'All recorded gateway spend'
    );
  });

  // Only the captured interactions depend on the query, so a pause in typing
  // costs one request, not the four the whole page costs.
  it('spends one request on a search, not a whole page reload', async () => {
    const element = (await fixture(
      html`<api-usage-view></api-usage-view>`
    )) as ApiUsageView;

    await waitUntil(
      () => !(element as any).loading && (element as any).summary !== null,
      'API usage view did not finish loading'
    );
    await element.updateComplete;

    // Icons are fetched too; only the API calls are counted here.
    const apiCalls = () =>
      fetchStub
        .getCalls()
        .map((call) => String(call.args[0]))
        .filter((url) => url.startsWith('/api/'));
    const callsAfterLoad = apiCalls().length;
    const search = element.shadowRoot?.querySelector(
      'sl-input.usage-search'
    ) as HTMLInputElement;
    search.value = 'rollback';
    search.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));

    await waitUntil(
      () => apiCalls().length > callsAfterLoad,
      'the debounced search never reached the server',
      { timeout: 3000 }
    );
    await waitUntil(
      () => !(element as any).searchLoading,
      'the search never settled',
      { timeout: 3000 }
    );
    await element.updateComplete;

    const newCalls = apiCalls().slice(callsAfterLoad);
    expect(newCalls).to.have.length(1);
    expect(newCalls[0]).to.contain('/api/v1/account/gateway-usage/search');
    expect(newCalls[0]).to.contain('query=rollback');

    // The numbers the search did not touch are still on screen.
    expect(element.shadowRoot?.textContent).to.contain('Requests · 30d');
  });

  // A search that left before the range changed must not land on top of the
  // results the new window already painted.
  it('does not let a stale in-flight search overwrite results after a range change', async () => {
    const element = (await fixture(
      html`<api-usage-view></api-usage-view>`
    )) as ApiUsageView;

    await waitUntil(
      () => !(element as any).loading && (element as any).summary !== null,
      'API usage view did not finish loading'
    );
    await element.updateComplete;

    let resolveStaleSearch: ((response: Response) => void) | undefined;
    let staleSearchStarted = false;

    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.startsWith('/api/v1/account/gateway-usage/search')) {
        if (!staleSearchStarted) {
          staleSearchStarted = true;
          return new Promise<Response>((resolve) => {
            resolveStaleSearch = resolve;
          });
        }
        return jsonResponse(
          searchResponseWithExcerpt('new-range captured interaction')
        );
      }
      return defaultUsageFetch(input);
    });

    const search = element.shadowRoot?.querySelector(
      'sl-input.usage-search'
    ) as HTMLInputElement;
    search.value = 'rollback';
    search.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));

    await waitUntil(
      () => staleSearchStarted,
      'the in-flight search never reached the server',
      { timeout: 3000 }
    );

    const range = element.shadowRoot?.querySelector('time-range-select');
    range?.dispatchEvent(
      new CustomEvent('range-change', {
        detail: { value: 'last-7' },
        bubbles: true,
        composed: true,
      })
    );
    await waitUntil(
      () => !(element as any).loading && (element as any).summary !== null,
      'the range reload never settled',
      { timeout: 3000 }
    );
    await element.updateComplete;

    expect(element.shadowRoot?.textContent).to.contain(
      'new-range captured interaction'
    );
    expect((element as any).searchLoading).to.equal(false);

    resolveStaleSearch!(
      jsonResponse(
        searchResponseWithExcerpt('stale-range captured interaction')
      )
    );
    await new Promise((resolve) => {
      setTimeout(resolve, 50);
    });
    await element.updateComplete;

    const content = element.shadowRoot?.textContent || '';
    expect(content).to.contain('new-range captured interaction');
    expect(content).to.not.contain('stale-range captured interaction');
    expect((element as any).searchResults.items[0].excerpt).to.equal(
      'new-range captured interaction'
    );
  });

  function refusesHistory(input: RequestInfo | URL): Response | null {
    const url = typeof input === 'string' ? input : input.toString();
    if (!url.startsWith('/api/v1/account/gateway-usage/summary')) return null;
    return jsonResponse(
      {
        detail: {
          code: 'analytics_history_unavailable',
          available_from: '2026-06-18T00:00:00+00:00',
          message: "This period is outside your plan's analytics history.",
        },
      },
      403
    );
  }

  // The paywall modal follows a user action. Landing on a page is not one,
  // whatever range it opens with, so the first load states where the data
  // stops and leaves it there.
  it('does not sell on a first load nobody asked for', async () => {
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      return refusesHistory(input) ?? (await defaultUsageFetch(input));
    });

    const seen: Event[] = [];
    const handler = (event: Event) => seen.push(event);
    window.addEventListener('show-upgrade-modal', handler);

    const element = (await fixture(
      html`<api-usage-view></api-usage-view>`
    )) as ApiUsageView;
    await waitUntil(
      () => (element as any).error !== null,
      'the refused first load never settled',
      { timeout: 3000 }
    );
    await element.updateComplete;
    window.removeEventListener('show-upgrade-modal', handler);

    expect(seen).to.have.length(0);
    expect((element as any).error).to.contain(
      "outside your plan's analytics history"
    );
  });

  // The same account as the banner test: a per-seat plan that is not in the
  // public ladder, with a 365 day window. The row states the window the
  // server sent, and no plan table on this side gets to shorten it.
  it('states the window of a plan the public ladder does not carry', async () => {
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.includes('/billing/nudges')) {
        return jsonResponse({
          nudges: [
            {
              key: 'analytics_window_days',
              ratio: 0.1338,
              used: 48.85,
              limit: 365.0,
              unit: 'days',
              plan_id: 'teams',
              unlocks_at_plan: 'team',
            },
          ],
          analytics_window: { days: 365, unlocks_at_plan: 'team' },
          threshold: 0.5,
          bands: [0.5, 0.8, 1.0],
        });
      }
      return await defaultUsageFetch(input);
    });

    const element = (await fixture(
      html`<api-usage-view></api-usage-view>`
    )) as ApiUsageView;
    await waitUntil(
      () => !(element as any).loading && (element as any).summary !== null,
      'API usage view did not finish loading'
    );
    await waitUntil(
      () => (element as any).historyWindow !== null,
      'the analytics window never landed'
    );
    await element.updateComplete;

    const row = element.shadowRoot?.querySelector('history-cutoff-row');
    expect(row).to.not.equal(null);
    const text = row!.shadowRoot?.textContent ?? '';
    expect(text).to.contain('Data older than 365 days');
    expect(text).to.not.contain('90 days');
    expect(row!.shadowRoot?.querySelector('button')).to.not.equal(null);
  });

  it('offers the upgrade when a person picks a range their plan hides', async () => {
    const element = (await fixture(
      html`<api-usage-view></api-usage-view>`
    )) as ApiUsageView;
    await waitUntil(
      () => !(element as any).loading && (element as any).summary !== null,
      'API usage view did not finish loading'
    );
    await element.updateComplete;

    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      return refusesHistory(input) ?? (await defaultUsageFetch(input));
    });

    const seen: CustomEvent[] = [];
    const handler = (event: Event) => seen.push(event as CustomEvent);
    window.addEventListener('show-upgrade-modal', handler);

    element.shadowRoot?.querySelector('time-range-select')?.dispatchEvent(
      new CustomEvent('range-change', {
        detail: { value: 'last-90' },
        bubbles: true,
        composed: true,
      })
    );
    await waitUntil(
      () => (element as any).error !== null,
      'the refused range never settled',
      { timeout: 3000 }
    );
    await element.updateComplete;
    window.removeEventListener('show-upgrade-modal', handler);

    expect(seen).to.have.length(1);
    expect(seen[0].detail.feature).to.equal('analytics_window_days');
  });

  it('pages sessions on the server and shows the total', async () => {
    const element = (await fixture(
      html`<api-usage-view></api-usage-view>`
    )) as ApiUsageView;
    await waitUntil(
      () => (element as any).sessionPages.loaded,
      'sessions never loaded'
    );
    const sessionUrls = () =>
      fetchStub
        .getCalls()
        .map((call) => String(call.args[0]))
        .filter((url) => url.includes('session_limit='));
    expect(sessionUrls()[0]).to.contain('breakdown=sessions');
    expect(sessionUrls()[0]).to.contain('session_offset=0');
    (element as any).sessionPages.total = 60;
    await (element as any).sessionPages.goTo(2);
    // Five sessions a page (#1585): page three starts at ten.
    expect(sessionUrls().at(-1)).to.contain('session_offset=10');
    expect((element as any).sessionPages.total).to.equal(60);
  });

  it('pages the flow breakdown five at a time', async () => {
    const element = (await fixture(
      html`<api-usage-view></api-usage-view>`
    )) as ApiUsageView;
    const flows = Array.from({ length: 12 }, (_, i) => ({
      flow_id: `flow-${i}`,
      flow_name: `Flow ${i}`,
      request_count: 100 - i,
      estimated_cost: 1,
      token_usage: null,
    }));
    const host = document.createElement('div');
    render((element as any).renderFlowBreakdown(flows), host);
    expect(host.querySelectorAll('.breakdown-row')).to.have.length(5);
    const pager = host.querySelector('table-pagination') as HTMLElement & {
      total: number;
    };
    expect(pager.total).to.equal(12);
    (element as any).flowPage = 2;
    render((element as any).renderFlowBreakdown(flows), host);
    expect(host.querySelectorAll('.breakdown-row')).to.have.length(2);
  });

  it('keeps the secondary sections closed by default (#1585)', async () => {
    const element = (await fixture(
      html`<api-usage-view></api-usage-view>`
    )) as ApiUsageView;
    await waitUntil(
      () => !(element as any).loading && (element as any).summary !== null,
      'API usage view did not finish loading'
    );
    await element.updateComplete;
    const root = element.shadowRoot!;
    for (const name of ['days', 'flows', 'interactions', 'sessions']) {
      const section = root.querySelector(
        `collapsible-section.${name}-section`
      ) as HTMLElement & { open: boolean };
      expect(section, name).to.exist;
      expect(section.open, name).to.equal(false);
    }
    expect(API_USAGE_SESSION_PAGE).to.equal(5);
    expect(API_USAGE_BREAKDOWN_PAGE).to.equal(5);
  });

  it('renders the subaccount rollup below the KPI row (#1696)', async () => {
    const element = (await fixture(
      html`<api-usage-view></api-usage-view>`
    )) as ApiUsageView;
    await waitUntil(
      () => !(element as any).loading && (element as any).summary !== null,
      'API usage view did not finish loading'
    );
    await element.updateComplete;
    const root = element.shadowRoot!;
    const kpis = root.querySelector('[aria-label="Gateway usage totals"]')!;
    const rollup = root.querySelector(
      'capability-extension[name="usage-rollup"]'
    )!;
    expect(kpis).to.exist;
    expect(rollup).to.exist;
    expect(
      kpis.compareDocumentPosition(rollup) & Node.DOCUMENT_POSITION_FOLLOWING
    ).to.not.equal(0);
  });
});

describe('Gateway usage CSV guidance', () => {
  it('keeps refusal lookup with the verified export and separate from captured search', () => {
    const element = document.createElement('api-usage-view') as ApiUsageView;
    const root = document.createElement('div');
    render(element.render(), root);
    expect(
      root
        .querySelector('.toolbar [data-export-usage]')
        ?.hasAttribute('disabled')
    ).to.be.true;
    expect(root.textContent).not.to.include('gateway_request_id');

    element['verified'] = true;
    render(element.render(), root);
    const guide = root.querySelector('.toolbar details.csv-guide')!;
    expect(guide).to.exist;
    expect(guide.textContent!.replace(/\s+/g, ' '))
      .to.include('10,000 account requests')
      .and.include('filters do not apply')
      .and.include('X-Preloop-Gateway-Request-Id')
      .and.include('gateway_request_id')
      .and.include('403')
      .and.include('Blank')
      .and.include('store');
    expect(root.querySelector('.usage-search')?.getAttribute('label')).to.equal(
      'Search captured interactions'
    );
    element['selectedRange'] = 'all';
    render(element.render(), root);
    expect(guide.textContent).to.include('last 30 days for export');
  });
});

describe('Provider policy refusal usage', () => {
  it('names a refusal distinctly from other request errors', () => {
    const element = document.createElement('api-usage-view') as any;
    const item = searchResponseWithExcerpt('Request refused').items[0];
    const container = document.createElement('div');
    render(
      element.renderSearchResult({
        ...item,
        status_code: 400,
        outcome: 'error',
        error_class: 'upstream_policy_refusal',
      }),
      container
    );
    expect(container.querySelector('sl-badge')?.textContent).to.contain(
      'Provider policy refusal'
    );
  });
});
