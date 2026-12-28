import {
  fixture,
  html,
  expect,
  waitUntil,
  aTimeout,
  nextFrame,
} from '@open-wc/testing';
import sinon from 'sinon';

import './flow-execution-view';
import type { FlowExecutionView } from './flow-execution-view';
import {
  containerTerminationNotice,
  hostExecCostLabel,
  liftLogfmtErrorField,
} from './flow-execution-view';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import {
  usePricedExecutions,
  FINISHED_EXECUTION,
  FINISHED_EXECUTION_COST,
  FINISHED_EXECUTION_TOOL_CALLS,
} from './test-finished-execution';

describe('FlowExecutionView', () => {
  usePricedExecutions();
  let fetchStub: sinon.SinonStub;
  /** Held to keep the metadata-only gateway fetch in flight during a test. */
  let gatewayEventsGate: Promise<void> | null;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    gatewayEventsGate = null;

    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();

        if (url.endsWith('/auth/users/me'))
          return new Response(
            JSON.stringify({ permissions: ['view_flows', 'view_cost'] })
          );

        if (
          url.includes('/api/v1/flows/executions/exec-1/gateway-events') &&
          method === 'GET'
        ) {
          if (url.includes('metadata_only=true') && gatewayEventsGate) {
            await gatewayEventsGate;
          }
          return new Response(
            JSON.stringify({
              logs: [
                {
                  execution_id: 'exec-1',
                  timestamp: '2026-03-09T10:01:00Z',
                  type: 'model_gateway_call',
                  payload: {
                    api_usage_id: 'usage-1',
                    model_alias: 'openai/gpt-5',
                    provider_name: 'OpenAI',
                    outcome: 'success',
                    estimated_cost: 0.1,
                    total_tokens: 1234,
                    prompt_tokens: 1000,
                    completion_tokens: 234,
                    duration_ms: 820,
                    status_code: 200,
                    method: 'POST',
                    endpoint: '/v1/responses',
                    endpoint_kind: 'responses',
                    finish_reason: 'stop',
                    upstream_request_id: 'req_123',
                    capture_policy: {
                      content_capture_enabled: true,
                      max_preview_chars: 120,
                      sensitive_fields_redacted: true,
                      content_redacted: false,
                      content_truncated: false,
                      conversation_preview_available: true,
                    },
                    conversation_preview: {
                      messages: [
                        {
                          source: 'request',
                          role: 'user',
                          text: 'Summarize this issue',
                          redacted: false,
                          truncated: false,
                          original_length: 20,
                        },
                        {
                          source: 'response',
                          role: 'assistant',
                          text: 'Done',
                          redacted: false,
                          truncated: false,
                          original_length: 4,
                        },
                      ],
                      metadata: {
                        message_count: 2,
                        request_message_count: 1,
                        response_message_count: 1,
                        has_redacted_content: false,
                        has_truncated_content: false,
                      },
                    },
                    request: { model: 'gpt-5', input: 'Summarize this issue' },
                    response: { id: 'resp_123', output_text: 'Done' },
                  },
                },
              ],
              source: 'database',
            }),
            {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }
          );
        }

        if (
          url.includes('/api/v1/flows/executions/exec-1/logs') &&
          method === 'GET'
        ) {
          return new Response(
            JSON.stringify({
              logs: [],
              source: 'database',
            }),
            {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }
          );
        }

        if (
          url.endsWith('/api/v1/flows/executions/exec-1/metrics') &&
          method === 'GET'
        ) {
          return new Response(
            JSON.stringify({
              tool_calls: 0,
              api_requests: 1,
              token_usage: {
                total_tokens: 1234,
                input_tokens: 1000,
                output_tokens: 234,
              },
              estimated_cost: 0.1,
              has_pricing: true,
            }),
            {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }
          );
        }

        // Every execution page asks what the run delegated (#634). Nothing
        // in this file delegates, so the answer is an empty tree.
        if (url.endsWith('/tree') && method === 'GET') {
          const id = url.split('/').slice(-2)[0];
          return new Response(
            JSON.stringify({
              execution_id: id,
              root_execution_id: id,
              execution: {
                id,
                flow_id: 'flow-1',
                status: 'SUCCEEDED',
                start_time: '2026-03-09T10:00:00Z',
                estimated_cost: 0,
              },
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
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }

        if (
          url.endsWith('/api/v1/flows/executions/exec-1') &&
          method === 'GET'
        ) {
          return new Response(
            JSON.stringify({
              id: 'exec-1',
              flow_id: 'flow-1',
              agent_type: 'codex',
              status: 'COMPLETED',
              start_time: '2026-03-09T10:00:00Z',
              end_time: '2026-03-09T10:02:00Z',
              trigger_event_details: {
                source: 'github',
                type: 'issue_comment',
                // The detail endpoint returns the snapshot, subject included;
                // only the list endpoints project it into its own column.
                _subject: {
                  text: 'preloop/preloop #78 · Pull Request Updated',
                  url: 'https://github.com/preloop/preloop/pull/78',
                },
              },
            }),
            {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }
          );
        }

        // A run the provider refused: one 402 model call, and an execution
        // message that is a logfmt record whose last field is the only part
        // that says what happened.
        if (
          url.includes('/api/v1/flows/executions/exec-failed/gateway-events') &&
          method === 'GET'
        ) {
          return new Response(
            JSON.stringify({
              logs: [
                {
                  execution_id: 'exec-failed',
                  timestamp: '2026-03-09T21:32:43Z',
                  type: 'model_gateway_call',
                  payload: {
                    api_usage_id: 'usage-402',
                    model_alias: 'deepseek/deepseek-v4-pro',
                    provider_name: 'deepseek',
                    outcome: 'error',
                    status_code: 402,
                    duration_ms: 804,
                    method: 'POST',
                    endpoint: '/v1/chat/completions',
                    error_detail: 'Insufficient Balance',
                  },
                },
              ],
              source: 'database',
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }

        if (
          url.includes('/api/v1/flows/executions/exec-failed/logs') &&
          method === 'GET'
        ) {
          return new Response(
            JSON.stringify({ logs: [], source: 'database' }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }

        if (
          url.endsWith('/api/v1/flows/executions/exec-failed/metrics') &&
          method === 'GET'
        ) {
          return new Response(
            JSON.stringify({
              tool_calls: 0,
              api_requests: 1,
              token_usage: {
                total_tokens: 0,
                input_tokens: 0,
                output_tokens: 0,
              },
              estimated_cost: null,
              has_pricing: false,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }

        if (
          url.endsWith('/api/v1/flows/executions/exec-failed') &&
          method === 'GET'
        ) {
          return new Response(
            JSON.stringify({
              id: 'exec-failed',
              flow_id: 'flow-1',
              status: 'FAILED',
              start_time: '2026-03-09T21:32:21Z',
              end_time: '2026-03-09T21:32:52Z',
              failure_category: 'model_transient',
              error_message:
                'timestamp=2026-03-09T21:32:45Z level=error component=agent ' +
                'msg="model call failed" ' +
                'error.error="AI_APICallError: Insufficient Balance"',
              trigger_event_details: {
                source: 'github',
                type: 'issue_comment',
              },
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }

        if (
          url.endsWith('/api/v1/flows/executions/exec-resume') &&
          method === 'GET'
        ) {
          return new Response(
            JSON.stringify({
              id: 'exec-resume',
              flow_id: 'flow-1',
              status: 'FAILED',
              start_time: '2026-03-09T12:00:00Z',
              end_time: '2026-03-09T12:01:00Z',
              estimated_cost: 0.04,
              total_tokens: 400,
              resume_of: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',
              continuation_navigation: {
                original_execution_id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',
                issue_url: 'https://github.com/preloop/preloop/issues/77',
                pr_url: 'https://github.com/preloop/preloop/pull/78',
                follow_ups: [
                  {
                    id: 'exec-resume',
                    status: 'FAILED',
                    start_time: '2026-03-09T12:00:00Z',
                  },
                  {
                    id: 'exec-repair',
                    status: 'SUCCEEDED',
                    start_time: '2026-03-09T13:00:00Z',
                  },
                ],
              },
              resume_totals: { total_tokens: 1400, estimated_cost: 0.14 },
              trigger_subject: 'preloop/preloop #78 · Pull Request Updated',
              trigger_subject_url: 'https://github.com/preloop/preloop/pull/78',
              trigger_event_details: {
                source: 'github',
                type: 'implementation_feedback',
              },
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }

        if (
          url.includes('/api/v1/flows/executions/exec-resume/') &&
          method === 'GET'
        ) {
          return new Response(
            JSON.stringify({
              tool_calls: 0,
              api_requests: 0,
              token_usage: null,
              estimated_cost: 0.04,
              has_pricing: true,
              logs: [],
              source: 'database',
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }

        if (
          url.includes(
            '/api/v1/flows/executions/exec-running/gateway-events'
          ) &&
          method === 'GET'
        ) {
          return new Response(
            JSON.stringify({
              logs: [],
              source: 'database',
            }),
            {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }
          );
        }

        if (
          url.includes('/api/v1/flows/executions/exec-running/logs') &&
          method === 'GET'
        ) {
          return new Response(
            JSON.stringify({
              logs: [],
              source: 'database',
            }),
            {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }
          );
        }

        if (
          url.endsWith('/api/v1/flows/executions/exec-running') &&
          method === 'GET'
        ) {
          return new Response(
            JSON.stringify({
              id: 'exec-running',
              flow_id: 'flow-running',
              status: 'RUNNING',
              start_time: '2026-03-09T10:00:00Z',
              trigger_event_details: {
                source: 'github',
                type: 'issue_comment',
              },
              tool_calls_count: 3,
              mcp_usage_logs: [
                {
                  timestamp: '2026-03-09T10:00:10Z',
                  tool_name: 'search_issues',
                },
                {
                  timestamp: '2026-03-09T10:00:20Z',
                  tool_name: 'get_issue',
                },
              ],
            }),
            {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }
          );
        }

        // The row as the list serves it: the aggregation the page shows,
        // already on the execution record. Nothing else answers for this id,
        // so the strip has only the row to go on, which is the moment the two
        // views used to disagree.
        if (
          url.endsWith(`/api/v1/flows/executions/${FINISHED_EXECUTION.id}`) &&
          method === 'GET'
        ) {
          return new Response(JSON.stringify(FINISHED_EXECUTION), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        if (url.endsWith('/api/v1/flows/flow-1') && method === 'GET') {
          return new Response(
            JSON.stringify({
              id: 'flow-1',
              name: 'Gateway Demo',
              agent_type: 'codex',
              trigger_event_source: 'github',
              trigger_event_type: 'issue_comment',
            }),
            {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }
          );
        }

        if (url.endsWith('/api/v1/flows/flow-running') && method === 'GET') {
          return new Response(
            JSON.stringify({
              id: 'flow-running',
              name: 'Running Flow',
              agent_type: 'codex',
              trigger_event_source: 'github',
              trigger_event_type: 'issue_comment',
            }),
            {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }
          );
        }

        return new Response(
          JSON.stringify({ detail: `Unhandled request: ${method} ${url}` }),
          {
            status: 500,
            headers: { 'Content-Type': 'application/json' },
          }
        );
      }
    );
  });

  afterEach(() => {
    fetchStub.restore();
    localStorage.clear();
    window.history.replaceState({}, '', window.location.pathname);
  });

  /** Text of one cell of the hairline summary strip. */
  const stripValue = (element: FlowExecutionView, testId: string) =>
    (
      element.shadowRoot?.querySelector(`[data-testid="${testId}"]`)
        ?.textContent || ''
    )
      .replace(/\s+/g, ' ')
      .trim();

  const pageText = (element: FlowExecutionView) =>
    (element.shadowRoot?.textContent || '').replace(/\s+/g, ' ');

  async function load(executionId: string) {
    const element = (await fixture(
      html`<flow-execution-view></flow-execution-view>`
    )) as FlowExecutionView;
    element.executionId = executionId;
    await element.updateComplete;
    await waitUntil(
      () =>
        (element as any).execution?.id === executionId &&
        !(element as any).isLoading &&
        // The page paints before its logs land; these tests read them.
        !(element as any).isLoadingLogs,
      `Execution view did not finish loading ${executionId}`
    );
    await element.updateComplete;
    return element;
  }

  it('shows the PR ledger state and assessment with unverified warning tint, then hides it without a PR', async () => {
    const el = await load('exec-1');
    const base = (el as any).execution;
    for (const state of ['open', 'merged', 'closed']) {
      for (const verdict of [
        'covered',
        'partial',
        'unverified',
        'no_criteria',
      ]) {
        (el as any).execution = {
          ...base,
          pull_request: {
            url: 'https://example.com/example/app/pull/10',
            state,
            revision: 'current',
            purpose_verdict: verdict,
          },
        };
        await el.updateComplete;
        expect(stripValue(el, 'pr-state')).to.equal(state);
        const badge = el.shadowRoot!.querySelector(
          '[data-testid="pr-verdict"]'
        )!;
        expect(badge.getAttribute('variant')).to.equal(
          verdict === 'covered'
            ? 'success'
            : verdict === 'no_criteria'
              ? 'neutral'
              : 'warning'
        );
        if (verdict === 'unverified')
          expect(badge.getAttribute('title')).to.include('Evidence gap');
      }
    }
    (el as any).execution = base;
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('[data-testid="strip-pull-request"]'))
      .to.not.exist;
  });

  it('opens the earliest failed tool outside the visible timeline window', async () => {
    const view = await fixture<FlowExecutionView>(
      html`<flow-execution-view></flow-execution-view>`
    );
    view.executionId = 'exec-1';
    await waitUntil(
      () => (view as any).execution?.id === 'exec-1' && !(view as any).isLoading
    );
    (view as any).execution = {
      ...(view as any).execution,
      mcp_usage_logs: Array.from({ length: 1000 }, (_, n) => ({
        id: 'step-' + n,
        tool_name: 'inspect',
        status: n === 1 || n === 70 ? 'failed' : 'success',
        timestamp: new Date(Date.UTC(2026, 2, 9, 10, n)).toISOString(),
      })),
    };
    await view.updateComplete;
    const root = view.shadowRoot!;
    expect(root.querySelector('[data-tool-key="step-1"]')).to.be.null;
    root.querySelector<HTMLButtonElement>('.failure-link')!.click();
    await waitUntil(
      () => root.activeElement?.getAttribute('data-tool-key') === 'step-1'
    );
    expect(root.activeElement!.querySelector('sl-details')!.open).to.be.true;
    expect(location.search).to.contain('tab=timeline');
    expect(root.querySelectorAll('.timeline-row').length).to.be.at.most(60);
    root.querySelector<HTMLElement>('[data-testid="timeline-later"]')!.click();
    await view.updateComplete;
    expect(root.querySelector('[data-tool-key="step-70"]')).to.exist;
    expect(root.querySelectorAll('.timeline-row').length).to.be.at.most(60);
  });

  it('reads a bounded first page and draws only the newest timeline rows (#1586)', async () => {
    const element = (await fixture(
      html`<flow-execution-view></flow-execution-view>`
    )) as FlowExecutionView;
    element.executionId = 'exec-1';
    await waitUntil(
      () =>
        (element as any).execution?.id === 'exec-1' &&
        !(element as any).isLoading,
      'Execution view did not finish loading'
    );

    const urls = fetchStub.getCalls().map((call) => String(call.args[0]));
    const logsRead = urls.find((url) => url.includes('/exec-1/logs'))!;
    expect(logsRead).to.contain('tail=200');
    // Model calls are the gateway-events read; the logs leave them out.
    expect(logsRead).to.contain('exclude_model_calls=true');
    const eventsRead = urls.find((url) => url.includes('/gateway-events'))!;
    expect(eventsRead).to.contain('tail=200');

    // 150 model calls make 150 rows; 60 are drawn, the rest on request.
    (element as any).gatewayEvents = Array.from({ length: 150 }, (_, i) => ({
      id: `call-${i}`,
      execution_id: 'exec-1',
      timestamp: new Date(
        Date.parse('2026-03-09T10:00:00Z') + i * 1000
      ).toISOString(),
      type: 'model_gateway_call',
      payload: { api_usage_id: `usage-${i}`, request_id: `req-${i}` },
    }));
    await element.updateComplete;
    const drawn = () =>
      element.shadowRoot!.querySelectorAll(
        '[data-testid="timeline-stream"] .timeline-row'
      ).length;
    expect(drawn()).to.be.at.most(60);
    const earlier = element.shadowRoot!.querySelector(
      '[data-testid="timeline-earlier-entries"] sl-button'
    ) as HTMLElement;
    expect(earlier, 'show earlier entries').to.exist;
    earlier.click();
    await element.updateComplete;
    expect(drawn()).to.be.greaterThan(100);
  });

  it('prints the billing line once per run of same-billed calls (#1692)', async () => {
    const element = (await fixture(
      html`<flow-execution-view></flow-execution-view>`
    )) as FlowExecutionView;
    element.executionId = 'exec-1';
    await element.updateComplete;
    await waitUntil(
      () =>
        (element as any).execution?.id === 'exec-1' &&
        !(element as any).isLoading,
      'Execution view did not finish loading'
    );

    const billed = {
      billing_path: 'your_key',
      billing_model_name: 'Deepseek',
      billing_model_id: 'model-1',
    };
    (element as any).gatewayEvents = Array.from({ length: 4 }, (_, i) => ({
      id: `billed-${i}`,
      execution_id: 'exec-1',
      timestamp: new Date(
        Date.parse('2026-03-09T10:00:00Z') + i * 1000
      ).toISOString(),
      type: 'model_gateway_call',
      payload: {
        api_usage_id: `usage-b${i}`,
        request_id: `req-b${i}`,
        ...(i === 3 ? { billing_path: 'allowance' } : billed),
      },
    }));
    await element.updateComplete;

    const rows = Array.from(
      element.shadowRoot!.querySelectorAll('preloop-gateway-event')
    ) as Array<HTMLElement & { hideBilling: boolean }>;
    expect(rows.length).to.be.at.least(4);
    const shown = rows.filter((row) => !row.hideBilling);
    // One "your key" line for the three same-billed calls, one for allowance.
    expect(shown.length).to.equal(rows.length - 2);
  });

  it('never prints "Billing path not recorded" in the timeline (#1692)', async () => {
    const element = (await fixture(
      html`<flow-execution-view></flow-execution-view>`
    )) as FlowExecutionView;
    element.executionId = 'exec-1';
    await element.updateComplete;
    await waitUntil(
      () =>
        (element as any).execution?.id === 'exec-1' &&
        !(element as any).isLoading,
      'Execution view did not finish loading'
    );
    (element as any).gatewayEvents = Array.from({ length: 3 }, (_, i) => ({
      id: `unbilled-${i}`,
      execution_id: 'exec-1',
      timestamp: new Date(
        Date.parse('2026-03-09T10:00:00Z') + i * 1000
      ).toISOString(),
      type: 'model_gateway_call',
      payload: { api_usage_id: `usage-u${i}`, request_id: `req-u${i}` },
    }));
    await element.updateComplete;
    const rows = Array.from(
      element.shadowRoot!.querySelectorAll('preloop-gateway-event')
    ) as Array<HTMLElement & { hideBilling: boolean }>;
    expect(rows.length).to.be.at.least(3);
    expect(rows.every((row) => row.hideBilling)).to.equal(true);
  });

  it('puts what the run was about under the flow name (wave 4)', async () => {
    const element = (await fixture(
      html`<flow-execution-view></flow-execution-view>`
    )) as FlowExecutionView;

    element.executionId = 'exec-1';
    await element.updateComplete;
    await waitUntil(
      () =>
        (element as any).execution?.id === 'exec-1' &&
        !(element as any).isLoading,
      'Execution view did not finish loading'
    );
    await element.updateComplete;

    // The title is the flow name, shared by every run of it; the subject is
    // what this run was about, so it sits under the title and links out.
    const line = element.shadowRoot!.querySelector('.execution-subject-line')!;
    const link = line.querySelector('a')!;
    expect(link.textContent).to.contain(
      'preloop/preloop #78 · Pull Request Updated'
    );
    expect(link.getAttribute('href')).to.equal(
      'https://github.com/preloop/preloop/pull/78'
    );
    expect(link.getAttribute('target')).to.equal('_blank');
    expect(link.getAttribute('rel')).to.equal('noopener noreferrer');
  });

  it('labels continuations and links the original, follow-ups, issue and PR', async () => {
    const element = await load('exec-resume');
    const line = element.shadowRoot!.querySelector(
      '[data-testid="resume-line"]'
    ) as HTMLElement;
    expect(line, 'resume line').to.exist;
    expect(line.textContent).to.contain('Continuation of original execution');
    expect(line.textContent).to.contain('1.4K');
    expect(line.textContent).to.contain('$0.14');
    const link = line.querySelector(
      '[data-testid="resume-of-link"]'
    ) as HTMLAnchorElement;
    expect(link.getAttribute('href')).to.equal(
      '/console/flows/executions/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
    );
    const navigation = element.shadowRoot!.querySelector(
      '[data-testid="continuation-navigation"]'
    )!;
    expect(navigation.textContent?.replace(/\s+/g, ' ')).to.contain(
      'Continuation 1 (this execution)'
    );
    expect(navigation.querySelector('a')!.getAttribute('href')).to.equal(
      '/console/flows/executions/exec-repair'
    );
    const links = Array.from(navigation.querySelectorAll('sl-button'));
    expect(links.map((button) => button.getAttribute('href'))).to.deep.equal([
      'https://github.com/preloop/preloop/issues/77',
      'https://github.com/preloop/preloop/pull/78',
    ]);
  });

  it('shows each published repository and branch without changing follow-up', async () => {
    const element = await load('exec-1');
    (element as any).execution = {
      ...(element as any).execution,
      result: {
        pr_url: 'https://gitlab.example.com/team/lib/-/merge_requests/1',
        pr_source_branch: 'feature/change',
        published_prs: [
          {
            url: 'https://gitlab.example.com/team/lib/-/merge_requests/1',
            branch: 'feature/change',
            provider: 'gitlab',
          },
          {
            url: 'https://gitlab.example.com/team/app/-/merge_requests/2',
            branch: 'feature/change',
            provider: 'gitlab',
          },
          { url: 'javascript:alert(1)', branch: 'unsafe' },
          { url: 'http://', branch: 'invalid' },
        ],
        published_prs_truncated: true,
      },
    };
    await element.updateComplete;
    const list = element.shadowRoot!.querySelector(
      '[data-testid="published-prs"]'
    )!;
    expect(
      Array.from(list.querySelectorAll('a')).map((a) => a.getAttribute('href'))
    ).to.deep.equal([
      'https://gitlab.example.com/team/lib/-/merge_requests/1',
      'https://gitlab.example.com/team/app/-/merge_requests/2',
    ]);
    expect(list.textContent).to.contain('team/lib');
    expect(list.textContent).to.contain('team/app');
    expect(list.textContent).to.contain('feature/change');
    expect(list.textContent).to.contain('Additional published pull requests');
  });

  it('links follow-ups from the original execution', async () => {
    const element = await load('exec-resume');
    (element as any).execution = {
      ...(element as any).execution,
      id: 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa',
      resume_of: null,
    };
    await element.updateComplete;
    const navigation = element.shadowRoot!.querySelector(
      '[data-testid="continuation-navigation"]'
    )!;
    expect(
      Array.from(navigation.querySelectorAll('a')).map((link) =>
        link.getAttribute('href')
      )
    ).to.deep.equal([
      '/console/flows/executions/exec-resume',
      '/console/flows/executions/exec-repair',
    ]);
    expect(element.shadowRoot!.querySelector('[data-testid="resume-of-link"]'))
      .not.to.exist;
  });

  it('renders execution-scoped gateway events with payload details', async () => {
    const element = (await fixture(
      html`<flow-execution-view></flow-execution-view>`
    )) as FlowExecutionView;

    element.executionId = 'exec-1';
    await element.updateComplete;

    await waitUntil(
      () =>
        (element as any).execution?.id === 'exec-1' &&
        !(element as any).isLoading,
      'Execution view did not finish loading'
    );

    // Wave 7: the Timeline is the default tab and merges gateway requests,
    // so the events load with the page instead of on a tab click.
    await waitUntil(
      () => (element as any).gatewayEvents?.length === 1,
      'Gateway events did not load'
    );
    await element.updateComplete;

    const gatewayEvents = Array.from(
      element.shadowRoot?.querySelectorAll('preloop-gateway-event') || []
    );
    const gatewayContent = gatewayEvents
      .map((el) => el.shadowRoot?.textContent || '')
      .join(' ');

    const content = (
      (element.shadowRoot?.textContent || '') +
      ' ' +
      gatewayContent
    ).replace(/\s+/g, ' ');

    // The events now sit in the Timeline stream rather than under a tab of
    // their own, so the page no longer names them.
    expect(content).to.not.contain('Gateway Events');
    expect(content).to.contain('openai/gpt-5');
    expect(content).to.contain('OpenAI');
    expect(content).to.contain('Success');
    expect(content).to.contain('$0.10');
    // The summary is compact; the exact split stays in the detail below it.
    expect(content).to.contain('1.2K tokens');
    expect(content).to.contain('1,000');
    expect(content).to.contain('Capture Policy');
    expect(content).to.contain('Conversation Preview');
    expect(content).to.contain('Preview captured');
    expect(content).to.contain('Request User');
    expect(content).to.contain('Response Assistant');
    expect(content).to.contain('120 chars');
    expect(content).to.contain('"upstream_request_id": "req_123"');

    const gatewayEventsCalls = fetchStub
      .getCalls()
      .filter((call) =>
        String(call.args[0]).includes(
          '/api/v1/flows/executions/exec-1/gateway-events'
        )
      );
    expect(gatewayEventsCalls.length).to.equal(1);
  });

  it('updates execution metrics from live gateway events', async () => {
    const element = (await fixture(
      html`<flow-execution-view></flow-execution-view>`
    )) as FlowExecutionView;

    element.executionId = 'exec-1';
    await element.updateComplete;
    await waitUntil(
      () =>
        (element as any).execution?.id === 'exec-1' &&
        !(element as any).isLoading,
      'Execution view did not finish loading'
    );

    await waitUntil(
      () => (element as any).gatewayEvents?.length === 1,
      'Gateway events did not load'
    );

    (element as any).handleWebSocketMessage({
      execution_id: 'exec-1',
      timestamp: '2026-03-09T10:03:00Z',
      type: 'model_gateway_call',
      payload: {
        api_usage_id: 'usage-live-1',
        total_tokens: 4321,
        estimated_cost: 0.245,
        prompt_tokens: 4000,
        completion_tokens: 321,
        outcome: 'success',
      },
    });

    await element.updateComplete;

    expect((element as any).gatewayEvents).to.have.length(2);
    expect((element as any).totalTokens).to.equal(5555);
    expect((element as any).budgetUsed).to.equal(0.345);
    expect((element as any).hasPricing).to.equal(true);
  });

  it('hydrates tool call metrics from the execution record on reload', async () => {
    const element = (await fixture(
      html`<flow-execution-view></flow-execution-view>`
    )) as FlowExecutionView;

    element.executionId = 'exec-running';
    await element.updateComplete;

    await waitUntil(
      () =>
        (element as any).execution?.id === 'exec-running' &&
        !(element as any).isLoading &&
        // The mcp_call entries are synthesized after the logs land, which
        // is after first paint.
        !(element as any).isLoadingLogs,
      'Running execution view did not finish loading'
    );
    await element.updateComplete;

    expect((element as any).toolCalls).to.equal(3);
    expect(
      (element as any).logs.some((log: any) => log.type === 'mcp_call')
    ).to.equal(true);
    const content = (element.shadowRoot?.textContent || '').replace(
      /\s+/g,
      ' '
    );
    // Wave 7: tool calls are entries in the Timeline, not a boxed card, and
    // the strip counts them.
    expect(content).to.not.contain('Tool Activity');
    expect(content).to.contain('search_issues');
    expect(content).to.contain('get_issue');
    expect(stripValue(element, 'strip-tools')).to.equal('3');
  });

  it('states the tool calls and cost the executions list prints', async () => {
    // The other half of this pair lives in flow-executions-view.test.ts, over
    // the same fixture: one run, one pair of numbers. The row now carries the
    // aggregation the page shows, so the strip lands on exactly what the
    // table printed even before /metrics answers (here it never does).
    const element = await load(FINISHED_EXECUTION.id);

    expect((element as any).toolCalls).to.equal(FINISHED_EXECUTION_TOOL_CALLS);
    // Additional timeline sightings must not inflate the settled rollup.
    (element as any).toolCalls = FINISHED_EXECUTION_TOOL_CALLS * 2;
    await element.updateComplete;
    expect((element as any).budgetUsed).to.equal(FINISHED_EXECUTION_COST);
    expect(stripValue(element, 'strip-tools')).to.contain(
      String(FINISHED_EXECUTION_TOOL_CALLS)
    );
    expect(stripValue(element, 'strip-cost')).to.contain(
      `$${FINISHED_EXECUTION_COST.toFixed(2)}`
    );
  });

  it('does not claim pricing when a stored cost is a placeholder zero', async () => {
    // Customer-reported: OpenRouter-routed flows metered 28M tokens but the
    // model was unpriceable, so estimated_cost persisted as 0 and the UI
    // announced "$0.00" for real spend. A zero cost with tokens spent must
    // fall back to the token display instead.
    const element = await fixture<FlowExecutionView>(
      html`<flow-execution-view></flow-execution-view>`
    );
    (element as any).execution = {
      id: 'exec-unpriced',
      total_tokens: 28553143,
      estimated_cost: 0,
      tool_calls_count: 3,
      mcp_usage_logs: [],
    };
    (element as any).gatewayEvents = [];

    (element as any).hydrateMetricsFromExecution();

    expect((element as any).hasPricing).to.equal(false);
    expect((element as any).totalTokens).to.equal(28553143);
  });

  it('treats a null cost with tokens as unpriced, not free', async () => {
    const element = await fixture<FlowExecutionView>(
      html`<flow-execution-view></flow-execution-view>`
    );
    (element as any).execution = {
      id: 'exec-null-cost',
      total_tokens: 1000,
      estimated_cost: null,
      tool_calls_count: 0,
      mcp_usage_logs: [],
    };
    (element as any).gatewayEvents = [];

    (element as any).hydrateMetricsFromExecution();

    expect((element as any).hasPricing).to.equal(false);
  });

  describe('summary strip duration', () => {
    const timingSubtext = (element: FlowExecutionView) =>
      stripValue(element, 'strip-duration');

    it('shows the finished duration for a completed execution', async () => {
      const element = await load('exec-1');

      expect(timingSubtext(element)).to.equal('2m 0s');
    });

    it('shows a live elapsed duration for a running execution', async () => {
      const element = await load('exec-running');

      expect(timingSubtext(element)).to.match(/^Running · /);
    });

    it('ticks the elapsed duration while the execution runs', async () => {
      const clock = sinon.useFakeTimers({
        now: new Date('2026-03-09T10:00:10Z'),
        toFake: ['setInterval', 'clearInterval', 'Date'],
      });

      try {
        const element = await load('exec-running');
        expect(timingSubtext(element)).to.equal('Running · 10s');

        clock.tick(2000);
        await element.updateComplete;

        expect(timingSubtext(element)).to.equal('Running · 12s');
      } finally {
        clock.restore();
      }
    });

    for (const following of [false, true]) {
      it(`does not restart a detached ticker while following=${following}`, async () => {
        const element = await load('exec-running');
        const view = element as any;
        view.wsConnected = true;
        if (!following) view.logFollow.pause();
        view.requestUpdate();
        element.remove();
        await element.updateComplete;
        const stoppedAt = view.durationNow;
        expect(view.durationTickIntervalId).to.equal(undefined);
        await aTimeout(1100);
        expect(view.durationNow).to.equal(stoppedAt);
      });
    }

    it('owns exactly one ticker after reattachment and stops on completion', async () => {
      const element = await load('exec-running');
      const view = element as any;
      const parent = element.parentElement!;
      element.remove();
      await element.updateComplete;
      parent.append(element);
      // A detached view drops the previous membership's run and reads it again.
      await waitUntil(() => view.execution?.id === 'exec-running');
      await element.updateComplete;
      const interval = view.durationTickIntervalId;
      expect(interval).to.be.a('number');
      view.requestUpdate();
      await element.updateComplete;
      expect(view.durationTickIntervalId).to.equal(interval);
      view.execution = { ...view.execution, status: 'COMPLETED' };
      await element.updateComplete;
      expect(view.durationTickIntervalId).to.equal(undefined);
    });

    it('stops the previous ticker as soon as in-place navigation starts', async () => {
      const element = await load('exec-running');
      const view = element as any;
      element.executionId = 'exec-1';
      await element.updateComplete;
      expect(view.durationTickIntervalId).to.equal(undefined);
      await waitUntil(() => view.execution?.id === 'exec-1');
      await element.updateComplete;
      expect(view.durationTickIntervalId).to.equal(undefined);
    });

    it('clears the tick interval when disconnected', async () => {
      const element = await load('exec-running');
      const intervalId = (element as any).durationTickIntervalId;
      expect(intervalId).to.be.a('number');

      const clearSpy = sinon.spy(window, 'clearInterval');
      try {
        element.remove();
        await element.updateComplete;

        expect(clearSpy.calledWith(intervalId)).to.equal(true);
        expect((element as any).durationTickIntervalId).to.equal(undefined);
      } finally {
        clearSpy.restore();
      }
    });
  });

  describe('host execution metering', () => {
    // Booleans, not the node: a failing chai comparison against a live
    // element makes the runner serialize it and time out.
    const hasHostSessionsPanel = (element: FlowExecutionView) =>
      element.shadowRoot!.querySelector('[data-testid="host-sessions"]') !==
      null;
    const withResult = async (result: Record<string, unknown>) => {
      const element = await load('exec-1');
      (element as any).execution = {
        ...(element as any).execution,
        result,
      };
      element.requestUpdate();
      await element.updateComplete;
      return element;
    };

    it('says a Copilot host run is not gateway metered', async () => {
      const element = await withResult({
        status: 'success',
        harness: 'copilot_cli',
        gateway_metered: false,
        premium_requests: 2,
      });
      expect(stripValue(element, 'strip-cost')).to.equal(
        '2 premium requests, not metered by the gateway'
      );
      const badge = element.shadowRoot!.querySelector(
        '[data-testid="strip-not-metered"]'
      )!;
      expect(badge.getAttribute('title')).to.contain('GitHub Copilot seat');
      expect(badge.getAttribute('title')).to.contain('2 premium requests');
    });

    it('says not metered when Copilot reported no premium count', async () => {
      const element = await withResult({
        status: 'success',
        harness: 'copilot_cli',
        gateway_metered: false,
      });
      expect(stripValue(element, 'strip-cost')).to.equal('Not gateway metered');
      expect(hostExecCostLabel({ premium_requests: 1 })).to.equal(
        '1 premium request, not metered by the gateway'
      );
      expect(hostExecCostLabel({ premium_requests: -1 }, 4)).to.equal(
        '4 premium requests, not metered by the gateway'
      );
    });

    it('lists hook sessions linked to a host run', async () => {
      const element = await withResult({
        status: 'success',
        harness: 'copilot_cli',
        gateway_metered: false,
      });
      (element as any).hostSessions = {
        execution_id: 'exec-1',
        event_count: 3,
        premium_requests: 5,
        gateway_metered: false,
        sessions: [
          {
            conversation_id: '0f8fad5b-d9cb-469f-a165-70867728950e',
            source: 'copilot_cli',
            runtime_session_id: null,
            event_count: 3,
            event_types: { session_start: 1, usage: 2 },
            first_event_at: null,
            last_event_at: null,
            models: ['claude-sonnet-4.5'],
          },
        ],
      };
      element.requestUpdate();
      await element.updateComplete;
      expect(stripValue(element, 'strip-cost')).to.equal(
        '5 premium requests, not metered by the gateway'
      );
      const panel = stripValue(element, 'host-sessions');
      expect(panel).to.contain('Host CLI sessions');
      expect(panel).to.contain('3 hook events');
      expect(panel).to.contain('claude-sonnet-4.5');
    });

    it('drops the previous host sessions when the view moves to another execution', async () => {
      const element = await withResult({
        status: 'success',
        harness: 'copilot_cli',
        gateway_metered: false,
      });
      (element as any).hostSessions = {
        execution_id: 'exec-1',
        event_count: 1,
        premium_requests: 7,
        gateway_metered: false,
        sessions: [
          {
            conversation_id: '0f8fad5b-d9cb-469f-a165-70867728950e',
            source: 'copilot_cli',
            runtime_session_id: null,
            event_count: 1,
            event_types: { usage: 1 },
            first_event_at: null,
            last_event_at: null,
            models: [],
          },
        ],
      };
      element.requestUpdate();
      await element.updateComplete;
      expect(hasHostSessionsPanel(element)).to.equal(true);

      element.executionId = 'exec-running';
      await element.updateComplete;
      await waitUntil(
        () =>
          (element as any).execution?.id === 'exec-running' &&
          !(element as any).isLoading,
        'Execution view did not move to exec-running'
      );
      await element.updateComplete;

      expect((element as any).hostSessions === null).to.equal(true);
      expect(hasHostSessionsPanel(element)).to.equal(false);
      expect(pageText(element)).to.not.contain('7 premium requests');
    });

    it('never renders host sessions that belong to another execution', async () => {
      const element = await withResult({
        status: 'success',
        harness: 'cursor_cli',
        gateway_metered: false,
      });
      (element as any).hostSessions = {
        execution_id: 'exec-other',
        event_count: 1,
        premium_requests: 3,
        gateway_metered: false,
        sessions: [
          {
            conversation_id: 'c2',
            source: 'cursor',
            runtime_session_id: null,
            event_count: 1,
            event_types: { usage: 1 },
            first_event_at: null,
            last_event_at: null,
            models: [],
          },
        ],
      };
      element.requestUpdate();
      await element.updateComplete;
      expect(hasHostSessionsPanel(element)).to.equal(false);
      expect(stripValue(element, 'strip-cost')).to.equal('Not gateway metered');
    });

    it('fetches host sessions only for Copilot and Cursor flows', async () => {
      const element = await load('exec-1');
      expect(
        fetchStub
          .getCalls()
          .some((call) => String(call.args[0]).includes('/host-sessions'))
      ).to.equal(false);
      expect(
        element.shadowRoot!.querySelector('[data-testid="host-sessions"]')
      ).to.equal(null);
    });

    it('ignores the marker on container results', async () => {
      const element = await withResult({
        status: 'success',
        harness: 'codex',
        gateway_metered: false,
      });
      expect(
        element.shadowRoot!.querySelector('[data-testid="strip-not-metered"]')
      ).to.equal(null);
    });
  });

  describe('wave 7 execution page', () => {
    it('uses the recorded harness and leaves legacy runs unknown after a flow edit', async () => {
      const element = await load('exec-1');
      (element as any).flow = {
        ...(element as any).flow,
        agent_type: 'opencode',
      };
      await element.updateComplete;
      expect(stripValue(element, 'strip-agent')).to.equal('Codex CLI');
      (element as any).execution = {
        ...(element as any).execution,
        agent_type: null,
      };
      await element.updateComplete;
      expect(stripValue(element, 'strip-agent')).to.equal('-');
    });

    it('replaces the five stat cards with one hairline summary strip', async () => {
      const element = await load('exec-1');

      // The cards are gone.
      expect(element.shadowRoot!.querySelectorAll('sl-card').length).to.equal(
        0
      );

      const strip = element.shadowRoot!.querySelector(
        '[data-testid="summary-strip"]'
      )!;
      expect(strip).to.exist;
      const labels = Array.from(strip.querySelectorAll('.strip-label')).map(
        (label) => (label.textContent || '').trim()
      );
      expect(labels).to.eql([
        'Started',
        'Duration',
        'Ran on',
        'Model',
        'Tokens',
        '$ est.',
        'Tool calls',
        'Agent',
        'Session',
        'Execution',
      ]);

      // Nothing the cards carried was dropped: the timing, the cost, the
      // agent and the execution id all have a place in the row.
      expect(stripValue(element, 'strip-duration')).to.equal('2m 0s');
      // Tokens lead the money in the strip, split in and out, exact in the
      // title.
      expect(labels.indexOf('Tokens')).to.be.lessThan(labels.indexOf('$ est.'));
      const figures = element.shadowRoot!.querySelector(
        '[data-testid="strip-token-figures"]'
      ) as HTMLElement & { usage: Record<string, number> };
      expect(figures).to.exist;
      expect(figures.usage.input_tokens).to.equal(1000);
      expect(figures.usage.output_tokens).to.equal(234);
      const figuresText = (figures.shadowRoot?.textContent || '').replace(
        /\s+/g,
        ' '
      );
      expect(figuresText).to.contain('1K in');
      expect(figuresText).to.contain('234 out');
      expect(
        element
          .shadowRoot!.querySelector('[data-testid="strip-tokens"]')
          ?.getAttribute('title')
      ).to.contain('1,000 input tokens');
      expect(stripValue(element, 'strip-cost')).to.equal('$0.10');
      expect(pageText(element)).to.contain('Codex CLI');
      expect(
        strip.querySelector('sl-copy-button')?.getAttribute('value')
      ).to.equal('exec-1');
    });

    it('adds a Failure item to the strip only when the run has a category', async () => {
      const element = await load('exec-1');
      const labelsOf = () =>
        Array.from(
          element
            .shadowRoot!.querySelector('[data-testid="summary-strip"]')!
            .querySelectorAll('.strip-label')
        ).map((label) => (label.textContent || '').trim());

      // A run with no category: the strip is the row it always was.
      expect(labelsOf()).to.not.contain('Failure');

      (element as any).execution = {
        ...(element as any).execution,
        status: 'FAILED',
        failure_category: 'model_quota',
      };
      await element.updateComplete;

      expect(labelsOf()).to.contain('Failure');
      const chip = element.shadowRoot!.querySelector(
        '[data-testid="strip-failure-category"] sl-badge'
      )!;
      expect(chip.textContent!.trim()).to.equal('Model quota');
      expect(chip.getAttribute('variant')).to.equal('neutral');
      expect(chip.closest('sl-tooltip')!.getAttribute('content')).to.contain(
        'quota'
      );
    });

    it('names an explicitly recorded hosted executor', async () => {
      const element = await load('exec-1');
      (element as any).execution = {
        ...(element as any).execution,
        runner: { kind: 'hosted', name: 'Preloop hosted' },
      };
      await element.updateComplete;

      expect(stripValue(element, 'strip-runner')).to.contain('Preloop hosted');
      const badge = element.shadowRoot!.querySelector(
        '[data-testid="strip-runner"] [data-testid="runner-kind-badge"]'
      )!;
      expect(badge.textContent!.trim()).to.equal('Hosted');
      expect(badge.getAttribute('data-runner-kind')).to.equal('hosted');
      expect(
        element.shadowRoot!.querySelector(
          '[data-testid="strip-runner"] a[href="/console/settings/runners"]'
        )
      ).to.equal(null);
    });

    it('names a private runner, its pool, and links to Runners', async () => {
      const element = await load('exec-1');
      (element as any).execution = {
        ...(element as any).execution,
        runner: {
          kind: 'private',
          id: '11111111-1111-1111-1111-111111111111',
          name: 'Office Mac',
          pool: 'gpu',
        },
      };
      await element.updateComplete;

      expect(stripValue(element, 'strip-runner')).to.contain('Office Mac');
      expect(stripValue(element, 'strip-runner')).to.contain('gpu');
      const badge = element.shadowRoot!.querySelector(
        '[data-testid="strip-runner"] [data-testid="runner-kind-badge"]'
      )!;
      expect(badge.textContent!.trim()).to.equal('Private');
      expect(badge.getAttribute('data-runner-kind')).to.equal('private');
      const link = element.shadowRoot!.querySelector(
        '[data-testid="strip-runner"] a[href="/console/settings/runners"]'
      );
      expect(link).to.exist;
      expect(link!.textContent!.trim()).to.equal('Office Mac');
    });

    it('names the model that served the run in the strip', async () => {
      const element = await load('exec-1');

      // exec-1 predates the projection, so the page falls back to counting
      // the gateway events it already loaded.
      expect(stripValue(element, 'strip-model')).to.contain('openai/gpt-5');
      expect(stripValue(element, 'strip-model')).to.contain('OpenAI');
    });

    it('prefers the API model projection over the gateway events', async () => {
      const element = await load('exec-1');
      (element as any).execution = {
        ...(element as any).execution,
        model_alias: 'deepseek/deepseek-v4-pro',
        provider_name: 'DeepSeek',
        models_used: [
          {
            model_alias: 'deepseek/deepseek-v4-pro',
            provider_name: 'DeepSeek',
            request_count: 9,
          },
          {
            model_alias: 'openai/gpt-5',
            provider_name: 'OpenAI',
            request_count: 2,
          },
        ],
      };
      await element.updateComplete;

      const model = stripValue(element, 'strip-model');
      expect(model).to.contain('deepseek/deepseek-v4-pro');
      expect(model).to.contain('DeepSeek');
      expect(model).to.contain('+1');
    });

    it('shows the status as a soft chip with a live dot while running', async () => {
      const finished = await load('exec-1');
      const finishedChip = finished.shadowRoot!.querySelector(
        '.status-pill sl-badge'
      )!;
      expect(finishedChip.textContent!.trim()).to.equal('Completed');
      expect(finishedChip.classList.contains('solid')).to.equal(false);
      expect(finished.shadowRoot!.querySelector('.status-dot')).to.equal(null);

      const running = await load('exec-running');
      expect(
        running
          .shadowRoot!.querySelector('.status-pill sl-badge')!
          .textContent!.trim()
      ).to.equal('Running');
      expect(running.shadowRoot!.querySelector('.status-dot')).to.exist;
    });

    it('hides the Report tab when the run has no evidence pack', async () => {
      const element = await load('exec-1');
      await element.updateComplete;
      expect(
        element.shadowRoot!.querySelector('[data-testid="report-tab"]')
      ).to.equal(null);
      expect(
        element.shadowRoot!.querySelector('[data-testid="strip-verdict"]')
      ).to.equal(null);
    });

    it('links a verdict and findings count to the Report tab', async () => {
      const element = await load('exec-1');
      await waitUntil(() =>
        fetchStub
          .getCalls()
          .some((call) => String(call.args[0]).includes('/evidence-status'))
      );
      await new Promise((resolve) => setTimeout(resolve, 50));
      await element.updateComplete;
      (element as any).evidenceStatus = {
        status: 'available',
        sha256: 'abc123',
        integrity: 'not_checked',
        integrity_note: 'Availability only.',
        legal_hold: false,
        object_lock: false,
      };
      (element as any).execution = {
        ...(element as any).execution,
        result: {
          verdict: 'pass_with_findings',
          findings_summary: {
            counts_by_severity: { medium: 1, low: 9, high: 0 },
          },
        },
      };
      await element.updateComplete;
      expect(element.shadowRoot!.querySelector('[data-testid="report-tab"]')).to
        .exist;
      const findings = element.shadowRoot!.querySelector(
        '[data-testid="strip-findings"]'
      ) as HTMLButtonElement;
      expect(findings.textContent!.replace(/\s+/g, ' ').trim()).to.equal(
        '10 findings: 1 medium, 9 low'
      );
      findings.click();
      await element.updateComplete;
      expect((element as any).activeTab).to.equal('report');
    });

    it('offers the five tabs with Timeline first', async () => {
      const element = await load('exec-1');

      const tabs = Array.from(
        element.shadowRoot!.querySelectorAll('sl-tab')
      ).map((tab) => (tab.textContent || '').trim());
      expect(tabs).to.eql([
        'Timeline',
        'Output',
        'Transcript',
        'Logs',
        'Input',
      ]);
      expect((element as any).activeTab).to.equal('timeline');
    });

    it('opens the tab named in the URL and remembers the last one', async () => {
      window.history.replaceState(
        {},
        '',
        `${window.location.pathname}?tab=logs`
      );

      const element = await load('exec-1');
      expect((element as any).activeTab).to.equal('logs');

      // Switching tabs writes both the URL and the remembered choice, so a
      // reload and a shared link both land where the operator was.
      (element as any).handleTabShow(
        new CustomEvent('sl-tab-show', { detail: { name: 'output' } })
      );
      await element.updateComplete;

      expect(new URLSearchParams(window.location.search).get('tab')).to.equal(
        'output'
      );
      expect(localStorage.getItem('preloop.execution-view.tab')).to.equal(
        'output'
      );

      window.history.replaceState({}, '', window.location.pathname);
      const reopened = await load('exec-1');
      expect((reopened as any).activeTab).to.equal('output');
    });

    it('merges gateway calls, tool calls and status changes into one stream', async () => {
      const element = await load('exec-running');

      const rows = Array.from(
        element.shadowRoot!.querySelectorAll('.timeline-stream .timeline-row')
      );
      const text = rows.map((row) => (row.textContent || '').trim());
      expect(text[0]).to.contain('Run started');
      expect(text.join(' ')).to.contain('search_issues');
      expect(text.join(' ')).to.contain('get_issue');

      // A tool call is one entry, not a tool row plus a log line repeating it.
      expect(
        element.shadowRoot!.querySelectorAll('.log-group-toggle').length
      ).to.equal(0);
    });

    it('folds consecutive log lines into an expandable group', async () => {
      const element = await load('exec-running');
      (element as any).logs = [
        {
          execution_id: 'exec-running',
          timestamp: '2026-03-09T10:00:30Z',
          type: 'agent_log_line',
          payload: { content: 'cloning repository' },
        },
        {
          execution_id: 'exec-running',
          timestamp: '2026-03-09T10:00:31Z',
          type: 'agent_log_line',
          payload: { content: 'installing dependencies' },
        },
      ];
      await element.updateComplete;

      const toggle = element.shadowRoot!.querySelector(
        '.log-group-toggle'
      ) as HTMLButtonElement;
      expect(toggle.textContent!.replace(/\s+/g, ' ')).to.contain(
        '2 log lines'
      );
      expect(element.shadowRoot!.querySelector('.log-group-lines')).to.equal(
        null
      );

      toggle.click();
      await element.updateComplete;

      const lines = element.shadowRoot!.querySelector('.log-group-lines')!;
      expect(lines.textContent).to.contain('cloning repository');
      expect(lines.textContent).to.contain('installing dependencies');
    });

    it('pauses and resumes following the live stream', async () => {
      const element = await load('exec-running');

      const follow = element.shadowRoot!.querySelector(
        '[data-testid="follow-live"]'
      ) as HTMLElement;
      expect(follow.textContent!.trim()).to.equal('Following live');
      expect((element as any).timelineFollow.following).to.equal(true);

      follow.click();
      await element.updateComplete;

      expect((element as any).timelineFollow.following).to.equal(false);
      expect(
        element
          .shadowRoot!.querySelector('[data-testid="follow-live"]')!
          .textContent!.trim()
      ).to.equal('Paused');

      (element.shadowRoot!.querySelector(
        '[data-testid="follow-live"]'
      ) as HTMLElement)!.click();
      await element.updateComplete;

      expect((element as any).timelineFollow.following).to.equal(true);
    });

    it('scrolls the stream inside itself only while the run is live', async () => {
      const running = await load('exec-running');
      expect(
        running
          .shadowRoot!.querySelector('[data-testid="timeline-stream"]')!
          .classList.contains('is-live')
      ).to.equal(true);

      const finished = await load('exec-1');
      expect(
        finished
          .shadowRoot!.querySelector('[data-testid="timeline-stream"]')!
          .classList.contains('is-live')
      ).to.equal(false);
      expect(
        finished.shadowRoot!.querySelector('[data-testid="follow-live"]')
      ).to.equal(null);
    });

    it('offers a jump back to the newest entry after scrolling away', async () => {
      const element = await load('exec-running');
      expect(
        element.shadowRoot!.querySelector('[data-testid="jump-latest"]')
      ).to.equal(null);

      const stream = element.shadowRoot!.querySelector<HTMLElement>(
        '[data-testid="timeline-stream"]'
      )!;
      stream.style.height = '24px';
      stream.style.minHeight = '0';
      await waitUntil(() => stream.scrollTop > 0, 'the stream was not pinned');
      stream.dispatchEvent(new WheelEvent('wheel', { deltaY: -40 }));
      stream.scrollTop = 0;
      await nextFrame();
      await element.updateComplete;

      expect((element as any).timelineFollow.following).to.equal(false);
      const jump = element.shadowRoot!.querySelector(
        '[data-testid="jump-latest"]'
      ) as HTMLElement;
      expect(jump).to.exist;

      jump.click();
      await element.updateComplete;
      expect((element as any).timelineFollow.following).to.equal(true);
    });

    describe('following a live run', () => {
      const deliver = (element: any, count: number, from: number, text = '') =>
        Array.from({ length: count }, (_, i) =>
          element.handleWebSocketMessage({
            execution_id: 'exec-running',
            timestamp: new Date(
              Date.UTC(2026, 0, 1) + (from + i) * 1000
            ).toISOString(),
            type: 'agent_log_line',
            payload: { line: `line ${from + i} ${text}` },
          })
        );
      const box = (element: Element, name: string) =>
        element.shadowRoot!.querySelector<HTMLElement>(name)!;
      const gap = (node: HTMLElement) =>
        node.scrollHeight - node.scrollTop - node.clientHeight;
      const show = async (element: any, tab: string) => {
        await element.shadowRoot.querySelector('.execution-tabs')!
          .updateComplete;
        element.shadowRoot.querySelector('.execution-tabs')!.show(tab);
        await waitUntil(
          () => box(element, `sl-tab-panel[name="${tab}"]`).clientHeight > 0
        );
        await nextFrame();
      };
      const label = (element: Element, id: string) =>
        box(element, `[data-testid="${id}"]`).textContent!.trim();

      it('keeps the log at its end when a chunk lands before our scroll event', async () => {
        const element = (await load('exec-running')) as any;
        await show(element, 'logs');
        deliver(element, 200, 0);
        element.flushLogBuffer(1000);
        await element.updateComplete;
        const log = box(element, '.log-container');
        await waitUntil(() => gap(log) <= 1);
        // Our own scroll is done, its event is still queued, and the box
        // grows by hundreds of long lines in the same frame.
        log.scrollTop = log.scrollHeight - 1;
        log.scrollTop = log.scrollHeight;
        deliver(element, 300, 200, 'wrapped '.repeat(60));
        element.flushLogBuffer(1000);
        await element.updateComplete;
        log.dispatchEvent(new Event('scroll'));
        await nextFrame();
        await nextFrame();
        await element.updateComplete;
        expect(label(element, 'follow-logs')).to.equal('Following live');
        expect(gap(log)).to.be.at.most(1);
        // Late layout, such as a font or an image, has no update of its own.
        const late = document.createElement('div');
        late.style.height = '900px';
        (log.querySelector('[data-follow-content]') ?? log).append(late);
        log.dispatchEvent(new Event('scroll'));
        await nextFrame();
        await nextFrame();
        await element.updateComplete;
        expect(label(element, 'follow-logs')).to.equal('Following live');
        expect(gap(log)).to.be.at.most(1);
      });

      it('returns to the end after another tab and a narrower page', async () => {
        const element = (await load('exec-running')) as any;
        await show(element, 'logs');
        deliver(element, 300, 0, 'wrapped '.repeat(20));
        element.flushLogBuffer(1000);
        await element.updateComplete;
        await show(element, 'timeline');
        deliver(element, 300, 300, 'wrapped '.repeat(20));
        element.flushLogBuffer(1000);
        await element.updateComplete;
        await show(element, 'logs');
        await nextFrame();
        const log = box(element, '.log-container');
        expect(gap(log)).to.be.at.most(1);
        log.style.width = '260px';
        await nextFrame();
        await nextFrame();
        expect(gap(log)).to.be.at.most(1);
        expect(label(element, 'follow-logs')).to.equal('Following live');
      });

      it('holds the log for a reader, counts new lines and jumps back', async () => {
        const element = (await load('exec-running')) as any;
        await show(element, 'logs');
        deliver(element, 200, 0);
        element.flushLogBuffer(1000);
        await element.updateComplete;
        const log = box(element, '.log-container');
        await waitUntil(() => gap(log) <= 1);
        log.dispatchEvent(new WheelEvent('wheel', { deltaY: -300 }));
        log.scrollTop -= 300;
        await nextFrame();
        await element.updateComplete;
        const held = log.scrollTop;
        deliver(element, 40, 200);
        element.flushLogBuffer(1000);
        await element.updateComplete;
        await nextFrame();
        expect(label(element, 'follow-logs')).to.equal('Paused');
        expect(log.scrollTop).to.equal(held);
        const jump = box(element, '[data-testid="jump-latest-line"]');
        expect(jump.textContent!.trim()).to.equal(
          '40 new lines, jump to latest'
        );
        jump.click();
        await element.updateComplete;
        await nextFrame();
        expect(gap(log)).to.be.at.most(1);
        expect(box(element, '[data-testid="jump-latest-line"]')).to.equal(null);
      });

      it('keeps the timeline at its end when an entry grows under the scroll', async () => {
        const element = (await load('exec-running')) as any;
        await element.updateComplete;
        const stream = box(element, '.timeline-stream');
        stream.style.height = '60px';
        stream.style.minHeight = '0';
        await nextFrame();
        await nextFrame();
        const rows = stream.querySelectorAll<HTMLElement>('.timeline-row');
        rows[rows.length - 1].style.paddingBottom = '800px';
        stream.dispatchEvent(new Event('scroll'));
        await nextFrame();
        await nextFrame();
        await element.updateComplete;
        expect(label(element, 'follow-live')).to.equal('Following live');
        expect(gap(stream)).to.be.at.most(1);
      });
    });

    it('keeps the trigger payload and resolved prompt on the Input tab', async () => {
      const element = await load('exec-1');
      const input = element.shadowRoot!.querySelector(
        'sl-tab-panel[name="input"]'
      )!;

      expect(input.textContent).to.contain('Trigger event');
      expect(input.querySelector('json-tree')).to.exist;
      // The accordions are gone; the payload lives on its own tab now.
      expect(
        element.shadowRoot!.querySelectorAll('sl-details').length
      ).to.equal(0);
    });

    it('keeps non-model log rows out of the timeline as event cards', async () => {
      // The gateway-events endpoint returns every log row of the run, and the
      // plain ones are the same rows the logs endpoint already returned.
      const element = await load('exec-1');
      (element as any).gatewayEvents = [
        ...(element as any).gatewayEvents,
        {
          id: 'evt-status',
          execution_id: 'exec-1',
          timestamp: '2026-03-09T10:01:30Z',
          type: 'status_update',
          payload: { status: 'RUNNING' },
        },
      ];
      await element.updateComplete;

      expect(
        element.shadowRoot!.querySelectorAll(
          '.timeline-stream preloop-gateway-event'
        ).length
      ).to.equal(1);
    });

    it('collapses one model call recorded twice into one row', async () => {
      // The container stream and the audit row describe the same call: same
      // request id, same second, same tokens. The timeline lists it once.
      const element = await load('exec-1');
      const original = (element as any).gatewayEvents[0];
      (element as any).gatewayEvents = [
        original,
        {
          ...original,
          id: 'evt-twin',
          payload: { ...original.payload, api_usage_id: 'usage-2' },
        },
      ];
      await element.updateComplete;

      expect(
        element.shadowRoot!.querySelectorAll(
          '.timeline-stream preloop-gateway-event'
        ).length
      ).to.equal(1);
    });

    it('keeps two fanned-out calls apart when only the usage id differs', async () => {
      // No correlation id anywhere, same second, same numbers: the only
      // evidence that the gateway recorded two calls is the usage id.
      const element = await load('exec-1');
      const original = (element as any).gatewayEvents[0];
      const withoutCorrelation = {
        ...original,
        payload: { ...original.payload, upstream_request_id: undefined },
      };
      (element as any).gatewayEvents = [
        withoutCorrelation,
        {
          ...withoutCorrelation,
          id: 'evt-fanout',
          payload: { ...withoutCorrelation.payload, api_usage_id: 'usage-9' },
        },
      ];
      await element.updateComplete;

      expect(
        element.shadowRoot!.querySelectorAll(
          '.timeline-stream preloop-gateway-event'
        ).length
      ).to.equal(2);
    });

    it('still collapses a stream row onto the audit row without a usage id', async () => {
      const element = await load('exec-1');
      const original = (element as any).gatewayEvents[0];
      const audit = {
        ...original,
        payload: { ...original.payload, upstream_request_id: undefined },
      };
      (element as any).gatewayEvents = [
        audit,
        {
          ...audit,
          id: 'evt-stream',
          payload: { ...audit.payload, api_usage_id: undefined },
        },
      ];
      await element.updateComplete;

      expect(
        element.shadowRoot!.querySelectorAll(
          '.timeline-stream preloop-gateway-event'
        ).length
      ).to.equal(1);
    });

    it('keeps two genuinely different model calls apart', async () => {
      const element = await load('exec-1');
      const original = (element as any).gatewayEvents[0];
      (element as any).gatewayEvents = [
        original,
        {
          ...original,
          id: 'evt-second',
          timestamp: '2026-03-09T10:01:05Z',
          payload: {
            ...original.payload,
            api_usage_id: 'usage-2',
            upstream_request_id: 'req_456',
          },
        },
      ];
      await element.updateComplete;

      expect(
        element.shadowRoot!.querySelectorAll(
          '.timeline-stream preloop-gateway-event'
        ).length
      ).to.equal(2);
    });

    it('reads a bounded transcript page when the transcript is opened', async () => {
      const element = await load('exec-1');
      const gatewayCalls = () =>
        fetchStub
          .getCalls()
          .map((call) => String(call.args[0]))
          .filter((url) => url.includes('/gateway-events'));

      // The first paint asks for metadata only: it just feeds the timeline.
      expect(gatewayCalls()).to.have.length(1);
      expect(gatewayCalls()[0]).to.contain('metadata_only=true');
      // Until the transcript is opened it reads as loading, not as
      // "nothing was captured".
      expect(
        (element.shadowRoot!.querySelector('session-chat-view') as any).loading
      ).to.equal(true);

      (element as any).handleTabShow({ detail: { name: 'transcript' } });
      await waitUntil(
        () => gatewayCalls().length === 2,
        'Opening the transcript did not read its first page'
      );
      // A delta page of model calls, never every call's full payload (#1208).
      expect(gatewayCalls()[1]).to.not.contain('metadata_only');
      expect(gatewayCalls()[1]).to.contain('history=delta');
      expect(gatewayCalls()[1]).to.contain('tail=');
      expect(gatewayCalls()[1]).to.contain('model_calls_only=true');
      await waitUntil(() => !(element as any).transcriptLoading);

      // Reopening it does not refetch.
      (element as any).handleTabShow({ detail: { name: 'timeline' } });
      (element as any).handleTabShow({ detail: { name: 'transcript' } });
      await element.updateComplete;
      expect(gatewayCalls()).to.have.length(2);
    });

    it('bounds the model output summary in a scrollable block', async () => {
      const element = await load('exec-1');
      (element as any).execution = {
        ...(element as any).execution,
        model_output_summary: 'line one\nline two\nline three',
      };
      await element.updateComplete;

      const summary = element.shadowRoot!.querySelector(
        'pre[data-testid="output-summary"]'
      )!;
      expect(summary).to.exist;
      expect(summary.textContent).to.contain('line three');
      expect(
        element.shadowRoot!.querySelector(
          'sl-tab-panel[name="output"] sl-copy-button'
        )
      ).to.exist;
    });

    it('reads the conversation through the shared session view', async () => {
      const element = await load('exec-1');
      (element as any).handleTabShow({ detail: { name: 'transcript' } });
      await waitUntil(() => (element as any).transcriptEvents.length > 0);
      await element.updateComplete;
      const transcript = element.shadowRoot!.querySelector(
        'session-chat-view'
      ) as any;

      expect(transcript).to.exist;
      expect(transcript.events).to.have.length(1);
    });

    it('shows the terminal cause after startup and recovery notices', async () => {
      const element = await load('exec-1');
      (element as any).execution = {
        ...(element as any).execution,
        status: 'FAILED',
        failure_category: 'model_config',
        error_message:
          'PRELOOP_STREAM_IDLE_TIMEOUT_SECONDS=600\n' +
          'Wrote git recovery artifacts under /workspace/evidence\n' +
          'ERROR: wire_api = "chat" is no longer supported',
      };
      await element.updateComplete;
      expect(
        element
          .shadowRoot!.querySelector('[data-testid="error-line"]')!
          .textContent!.trim()
      ).to.equal('ERROR: wire_api = "chat" is no longer supported');
    });

    it('links a run blocked by a missing profile to the form', async () => {
      const element = await load('exec-1');
      const link = async (run: Record<string, unknown>) => {
        (element as any).execution = {
          ...(element as any).execution,
          flow_id: 'flow-1',
          status: 'FAILED',
          ...run,
        };
        await element.updateComplete;
        return element
          .shadowRoot!.querySelector('[data-testid="add-checks"]')
          ?.getAttribute('href');
      };
      expect(
        await link({
          failure_category: 'verification_failed',
          error_message:
            'Verification refused: repository-profile-required: A repository verification profile is required for code changes.',
        })
      ).to.match(/\/flows\/flow-1\?tab=setup&verification=edit$/);
      expect(
        await link({
          failure_category: 'verification_failed',
          error_message: 'Verification refused: tests: 1 failed',
        })
      ).to.equal(undefined);
    });

    it('shows the first error line under the strip and the full error in Output', async () => {
      const element = await load('exec-1');
      (element as any).execution = {
        ...(element as any).execution,
        status: 'FAILED',
        error_message:
          'Agent exited with code 1\nTraceback (most recent call last):\n  File "run.py"',
      };
      await element.updateComplete;

      const line = element.shadowRoot!.querySelector(
        '[data-testid="error-line"]'
      )!;
      expect(line.textContent!.trim()).to.equal('Agent exited with code 1');
      expect(line.getAttribute('title')).to.contain('Traceback');

      const output = element.shadowRoot!.querySelector(
        'sl-tab-panel[name="output"]'
      )!;
      expect(output.textContent).to.contain(
        'Traceback (most recent call last)'
      );
    });

    it('puts the error right after the summary and records after the tabs', async () => {
      const element = await load('exec-1');
      (element as any).execution = {
        ...(element as any).execution,
        status: 'FAILED',
        error_message: 'Agent exited with code 1\nTraceback (most recent call)',
      };
      await element.updateComplete;

      const root = element.shadowRoot!;
      const strip = root.querySelector('[data-testid="summary-strip"]')!;
      const line = root.querySelector('[data-testid="error-line"]')!;
      const tree = root.querySelector('preloop-execution-tree')!;
      const tabs = root.querySelector('sl-tab-group')!;
      const records = root.querySelector('execution-records-card')!;
      const follows = (a: Node, b: Node) =>
        Boolean(
          a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING
        );

      expect(follows(strip, line), 'error after the summary').to.equal(true);
      expect(follows(line, tree), 'error before the tree').to.equal(true);
      expect(follows(line, tabs), 'error before the tabs').to.equal(true);
      expect(follows(tabs, records), 'records after the tabs').to.equal(true);
      expect(line.getAttribute('role')).to.equal('alert');
    });

    it('opens the Output tab from "Show full error"', async () => {
      const element = await load('exec-1');
      (element as any).execution = {
        ...(element as any).execution,
        status: 'FAILED',
        error_message: 'Agent exited with code 1\nTraceback (most recent call)',
      };
      await element.updateComplete;

      const button = element.shadowRoot!.querySelector(
        '[data-testid="show-full-error"]'
      ) as HTMLElement;
      expect(button.textContent?.trim()).to.equal('Show full error');
      button.click();
      await waitUntil(() => (element as any).activeTab === 'output');
      await element.updateComplete;
      expect(new URL(window.location.href).searchParams.get('tab')).to.equal(
        'output'
      );
      const panel = element.shadowRoot!.querySelector(
        'sl-tab-panel[name="output"]'
      )!;
      expect(panel.hasAttribute('active')).to.equal(true);
    });

    it('says why the server stopped a run on its own', async () => {
      const element = await load('exec-1');
      const reason =
        'Stopped because pull request example-org/widgets#12 was merged';
      (element as any).execution = {
        ...(element as any).execution,
        status: 'STOPPED',
        stop_reason: reason,
        stop_source: 'pr_merged',
        // What the orchestrator writes once the container is gone.
        error_message: 'Execution stopped by user request after 42 seconds',
      };
      await element.updateComplete;

      const line = element.shadowRoot!.querySelector(
        '[data-testid="stop-line"]'
      )!;
      expect(line.textContent!.trim()).to.equal(reason);
      expect(
        element.shadowRoot!.querySelector('[data-testid="error-line"]') === null
      ).to.equal(true, 'a stopped run shows no error line');

      const output = element.shadowRoot!.querySelector(
        'sl-tab-panel[name="output"]'
      )!;
      const section = output.querySelector('[data-testid="stop-reason"]')!;
      expect(section.textContent).to.contain(reason);
      expect(output.textContent).to.not.contain('by user request');
    });

    it('shows no stop reason on a run an operator stopped', async () => {
      const element = await load('exec-1');
      (element as any).execution = {
        ...(element as any).execution,
        status: 'STOPPED',
        stop_reason: null,
        error_message: 'Manually stopped by user',
      };
      await element.updateComplete;

      expect(element.shadowRoot!.querySelector('[data-testid="stop-line"]')).to
        .not.exist;
      const output = element.shadowRoot!.querySelector(
        'sl-tab-panel[name="output"]'
      )!;
      expect(output.querySelector('[data-testid="stop-reason"]')).to.not.exist;
      expect(output.textContent).to.contain('Manually stopped by user');
    });

    it('explains a memory kill, not an earlier failed model call', async () => {
      const element = await load('exec-1');
      const headline =
        'The agent ran out of memory and the run was stopped. The limit is 4 GB.';
      const advice =
        'To fix it, change the prompt so that fewer test workers run at once.';
      (element as any).gatewayEvents = [
        {
          type: 'model_gateway_call',
          timestamp: '2026-03-09T10:00:30Z',
          payload: { status_code: 504, error_detail: 'Upstream timed out' },
        },
      ];
      (element as any).execution = {
        ...(element as any).execution,
        status: 'FAILED',
        failure_category: 'runner_error',
        failure_cause: 'out_of_memory',
        error_message: `${headline}\n\n${advice}`,
        result: {
          container_termination: {
            runtime: 'kubernetes',
            reason: 'OOMKilled',
            exit_code: 137,
            oom_killed: true,
          },
        },
      };
      await element.updateComplete;

      const read = (selector: string) =>
        element
          .shadowRoot!.querySelector(selector)!
          .textContent!.replace(/\s+/g, ' ')
          .trim();
      expect(read('[data-testid="error-line"]')).to.equal(headline);
      expect(read('[data-testid="strip-failure-category"]')).to.equal(
        'Out of memory'
      );
      expect(read('[data-testid="termination-reason"]')).to.equal(
        'Out of memory (exit code 137)'
      );
      expect(read('.error-block')).to.contain(advice);
    });

    it('states another termination reason as the runtime gave it', async () => {
      const element = await load('exec-1');
      (element as any).execution = {
        ...(element as any).execution,
        status: 'FAILED',
        result: {
          container_termination: {
            runtime: 'docker',
            reason: 'Error',
            exit_code: 1,
            oom_killed: false,
          },
        },
      };
      await element.updateComplete;

      expect(
        element
          .shadowRoot!.querySelector('[data-testid="termination-reason"]')!
          .textContent!.replace(/\s+/g, ' ')
          .trim()
      ).to.equal('Error (exit code 1)');
    });

    it('says nothing about the container when the runtime reported no exit', async () => {
      const element = await load('exec-1');
      (element as any).execution = {
        ...(element as any).execution,
        result: { status: 'success' },
      };
      await element.updateComplete;

      expect(
        element.shadowRoot!.querySelector(
          '[data-testid="container-termination"]'
        )
      ).to.not.exist;
    });

    it('says nothing about the container after a successful Kubernetes exit', async () => {
      const element = await load('exec-1');
      (element as any).execution = {
        ...(element as any).execution,
        result: {
          container_termination: {
            runtime: 'kubernetes',
            reason: 'Completed',
            exit_code: 0,
            oom_killed: false,
          },
        },
      };
      await element.updateComplete;

      expect(
        element.shadowRoot!.querySelector(
          '[data-testid="container-termination"]'
        )
      ).to.not.exist;
    });

    it('reads a memory kill reported only as a flag', () => {
      const notice = containerTerminationNotice({
        container_termination: { runtime: 'docker', oom_killed: true },
      });
      expect(notice?.reason).to.equal('Out of memory');
      expect(notice?.exitCode).to.equal(null);
      // Nothing to say without a termination record.
      expect(containerTerminationNotice({ status: 'success' })).to.equal(null);
      expect(containerTerminationNotice(null)).to.equal(null);
    });

    it('returns null for a successful Kubernetes Completed exit', () => {
      expect(
        containerTerminationNotice({
          container_termination: {
            runtime: 'kubernetes',
            reason: 'Completed',
            exit_code: 0,
            oom_killed: false,
          },
        })
      ).to.equal(null);
    });

    it('searches the raw log lines in place', async () => {
      const element = await load('exec-running');
      (element as any).logs = [
        {
          execution_id: 'exec-running',
          timestamp: '2026-03-09T10:00:30Z',
          type: 'agent_log_line',
          payload: { content: 'cloning repository' },
        },
        {
          execution_id: 'exec-running',
          timestamp: '2026-03-09T10:00:31Z',
          type: 'agent_log_line',
          payload: { content: 'installing dependencies' },
        },
      ];
      (element as any).logSearchQuery = 'cloning';
      await element.updateComplete;

      const container = element.shadowRoot!.querySelector('.log-container')!;
      expect(container.textContent).to.contain('cloning repository');
      expect(container.textContent).to.not.contain('installing dependencies');
    });

    it('copies the execution and session ids from the header kebab', async () => {
      const element = await load('exec-1');
      const items = Array.from(
        element.shadowRoot!.querySelectorAll('.header-actions sl-menu-item')
      ).map((item) => (item.textContent || '').trim());

      // The run's own actions are in resource-actions beside this kebab,
      // which now carries the two copy commands only: they are about the
      // page, not about the run.
      expect(items).to.eql(['Copy execution id', 'Copy session id']);
      // exec-1 has no session reference, so that item cannot be clicked.
      expect(
        element
          .shadowRoot!.querySelectorAll('.header-actions sl-menu-item')[1]
          .hasAttribute('disabled')
      ).to.equal(true);
    });

    it('offers the run actions the executions list offers, by status', async () => {
      const element = await load('exec-1');
      const actions = element.shadowRoot!.querySelector(
        '.header-actions resource-actions'
      ) as HTMLElement & { actions: Array<{ id: string; label: string }> };

      expect(actions.actions.map((action) => action.id)).to.eql([
        'retry',
        'view-flow',
      ]);
      expect(actions.actions[0].label).to.equal('Run again');
    });
  });

  it('does not treat a zero-cost gateway event as priced', async () => {
    // Only the matching gateway call supplies tokens. Neither the
    // detail nor the metrics response establishes a measured zero.
    fetchStub
      .withArgs('/api/v1/flows/executions/exec-1/metrics')
      .callsFake(async () =>
        Response.json({
          tool_calls: 0,
          api_requests: 0,
          token_usage: { total_tokens: 0, input_tokens: 0, output_tokens: 0 },
          estimated_cost: 0,
          has_pricing: false,
        })
      );
    fetchStub
      .withArgs(sinon.match(/\/executions\/exec-1\/gateway-events\?/))
      .callsFake(async () =>
        Response.json({
          source: 'database',
          logs: [
            {
              execution_id: 'exec-1',
              timestamp: '2026-03-09T10:01:00Z',
              type: 'model_gateway_call',
              payload: {
                api_usage_id: 'usage-unpriced',
                total_tokens: 5000,
                estimated_cost: 0,
                outcome: 'success',
              },
            },
          ],
        })
      );

    const element = await load('exec-1');
    await waitUntil(() => element['gatewayEventsLoaded']);
    await element.updateComplete;
    expect(element['totalTokens']).to.equal(5000);
    expect(element['hasPricing']).to.equal(false);
    expect(stripValue(element, 'strip-cost')).to.equal('Not priced');
  });

  describe('wave 7 review fixes', () => {
    it('puts the buffer flush back after a reconnect', async () => {
      let notifyState: ((state: string) => void) | null = null;
      const stateStub = sinon
        .stub(unifiedWebSocketManager, 'onStateChange')
        .callsFake((callback: (state: any) => void) => {
          notifyState = callback;
          return () => {};
        });

      try {
        const element = await load('exec-running');
        const intervals = () => ({
          buffer: (element as any).bufferFlushInterval,
        });

        expect(intervals().buffer, 'buffer flush runs while live').to.not.be
          .undefined;
        expect(notifyState, 'the view tracks connection state').to.not.be.null;

        notifyState!('disconnected');
        expect(intervals().buffer).to.be.undefined;

        // The drop used to be one way: lines kept arriving into a buffer
        // nothing flushed, and the view stayed frozen for the session.
        notifyState!('connected');
        expect(intervals().buffer, 'buffer flush restarted').to.not.be
          .undefined;
      } finally {
        stateStub.restore();
      }
    });

    it('leaves the buffer alone when the run already finished', async () => {
      let notifyState: ((state: string) => void) | null = null;
      const stateStub = sinon
        .stub(unifiedWebSocketManager, 'onStateChange')
        .callsFake((callback: (state: any) => void) => {
          notifyState = callback;
          return () => {};
        });

      try {
        const element = await load('exec-running');
        (element as any).execution = {
          ...(element as any).execution,
          status: 'COMPLETED',
        };
        notifyState!('disconnected');
        notifyState!('connected');

        expect((element as any).bufferFlushInterval).to.be.undefined;
      } finally {
        stateStub.restore();
      }
    });

    it('drops the connection-state listener when the view goes away', async () => {
      const unsubscribers: sinon.SinonSpy[] = [];
      const stateStub = sinon
        .stub(unifiedWebSocketManager, 'onStateChange')
        .callsFake(() => {
          const unsubscribe = sinon.spy();
          unsubscribers.push(unsubscribe);
          return unsubscribe;
        });

      try {
        const element = await load('exec-running');
        expect(unsubscribers.length).to.be.at.least(1);
        expect(unsubscribers.every((unsubscribe) => !unsubscribe.called)).to.be
          .true;

        element.remove();
        expect(
          unsubscribers.every((unsubscribe) => unsubscribe.calledOnce),
          'every view and nested session listener released'
        ).to.be.true;
      } finally {
        stateStub.restore();
      }
    });

    it('says the copy failed instead of claiming the logs are on the clipboard', async () => {
      const element = await load('exec-1');
      (element as any).logs = [
        {
          execution_id: 'exec-1',
          timestamp: '2026-03-09T10:00:00Z',
          type: 'agent_log_line',
          payload: { content: 'first line' },
        },
      ];
      const toasts: Array<{ message: string; variant?: string }> = [];
      element.addEventListener('show-toast', (event) => {
        toasts.push((event as CustomEvent).detail);
      });

      const writeText = sinon
        .stub(navigator.clipboard, 'writeText')
        .rejects(new Error('Write permission denied'));
      try {
        await (element as any).copyAllLogs();
        expect(toasts).to.eql([
          {
            message: 'Could not copy the logs to the clipboard.',
            variant: 'danger',
          },
        ]);

        writeText.resolves();
        await (element as any).copyAllLogs();
        expect(toasts[1]).to.eql({ message: 'Logs copied to clipboard!' });
      } finally {
        writeText.restore();
      }
    });

    it('reads the transcript page when it is opened mid-fetch', async () => {
      let openGate: () => void = () => {};
      gatewayEventsGate = new Promise<void>((resolve) => {
        openGate = resolve;
      });

      const element = (await fixture(
        html`<flow-execution-view></flow-execution-view>`
      )) as FlowExecutionView;
      element.executionId = 'exec-1';
      await element.updateComplete;

      const gatewayCalls = () =>
        fetchStub
          .getCalls()
          .map((call) => String(call.args[0]))
          .filter((url) => url.includes('/gateway-events'));

      await waitUntil(
        () => gatewayCalls().length === 1,
        'The metadata fetch never started'
      );

      // The switch lands while the metadata fetch is still in flight. The
      // transcript reads its own page, so it does not wait for that one.
      (element as any).handleTabShow({ detail: { name: 'transcript' } });
      await waitUntil(
        () => gatewayCalls().length === 2,
        'The transcript did not read its page'
      );

      openGate();
      await waitUntil(
        () => (element as any).transcriptEvents.length > 0,
        'The transcript page never landed'
      );

      const calls = gatewayCalls();
      expect(calls).to.have.length(2);
      expect(calls[0]).to.contain('metadata_only=true');
      expect(calls[1]).to.not.contain('metadata_only');
      expect(calls[1]).to.contain('history=delta');
    });

    for (const status of ['SUCCEEDED', 'RUNNING', 'WAITING_FOR_HUMAN']) {
      it(`keeps a cancelled model request out of the ${status} run failure banner`, async () => {
        const element = await load('exec-failed');
        await waitUntil(() => (element as any).gatewayEvents.length > 0);
        (element as any).execution = {
          ...(element as any).execution,
          status,
          error_message: null,
          failure_category: null,
        };
        (element as any).gatewayEvents = [
          {
            ...(element as any).gatewayEvents[0],
            payload: {
              ...(element as any).gatewayEvents[0].payload,
              api_usage_id: 'usage-cancelled',
              status_code: 499,
              error_detail: 'client disconnected before stream completion',
            },
          },
          // A previous provider failure must not become the run's verdict
          // either. This also exercises the status gate independently of 499.
          (element as any).gatewayEvents[0],
        ];
        await element.updateComplete;

        expect(
          element.shadowRoot!.querySelector('[data-testid="error-line"]') ===
            null
        ).to.equal(true);
        // The request remains available in the timeline for diagnosis.
        expect((element as any).gatewayEvents[0].payload.status_code).to.equal(
          499
        );
      });
    }

    for (const status of ['TIMED_OUT', 'ABORTED']) {
      it(`shows the execution failure banner for ${status}`, async () => {
        const element = await load('exec-failed');
        await waitUntil(() => (element as any).gatewayEvents.length > 0);
        (element as any).execution = {
          ...(element as any).execution,
          status,
        };
        await element.updateComplete;

        expect(
          element
            .shadowRoot!.querySelector('[data-testid="error-line"]')!
            .textContent!.trim()
        ).to.equal('Insufficient Balance (HTTP 402 from deepseek)');
        expect(
          element
            .shadowRoot!.querySelector('.status-pill sl-badge')!
            .getAttribute('variant')
        ).to.equal('danger');
      });
    }

    for (const [category, seconds, label] of [
      ['model_stream_idle', 638, 'Model stream idle'],
      ['model_transient', 42, 'Model transient'],
    ] as const) {
      it(`shows ${label} timeout advice alongside a failed gateway request`, async () => {
        const element = await load('exec-failed');
        await waitUntil(() => (element as any).gatewayEvents.length > 0);
        const message =
          "Execution timed out after 1800 seconds (this flow's timeout budget). " +
          `A model call took ${seconds} seconds and returned HTTP 502. ` +
          'Check agent_config.stream_idle_timeout_seconds.';
        (element as any).execution = {
          ...(element as any).execution,
          failure_category: category,
          error_message: message,
        };
        (element as any).gatewayEvents = [
          {
            ...(element as any).gatewayEvents[0],
            payload: { status_code: 502, error_detail: 'Bad Gateway' },
          },
          {
            ...(element as any).gatewayEvents[0],
            payload: { status_code: 499, error_detail: 'Cancelled' },
          },
        ];
        await element.updateComplete;

        const root = element.shadowRoot!;
        expect(
          root.querySelector('[data-testid="error-line"]')!.textContent!.trim()
        ).to.equal(message);
        expect(
          root
            .querySelector(`[data-failure-category="${category}"]`)!
            .textContent!.trim()
        ).to.equal(label);
        expect(
          root
            .querySelector('[data-testid="strip-failure-category"] sl-tooltip')
            ?.getAttribute('content')
        ).not.to.contain('4xx');
      });
    }

    it('preserves the execution failure when a request was also cancelled', async () => {
      const element = await load('exec-failed');
      await waitUntil(() => (element as any).gatewayEvents.length > 0);
      (element as any).execution = {
        ...(element as any).execution,
        failure_category: 'no_confirmation',
        error_message: 'Agent exited without confirming completion',
      };
      (element as any).gatewayEvents = [
        {
          ...(element as any).gatewayEvents[0],
          payload: {
            ...(element as any).gatewayEvents[0].payload,
            status_code: 499,
            error_detail: 'client disconnected before stream completion',
          },
        },
      ];
      await element.updateComplete;

      expect(
        element
          .shadowRoot!.querySelector('[data-testid="error-line"]')!
          .textContent!.trim()
      ).to.equal('Agent exited without confirming completion');

      // Cancellation filtering must not suppress an actual execution error.
      (element as any).execution = {
        ...(element as any).execution,
        error_message: 'Execution failed: HTTP 499 from model provider',
      };
      await element.updateComplete;
      expect(
        element
          .shadowRoot!.querySelector('[data-testid="error-line"]')!
          .textContent!.trim()
      ).to.equal('Execution failed: HTTP 499 from model provider');
    });

    it('prefers a terminal verification refusal over an earlier gateway failure', async () => {
      const element = await load('exec-failed');
      await waitUntil(() => (element as any).gatewayEvents.length > 0);
      (element as any).execution = {
        ...(element as any).execution,
        failure_category: 'verification_failed',
        error_message:
          'Verification failed: git-diff-check: trailing whitespace at example.pm:17',
      };
      await element.updateComplete;
      expect(
        element
          .shadowRoot!.querySelector('[data-testid="error-line"]')!
          .textContent!.trim()
      ).to.equal(
        'Verification failed: git-diff-check: trailing whitespace at example.pm:17'
      );
    });

    it('leads the error line with the gateway message, not the log prefix', async () => {
      const element = await load('exec-failed');
      await waitUntil(
        () => (element as any).gatewayEvents.length > 0,
        'The gateway events never arrived'
      );
      await element.updateComplete;

      const line = element.shadowRoot?.querySelector(
        '[data-testid="error-line"]'
      );
      const text = (line?.textContent || '').replace(/\s+/g, ' ').trim();
      // The provider's own sentence first, then how it arrived.
      expect(text).to.equal('Insufficient Balance (HTTP 402 from deepseek)');
      // It wraps now instead of being cut at the viewport.
      const clamped = line?.querySelector('.error-text') as HTMLElement;
      expect(getComputedStyle(clamped).whiteSpace).to.equal('normal');
    });

    it('lifts the logfmt error.error field to the front of the line', () => {
      const lifted = liftLogfmtErrorField(
        'timestamp=2026-03-09T21:32:45Z level=error component=agent ' +
          'msg="model call failed" ' +
          'error.error="AI_APICallError: Insufficient Balance"'
      );
      expect(lifted).to.match(/^AI_APICallError: Insufficient Balance/);
      // Nothing is thrown away: the rest of the record follows.
      expect(lifted).to.contain('level=error');
    });

    it('drops the retry promise when the model calls came back 4xx', async () => {
      const element = await load('exec-failed');
      await waitUntil(
        () => (element as any).gatewayEvents.length > 0,
        'The gateway events never arrived'
      );
      await element.updateComplete;

      const chip = element.shadowRoot?.querySelector(
        '[data-testid="strip-failure-category"] sl-badge'
      );
      expect((chip?.textContent || '').trim()).to.equal('Model transient');
      const tooltip =
        chip?.closest('sl-tooltip')?.getAttribute('content') || '';
      expect(tooltip).to.not.contain('usually works on a retry');
      expect(tooltip).to.contain('4xx');
    });

    it('keeps no debug logging in the execution page', async () => {
      const log = sinon.spy(console, 'log');
      try {
        await load('exec-running');
        expect(log.called, 'no console.log survives on this page').to.be.false;
      } finally {
        log.restore();
      }
    });
  });
  /**
   * Stopping a run that never started.
   *
   * The command endpoint writes STOPPED itself, and a queued run has no
   * runtime to publish a status update, so the page has to show the result of
   * the operator's own click without waiting for the follow-up fetch.
   */
  it('reads STOPPED as soon as a queued run is stopped', async () => {
    const element = (await fixture(
      html`<flow-execution-view></flow-execution-view>`
    )) as FlowExecutionView;
    (element as any).executionId = 'exec-pending';
    (element as any).execution = {
      id: 'exec-pending',
      flow_id: 'flow-1',
      status: 'PENDING',
      start_time: '2026-09-15T15:25:00Z',
      end_time: null,
    };
    await element.updateComplete;

    let release: () => void = () => {};
    const refetch = new Promise<void>((resolve) => {
      release = resolve;
    });
    let commands = 0;
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();
        if (url.includes('/command') && method === 'POST') {
          commands += 1;
          return new Response(JSON.stringify({ status: 'stopped' }), {
            status: 200,
          });
        }
        if (url.endsWith('/flows/executions/exec-pending')) {
          await refetch;
          return new Response(
            JSON.stringify({
              id: 'exec-pending',
              flow_id: 'flow-1',
              status: 'STOPPED',
              start_time: '2026-09-15T15:25:00Z',
              end_time: '2026-09-15T15:30:00Z',
            }),
            { status: 200 }
          );
        }
        return new Response(JSON.stringify({ logs: [] }), { status: 200 });
      }
    );

    const stopping = (element as any).stopExecution() as Promise<void>;
    await waitUntil(
      () => (element as any).execution?.status === 'STOPPED',
      'the page waited for a reload to admit the run had stopped'
    );
    expect(commands).to.equal(1);

    release();
    await stopping;
    expect((element as any).execution.status).to.equal('STOPPED');
  });
  it('shows the server cost for a finished run, matching the list and chain total (#1275)', async () => {
    // The per-call event snapshots sum to twice the server figure. A finished
    // run's header must show the server's estimated_cost, which is what the
    // executions list and the chain total read.
    const gatewayEvent = (id: string) => ({
      id,
      execution_id: 'exec-cost',
      timestamp: '2026-03-09T10:01:00Z',
      type: 'model_gateway_call',
      payload: {
        api_usage_id: id,
        model_alias: 'openai/gpt-5',
        outcome: 'success',
        estimated_cost: 0.37,
        total_tokens: 1000,
      },
    });
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      const json = (body: unknown) =>
        new Response(JSON.stringify(body), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      if (url.endsWith('/auth/users/me'))
        return json({ permissions: ['view_flows', 'view_cost'] });
      if (url.includes('/flows/executions/exec-cost/gateway-events')) {
        return json({
          logs: [gatewayEvent('usage-a'), gatewayEvent('usage-b')],
          source: 'database',
          has_more: false,
        });
      }
      if (url.includes('/flows/executions/exec-cost/metrics')) {
        return json({
          tool_calls: 0,
          api_requests: 2,
          token_usage: { total_tokens: 2000 },
          estimated_cost: 0.37,
          has_pricing: true,
        });
      }
      if (url.endsWith('/flows/executions/exec-cost')) {
        return json({
          id: 'exec-cost',
          flow_id: 'flow-1',
          agent_type: 'codex',
          status: 'SUCCEEDED',
          start_time: '2026-03-09T10:00:00Z',
          end_time: '2026-03-09T10:02:00Z',
          estimated_cost: 0.37,
          cost_priced_at: '2026-03-10T00:00:00Z',
          resume_of: 'exec-root-0000',
          resume_totals: { total_tokens: 4000, estimated_cost: 0.78 },
        });
      }
      if (url.endsWith('/api/v1/flows/flow-1')) {
        return json({
          id: 'flow-1',
          name: 'Cost Flow',
          agent_type: 'opencode',
        });
      }
      return json({ logs: [], items: [], total: 0 });
    });

    const element = await load('exec-cost');
    await waitUntil(
      () => (element as any).gatewayEventsLoaded,
      'gateway events did not load'
    );
    await element.updateComplete;
    expect(stripValue(element, 'strip-cost')).to.contain('$0.37');
    expect(stripValue(element, 'strip-cost')).to.not.contain('$0.74');
    expect(
      element.shadowRoot!.querySelector('[data-testid="strip-cost-priced-at"]')
    ).to.exist;
    const line = element.shadowRoot!.querySelector(
      '[data-testid="resume-line"]'
    ) as HTMLElement;
    expect(line.textContent).to.contain('$0.78');
    // The runtime reads as the flow page names it, not its raw id (B-11).
    expect(stripValue(element, 'strip-agent')).to.equal('Codex CLI');
  });

  describe('delegation tree', () => {
    const treePanel = (element: FlowExecutionView) =>
      element.shadowRoot!.querySelector('preloop-execution-tree') as any;

    it('hands the tree panel the execution on the page', async () => {
      const element = await load('exec-1');

      const panel = treePanel(element);
      expect(panel).to.exist;
      expect(panel.getAttribute('execution-id')).to.equal('exec-1');
      expect(panel.executionId).to.equal('exec-1');
    });

    it('leaves the page as it was for a run that delegated nothing', async () => {
      const element = await load('exec-1');
      const panel = treePanel(element);
      await waitUntil(() => !panel.loading);
      await panel.updateComplete;

      // No empty-state line and no tree section.
      expect(
        panel.shadowRoot.querySelector('[data-testid="execution-tree-empty"]')
      ).to.not.exist;
      expect(panel.shadowRoot.textContent.trim()).to.equal('');
      expect(panel.shadowRoot.querySelector('[data-testid="execution-tree"]'))
        .to.not.exist;

      // Everything the page already did, unchanged.
      expect(element.shadowRoot!.querySelector('[data-testid="summary-strip"]'))
        .to.exist;
      expect(stripValue(element, 'strip-duration')).to.equal('2m 0s');
      expect(stripValue(element, 'strip-cost')).to.equal('$0.10');
      expect(
        element.shadowRoot!.querySelectorAll('sl-tab-group sl-tab').length
      ).to.equal(5);
    });
  });

  it('tells the operator when stopping a run fails', async () => {
    const element = (await fixture(
      html`<flow-execution-view></flow-execution-view>`
    )) as FlowExecutionView;
    (element as any).executionId = 'exec-pending';
    (element as any).execution = {
      id: 'exec-pending',
      flow_id: 'flow-1',
      status: 'RUNNING',
    };
    await element.updateComplete;
    fetchStub.callsFake(
      async () =>
        new Response(JSON.stringify({ detail: 'no' }), { status: 500 })
    );
    try {
      await (element as any).stopExecution();
      const alert = document.body.querySelector('sl-alert');
      expect(alert?.textContent).to.contain(
        'Failed to send command to execution'
      );
      expect((element as any).execution.status).to.equal('RUNNING');
    } finally {
      // Hide rather than remove: a toast takes itself out of the toast stack
      // once hidden, and removing it first makes that cleanup throw in
      // whichever test is running when its timer fires.
      await Promise.all(
        [...document.body.querySelectorAll('sl-alert')].map((node) =>
          (node as HTMLElement & { hide: () => Promise<void> }).hide()
        )
      );
    }
  });
  it('coalesces gaps, ignores reordered events and recovers retained logs with a snapshot', async () => {
    const element = await load('exec-running');
    const state = element as any;
    const live = {
      type: 'agent_log_line',
      timestamp: '2026-10-28T10:00:02Z',
      payload: { line: 'live' },
    };
    state.logs = [live];
    state.realtimeSequence.value = 10;
    fetchStub.resetHistory();
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = input.toString();
      if (url.includes('/lifecycle'))
        return new Response(
          JSON.stringify({
            type: 'snapshot',
            execution_id: 'exec-running',
            seq: 14,
            status: 'STOPPED',
            agent_session_reference: 'run-1',
            stop_confirmed_at: '2026-10-28T10:00:03Z',
          }),
          { status: 200 }
        );
      if (url.includes('/gateway-events'))
        return new Response(
          JSON.stringify({
            logs: [
              {
                type: 'model_gateway_call',
                execution_id: 'exec-running',
                timestamp: '2026-10-28T10:00:01Z',
                payload: { api_usage_id: 'recovered-call', total_tokens: 1 },
              },
            ],
          }),
          { status: 200 }
        );
      if (url.includes('/logs'))
        return new Response(
          JSON.stringify({
            logs: [
              {
                type: 'agent_log_line',
                timestamp: '2026-10-28T10:00:01Z',
                payload: { line: 'recovered' },
              },
              live,
            ],
          }),
          { status: 200 }
        );
      return new Response('{}', { status: 503 });
    });
    for (const seq of [12, 14])
      state.handleWebSocketMessage({
        type: 'agent_log_line',
        execution_id: 'exec-running',
        seq,
        timestamp: '2026-10-28T10:00:02Z',
        payload: { line: 'new' },
      });
    state.handleWebSocketMessage({
      type: 'status_update',
      execution_id: 'exec-running',
      seq: 13,
      payload: { status: 'FAILED' },
    });
    expect(state.execution.status).to.equal('RUNNING');
    await waitUntil(() => state.execution.status === 'STOPPED');
    expect(state.execution.agent_session_reference).to.equal('run-1');
    expect(
      state.gatewayEvents.some(
        (event: any) => event.payload.api_usage_id === 'recovered-call'
      )
    ).to.equal(true);
    const lateGateway = {
      type: 'model_gateway_call',
      execution_id: 'exec-running',
      seq: 13,
      timestamp: '2026-10-28T10:00:02Z',
      payload: { api_usage_id: 'late-call', total_tokens: 2 },
    };
    state.handleWebSocketMessage(lateGateway);
    state.handleWebSocketMessage(lateGateway);
    expect(
      state.gatewayEvents.filter(
        (event: any) => event.payload.api_usage_id === 'late-call'
      )
    ).to.have.length(1);
    const lateTool = {
      type: 'tool_call',
      execution_id: 'exec-running',
      seq: 11,
      timestamp: '2026-10-28T10:00:02Z',
      payload: { tool_name: 'retained-tool' },
    };
    state.handleWebSocketMessage(lateTool);
    state.handleWebSocketMessage(lateTool);
    expect(
      state.liveToolActivityEvents.filter((event: any) => event.seq === 11)
    ).to.have.length(1);
    expect(
      state.logs.filter((log: any) => log.payload?.line === 'live')
    ).to.have.length(1);
    expect(
      state.logs.some((log: any) => log.payload?.line === 'recovered')
    ).to.equal(true);
    expect(
      fetchStub
        .getCalls()
        .filter((call) => call.args[0].toString().includes('/lifecycle'))
    ).to.have.length(1);
    state.applyLifecycleSnapshot({
      type: 'snapshot',
      execution_id: 'exec-running',
      seq: 9,
      status: 'RUNNING',
    });
    expect(state.execution.status).to.equal('STOPPED');
    state.hasMoreLogs = true;
    state.logsSkip = 2;
    state.execution.mcp_usage_logs = [
      {
        timestamp: '2026-10-28T10:00:01Z',
        tool_name: 'stored-tool',
        server_name: 'fixture',
      },
    ];
    await element.loadPreviousLogs();
    expect(
      state.logs.filter((log: any) => log.payload?.line === 'recovered')
    ).to.have.length(1);
    expect(
      state.logs.some(
        (log: any) =>
          log.type === 'mcp_call' && log.payload?.tool_name === 'stored-tool'
      )
    ).to.equal(true);
    expect(state.logsSkip).to.equal(4);
  });
  for (const flush of ['flushLogBuffer', 'stopBufferFlush'] as const) {
    it(`deduplicates live and persisted row identities during ${flush}`, async () => {
      const element = await load('exec-running');
      const state = element as any;
      const retained = {
        execution_id: element.executionId,
        log_id: 'row-a',
        type: 'agent_log_line',
        timestamp: '2026-10-28T10:00:01Z',
        payload: { message: 'retained' },
      };
      const late = {
        execution_id: element.executionId,
        log_id: 'row-a',
        type: 'agent_log_line',
        timestamp: '2026-10-28T10:00:02Z',
        payload: { line: 'retained' },
        seq: 9,
      };
      const fresh = {
        execution_id: element.executionId,
        log_id: 'row-b',
        type: 'agent_log_line',
        timestamp: '2026-10-28T10:00:02Z',
        payload: { line: 'same text' },
      };
      state.logs = [retained];
      state.logBuffer = [late, fresh, fresh, { ...fresh, log_id: 'row-c' }];
      element[flush]();
      expect(state.logs.map((log: any) => log.log_id)).to.deep.equal([
        'row-a',
        'row-b',
        'row-c',
      ]);
      expect(state.logBuffer).to.have.length(0);
    });
  }
});
