import type SlButton from '@shoelace-style/shoelace/dist/components/button/button.js';
import { sendKeys } from '@web/test-runner-commands';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../../../utils/console-preferences';
import { fixture, html, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { Router } from '../../../router';
import { getAccountRuntimeSessionActivityTimeline } from '../../../api';
import {
  beginConsoleSession,
  setConsoleSession,
  settleConsoleSession,
} from '../../../console-session';
import { ConsoleReadCache } from '../../../console-read-cache';
import { priceQuery, sameModelId } from '../model-data';

import { unifiedWebSocketManager } from '../../../services/unified-websocket-manager';
import '../../../setup-tests';
import './ai-model-detail-view';
import type { AIModelDetailView } from './ai-model-detail-view';

describe('AIModelDetailView', () => {
  let fetchStub: sinon.SinonStub;
  let usedByFail = false;
  let usedByBody: {
    agents: { id: string; name: string; agent_kind: string | null }[];
    flows: { id: string; name: string }[];
    truncated: boolean;
  } = { agents: [], flows: [], truncated: false };
  let connectStub: sinon.SinonStub;
  let subscribeStub: sinon.SinonStub;
  let pricingResponse: any;
  let pricingQuote: any;
  let featureFlags: Record<string, boolean>;
  let overrideWrites: { url: string; method: string; body: any }[];
  // A refusal for the delete tests, and a hook that lets the account's price
  // actually change under a successful one.
  let overrideDeleteFailure: { status: number; detail: string } | null;
  let onOverrideDelete: (() => void) | null;
  let modelWrites: { method: string; body: any }[];
  let repriceCalls: any[];
  let repriceResponse: any;
  let modelPayload: any;
  let sessionsGate: Promise<void> | null = null;
  let summaryGate: Promise<void> | null = null;
  let sessionsFail = false;
  let permissions: string[] | null;
  let summaryWithheld: boolean | undefined;
  let hitWithheld: boolean | undefined;
  let ownerFlowBody: any;
  let ownerFlowWrites: any[];

  beforeEach(() => {
    permissions = null;
    summaryWithheld = undefined;
    hitWithheld = undefined;
    ownerFlowBody = {
      applicable: false,
      enabled: false,
      can_manage: false,
      usage: null,
    };
    ownerFlowWrites = [];
    sessionsGate = null;
    summaryGate = null;
    sessionsFail = false;
    modelPayload = {
      id: 'model-1',
      name: 'Claude Sonnet Primary',
      provider_name: 'Anthropic',
      model_identifier: 'claude-sonnet-4',
      has_api_key: true,
      meta_data: {
        gateway: {
          enabled: true,
          url: 'https://gateway.example/openai/v1',
          model_alias: 'preloop/anthropic/claude-sonnet-4',
        },
        managed_agent_id: 'agent-1',
        managed_agent_display_name: 'Mini Claw',
        managed_agent_runtime_principal_id: 'mini-claw-123',
      },
      is_default: true,
      created_at: '2026-03-01T10:00:00Z',
      updated_at: '2026-03-09T18:30:00Z',
    };
    featureFlags = {};
    overrideWrites = [];
    overrideDeleteFailure = null;
    onOverrideDelete = null;
    modelWrites = [];
    repriceCalls = [];
    repriceResponse = {
      submitted_async: false,
      rows_examined: 1284,
      rows_updated: 1120,
      rows_skipped: 164,
      cost_before: 0,
      cost_after: 42.5,
      dry_run: false,
    };
    pricingResponse = {
      ai_model_id: 'model-1',
      model_alias: 'anthropic/claude-sonnet-4',
      provider_name: 'Anthropic',
      source: 'catalog',
      price: {
        input_per_1m: 3,
        output_per_1m: 15,
        cached_input_per_1m: 0.3,
        blended_per_1m: null,
        request_price: null,
      },
      currency: 'USD',
      override_id: null,
      effective_from: null,
      effective_until: null,
      catalog_key: 'anthropic/claude-sonnet-4',
      fetch_supported: false,
      fetch_provider_label: 'Anthropic',
    };
    pricingQuote = {
      ai_model_id: 'model-1',
      provider_name: 'openrouter',
      source_url: 'https://openrouter.ai/api/v1/models',
      model_key: 'anthropic/claude-sonnet-4',
      price: {
        input_per_1m: 2.75,
        output_per_1m: 13.5,
        cached_input_per_1m: 0.28,
        blended_per_1m: null,
        request_price: null,
      },
      currency: 'USD',
      fetched_at: '2026-09-03T09:00:00Z',
    };
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');

    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();

        if (url.includes('/api/v1/ai-models/model-1/pricing/fetch')) {
          return new Response(JSON.stringify(pricingQuote), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        if (url.includes('/api/v1/ai-models/model-1/pricing')) {
          return new Response(JSON.stringify(pricingResponse), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        if (url.includes('/api/v1/billing/cost/reprice/')) {
          return new Response(
            JSON.stringify({
              id: 'job-1',
              status: 'succeeded',
              rows_examined: 10,
              rows_updated: 8,
              rows_skipped: 2,
            })
          );
        }
        if (url.includes('/api/v1/billing/cost/reprice')) {
          repriceCalls.push(init?.body ? JSON.parse(String(init.body)) : null);
          return new Response(JSON.stringify(repriceResponse), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        if (url.includes('/api/v1/billing/cost/pricing-overrides')) {
          const method = (init?.method || 'GET').toUpperCase();
          overrideWrites.push({
            url,
            method,
            body: init?.body ? JSON.parse(String(init.body)) : null,
          });
          if (method === 'DELETE') {
            if (overrideDeleteFailure) {
              return new Response(
                JSON.stringify({ detail: overrideDeleteFailure.detail }),
                {
                  status: overrideDeleteFailure.status,
                  headers: { 'Content-Type': 'application/json' },
                }
              );
            }
            onOverrideDelete?.();
            return new Response(null, { status: 204 });
          }
          return new Response(
            JSON.stringify({
              id: 'override-1',
              ...overrideWrites.at(-1)!.body,
            }),
            {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }
          );
        }

        if (url.startsWith('/api/v1/ai-models/model-1/owner-flow-use')) {
          if ((init?.method || 'GET') === 'PUT') {
            const body = JSON.parse(String(init?.body));
            ownerFlowWrites.push(body);
            ownerFlowBody = {
              ...ownerFlowBody,
              enabled: body.enabled,
              usage: {
                request_count: 3,
                total_tokens: 1200,
                execution_count: 1,
                api_equivalent_cost: 0.42,
              },
            };
          }
          return new Response(JSON.stringify(ownerFlowBody), { status: 200 });
        }
        if (url.startsWith('/api/v1/ai-models/model-1/used-by')) {
          if (usedByFail) return new Response('{}', { status: 500 });
          return new Response(JSON.stringify(usedByBody), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        if (
          url.includes('/api/v1/ai-models/model-1') &&
          !url.includes('/pricing') &&
          !url.includes('/summary') &&
          !url.includes('/runtime-sessions') &&
          !url.includes('/interactions')
        ) {
          const method = (init?.method || 'GET').toUpperCase();
          if (method !== 'GET') {
            modelWrites.push({
              method,
              body: init?.body ? JSON.parse(String(init.body)) : null,
            });
          }
          return new Response(JSON.stringify(modelPayload), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        if (url.startsWith('/api/v1/ai-models/model-1/summary')) {
          if (summaryGate) await summaryGate;
          return new Response(
            JSON.stringify({
              ai_model_id: modelPayload.id,
              model_name: 'Claude Sonnet Primary',
              provider_name: 'Anthropic',
              model_identifier: 'claude-sonnet-4',
              period_start: '2026-02-08T00:00:00Z',
              period_end: '2026-03-09T23:59:59Z',
              total_requests: 18,
              successful_requests: 16,
              failed_requests: 2,
              token_usage: {
                prompt_tokens: 6400,
                completion_tokens: 2100,
                total_tokens: 8500,
              },
              estimated_cost: 1.42,
              cost_withheld: summaryWithheld,
              requests_by_day: [
                {
                  date: '2026-03-08',
                  request_count: 7,
                  estimated_cost: 0.51,
                  total_tokens: 3200,
                },
                {
                  date: '2026-03-09',
                  request_count: 11,
                  estimated_cost: 0.91,
                  total_tokens: 5300,
                },
              ],
              usage_by_session: [],
            }),
            {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }
          );
        }

        if (url.startsWith('/api/v1/ai-models/model-1/runtime-sessions')) {
          if (sessionsGate) await sessionsGate;
          if (sessionsFail) return new Response('{}', { status: 500 });
          return new Response(
            JSON.stringify({
              period_start: '2026-02-08T00:00:00Z',
              period_end: '2026-03-09T23:59:59Z',
              query: null,
              session_source_type: null,
              status: 'all',
              total: 1,
              limit: 10,
              offset: 0,
              items: [
                {
                  id: 'runtime-session-1',
                  session_source_type: 'flow_execution',
                  session_source_id: 'execution-1',
                  session_reference: 'session-abc123',
                  runtime_principal_type: 'flow_execution',
                  runtime_principal_id: 'execution-1',
                  runtime_principal_name: 'Triage Assistant',
                  started_at: '2026-03-09T19:00:00Z',
                  last_activity_at: '2026-03-09T19:15:00Z',
                  ended_at: '2026-03-09T19:20:00Z',
                  flow_id: 'flow-1',
                  flow_name: 'Triage Assistant',
                  flow_execution_id: 'execution-1',
                  latest_model_alias: 'anthropic/claude-sonnet-4',
                  latest_provider_name: 'Anthropic',
                  total_requests: 6,
                  successful_requests: 6,
                  failed_requests: 0,
                  token_usage: {
                    prompt_tokens: 2200,
                    completion_tokens: 700,
                    total_tokens: 2900,
                  },
                  estimated_cost: 0.48,
                  last_request_at: '2026-03-09T19:15:00Z',
                },
              ],
            }),
            {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }
          );
        }

        if (url.startsWith('/api/v1/ai-models/model-1/interactions')) {
          return new Response(
            JSON.stringify({
              period_start: '2026-02-08T00:00:00Z',
              period_end: '2026-03-09T23:59:59Z',
              query: null,
              total: 1,
              limit: 10,
              offset: 0,
              items: [
                {
                  api_usage_id: 'usage-1',
                  timestamp: '2026-03-09T19:15:00Z',
                  status_code: 200,
                  outcome: 'success',
                  endpoint: '/anthropic/v1/messages',
                  method: 'POST',
                  provider_name: 'Anthropic',
                  model_alias: 'anthropic/claude-sonnet-4',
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
                  estimated_cost: 0.12,
                  cost_withheld: hitWithheld,
                  token_usage: {
                    prompt_tokens: 300,
                    completion_tokens: 95,
                    total_tokens: 395,
                  },
                  excerpt:
                    'request.input: Summarize deployment risk response.output_text: Deployment risk summary completed',
                  meta_data: {
                    source: 'gateway_interaction',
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

        if (url.includes('/openai/v1/responses')) {
          return new Response(
            JSON.stringify({
              output: [
                {
                  content: [
                    {
                      text: 'Welcome acknowledged.',
                    },
                  ],
                },
              ],
            }),
            {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }
          );
        }

        if (url.endsWith('/api/v1/features')) {
          return new Response(JSON.stringify({ features: featureFlags }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        if (url.endsWith('/api/v1/ai-models')) {
          return new Response(JSON.stringify([]), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        if (url.includes('/api/v1/budget/policies')) {
          return new Response(JSON.stringify([]), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        if (url.includes('/api/v1/users')) {
          return new Response(
            JSON.stringify({
              users: [],
              total: 0,
              skip: 0,
              limit: 100,
            }),
            {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }
          );
        }

        if (url.includes('/api/v1/auth/users/me')) {
          return new Response(
            JSON.stringify({
              id: 'member',
              account_id: 'account',
              permissions,
            }),
            {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }
          );
        }

        if (url.includes('/api/v1/agents')) {
          return new Response(
            JSON.stringify({
              items: [],
              total: 0,
            }),
            {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            }
          );
        }

        if (
          url.includes(
            '/api/v1/runtime-sessions/runtime-session-1/gateway-events'
          )
        ) {
          return new Response(JSON.stringify({ logs: [] }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        if (
          url.includes('/api/v1/runtime-sessions/runtime-session-1/activity')
        ) {
          return new Response(JSON.stringify({ items: [] }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        return new Response(
          JSON.stringify({ detail: `Unhandled request: ${url}` }),
          {
            status: 500,
            headers: { 'Content-Type': 'application/json' },
          }
        );
      }
    );

    connectStub = sinon.stub(unifiedWebSocketManager, 'connect').resolves();
    subscribeStub = sinon
      .stub(unifiedWebSocketManager, 'subscribe')
      .callsFake(() => () => undefined);
  });

  afterEach(() => {
    fetchStub.restore();
    connectStub.restore();
    subscribeStub.restore();
    localStorage.clear();
  });

  it('keeps interaction text and counters when an old reply lacks a cost decision', async () => {
    permissions = ['view_ai_models'];
    const el = await fixture<AIModelDetailView>(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    );
    await waitUntil(() => !!el['interactions']);
    await el.updateComplete;
    const root = el.shadowRoot!;
    expect(root.querySelector('.interaction-excerpt')?.textContent).to.contain(
      'Summarize'
    );
    expect(root.querySelector('.interaction-row')?.textContent).to.contain(
      '395 tokens'
    );
    expect(root.querySelectorAll('[title="Spend withheld"]').length).to.equal(
      4
    );
    for (const value of ['$1.42', '$0.51', '$0.12']) {
      expect(root.innerHTML).not.to.contain(value);
    }
  });

  it('applies a model refusal to a legacy session page already on screen', async () => {
    const el = await fixture<AIModelDetailView>(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    );
    const metrics = (): string =>
      el
        .shadowRoot!.querySelector('preloop-session-observer')
        ?.shadowRoot?.querySelector('session-list-panel')
        ?.shadowRoot?.querySelector('.metric-row')?.textContent ?? '';
    await waitUntil(() => !!el['interactions'] && metrics().includes('$0.48'));
    hitWithheld = true;
    await el['loadInteractions']();
    await waitUntil(() => metrics().includes('Withheld'));
    expect(metrics()).to.include('6 requests');
    expect(metrics()).not.to.include('$');
    hitWithheld = false;
    summaryWithheld = true;
    await el['loadData']({ preserveLoadingState: true });
    await waitUntil(() => !el['interactionsLoading']);
    expect(metrics()).to.include('Withheld');
    expect(metrics()).not.to.include('$');
  });

  it('applies either model veto across already loaded daily and search amounts', async () => {
    const el = await fixture<AIModelDetailView>(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    );
    await waitUntil(() => !!el['interactions']);
    await el.updateComplete;
    expect(el.shadowRoot!.textContent).to.contain('$1.42');
    hitWithheld = true;
    await el['loadInteractions']();
    await el.updateComplete;
    expect(el.shadowRoot!.innerHTML).not.to.contain('$1.42');
    expect(el.shadowRoot!.innerHTML).not.to.contain('$0.51');
    hitWithheld = false;
    summaryWithheld = true;
    await el['loadData']({ preserveLoadingState: true });
    await waitUntil(() => !el['interactionsLoading']);
    await el.updateComplete;
    expect(el.shadowRoot!.innerHTML).not.to.contain('$0.12');
    expect(
      el.shadowRoot!.querySelectorAll('[title="Spend withheld"]').length
    ).to.equal(4);
  });

  it('shows executor eligibility and the opt-in remediation in Details', async () => {
    modelPayload.executor_eligibility = {
      hosted: {
        eligible: false,
        reason: 'subscription_flow_opt_in_required',
        message: 'Enable Use from my flows.',
      },
      private_runner_host: { eligible: true, message: 'Use your bound login.' },
    };
    const element = await fixture<AIModelDetailView>(
      html`<ai-model-detail-view modelId="model-1"></ai-model-detail-view>`
    );
    await waitUntil(
      () => !!element.shadowRoot?.querySelector('[data-executor-eligibility]')
    );
    const text = element.shadowRoot!.querySelector(
      '[data-executor-eligibility]'
    )!.textContent!;
    expect(text).to.include('Hosted flows');
    expect(text).to.include('Not eligible');
    expect(text).to.include('Enable Use from my flows.');
    expect(text).to.include('Private runner with host profile');
    expect(text).to.include('Eligible');
  });

  it('suggests a provider preference on an unpinned OpenRouter model', async () => {
    modelPayload.provider_name = 'openrouter';
    modelPayload.model_identifier = 'example/model-flash';
    const element = (await fixture(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    )) as AIModelDetailView;
    const root = element.shadowRoot!;
    await waitUntil(
      () => root.querySelector('[data-testid="model-structured-result-hint"]'),
      'structured-result hint did not render',
      { timeout: 5000 }
    );
    const hint = root.querySelector(
      '[data-testid="model-structured-result-hint"]'
    )!;
    expect(hint.textContent).to.contain('provider preference');
    expect(hint.textContent).to.not.contain('require_parameters');
    expect(hint.querySelector('a')!.getAttribute('href')).to.contain(
      '#structured-results-and-upstream-providers'
    );
  });

  it('shows the saved route separately from OpenRouter account policy', async () => {
    Object.assign(modelPayload, {
      provider_name: 'openrouter',
      api_endpoint: 'https://private@openrouter.ai/api?token=private',
      credentials_secret_id: 'private-id',
      route: {
        requested_model: 'vendor/model',
        credential_source: 'account',
        credential_reference: 'cred-0123456789abcdef0123',
        endpoint_host: 'openrouter.ai',
        openrouter: true,
        openrouter_preferences: {
          only: ['provider-a'],
          allow_fallbacks: false,
        },
      },
    });
    const element = await fixture(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    );
    const route = () => element.shadowRoot!.querySelector('[data-model-route]');
    await waitUntil(route);
    const text = route()!.textContent!;
    for (const value of [
      'vendor/model',
      'openrouter.ai',
      'Your account',
      'cred-0123456789abcdef0123',
      'provider-a',
      'allow fallbacks',
      'false',
      'cannot see your OpenRouter account policy',
    ]) {
      expect(text).to.contain(value);
    }
    expect(text).not.to.contain('private');
  });

  function configureCodexRoute(): void {
    Object.assign(modelPayload, {
      provider_name: 'openai-codex',
      credential_type: 'oauth_openai_codex',
      api_endpoint: 'https://chatgpt.com/backend-api/codex',
      endpoint_type: 'direct',
      runner_id: null,
      route: {
        requested_model: 'example',
        credential_source: 'account',
        openrouter: false,
      },
    });
  }

  it('offers a content-free route check only on an eligible Codex model', async () => {
    configureCodexRoute();
    for (const [alias, enabled, expected] of [
      ['openai/example', true, 'openai/example'],
      ['unsafe $(example)', true, 'ALIAS'],
      ['openai/example', false, null],
    ] as const) {
      modelPayload.meta_data.gateway = { enabled, model_alias: alias };
      const el = await fixture(
        html`<ai-model-detail-view
          .modelId=${'model-1'}
        ></ai-model-detail-view>`
      );
      await waitUntil(() => el.shadowRoot!.querySelector('[data-model-route]'));
      const hint = el.shadowRoot!.querySelector('[data-private-review]');
      if (!expected) {
        expect(hint).to.equal(null);
        continue;
      }
      expect(hint!.querySelector('code')!.textContent).to.equal(
        `preloop models private-review-preflight ${expected} --credential-file /absolute/path/to/permission_hook.json`
      );
      expect(hint!.textContent).to.contain('store: false');
    }
  });

  it('limits New pricing preflight to direct account routes with the saved alias', async () => {
    setNewConsoleForTest(true);
    try {
      for (const changes of [
        {},
        { endpoint_type: 'runner' },
        { runner_id: 'runner' },
        { is_shared: true },
        { is_built_in: true },
      ]) {
        configureCodexRoute();
        Object.assign(
          modelPayload,
          { is_shared: false, is_built_in: false },
          changes
        );
        modelPayload.meta_data.gateway.model_alias = 'openai/saved';
        setConsoleSession({
          enabled: true,
          permissions: ['view_ai_models'],
          cache: new ConsoleReadCache({
            person: 'member',
            effectivePerson: 'member',
            account: 'account',
            scope: 'own',
            accessRevision: '1',
          }),
        });
        const el = await fixture<AIModelDetailView>(
          html`<ai-model-detail-view
            .modelId=${'model-1'}
          ></ai-model-detail-view>`
        );
        const root = el.shadowRoot!;
        await waitUntil(() => !!root.querySelector('[data-model-route]'));
        expect(root.querySelector('.page-tabs')).to.exist;
        const hint = root.querySelector('[data-private-review]');
        if (Object.keys(changes).length) expect(!!hint).to.equal(false);
        else
          expect(hint?.querySelector('code')?.textContent).to.contain(
            'private-review-preflight openai/saved '
          );
        el.remove();
      }
      expect(modelWrites).to.be.empty;
    } finally {
      setConsoleSession(null);
      resetConsolePreferencesForTest();
    }
  });

  it('does not suggest a preference when pinned or not on OpenRouter', async () => {
    for (const payload of [
      {
        provider_name: 'openrouter',
        model_parameters: { provider: { only: ['provider-a'] } },
      },
      { provider_name: 'Anthropic', model_parameters: null },
    ]) {
      Object.assign(modelPayload, payload);
      const element = (await fixture(
        html`<ai-model-detail-view
          .modelId=${'model-1'}
        ></ai-model-detail-view>`
      )) as AIModelDetailView;
      const root = element.shadowRoot!;
      await waitUntil(
        () => root.querySelector('[data-model-details]'),
        'details did not render',
        { timeout: 5000 }
      );
      expect(root.querySelector('[data-testid="model-structured-result-hint"]'))
        .to.not.exist;
    }
  });

  it('shows the flow opt-in only to the subscription owner and saves it', async () => {
    modelPayload.provider_name = 'openai-codex';
    ownerFlowBody = {
      applicable: true,
      enabled: false,
      can_manage: true,
      usage: {
        request_count: 0,
        total_tokens: 0,
        execution_count: 0,
        api_equivalent_cost: 0,
      },
    };
    const element = (await fixture(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    )) as AIModelDetailView;
    const root = element.shadowRoot!;
    await waitUntil(
      () => root.querySelector('[data-testid="owner-flow-use"]'),
      'owner opt-in card did not render',
      { timeout: 5000 }
    );
    const note = root.querySelector('[data-testid="owner-flow-use-note"]')!;
    expect(note.textContent).to.contain("use this subscription's quota");
    expect(note.textContent).to.contain('OpenAI recommends API keys');
    expect(note.querySelector('a')!.getAttribute('href')).to.contain(
      'model-routing'
    );
    const toggle = root.querySelector(
      '[data-testid="owner-flow-use"] sl-switch'
    ) as any;
    expect(toggle.checked).to.equal(false);
    toggle.checked = true;
    toggle.dispatchEvent(new Event('sl-change'));
    await waitUntil(
      () => root.querySelector('[data-testid="owner-flow-use-usage"]'),
      'usage line did not render after enabling',
      { timeout: 5000 }
    );
    expect(ownerFlowWrites).to.deep.equal([{ enabled: true }]);
    expect(
      root.querySelector('[data-testid="owner-flow-use-usage"]')!.textContent
    ).to.contain('Used by your flows');
  });

  it('hides the flow opt-in from users who do not own the subscription', async () => {
    ownerFlowBody = {
      applicable: true,
      enabled: true,
      can_manage: false,
      usage: null,
    };
    const element = (await fixture(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    )) as AIModelDetailView;
    const root = element.shadowRoot!;
    await waitUntil(
      () => root.querySelector('[data-model-settings]'),
      'settings did not render',
      { timeout: 5000 }
    );
    await element.updateComplete;
    expect(root.querySelector('[data-testid="owner-flow-use"]')).to.not.exist;
  });

  it('keeps built-in details read-only even for account admins', async () => {
    modelPayload.is_built_in = true;
    featureFlags.model_price_overrides = true;
    const element = (await fixture(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    )) as AIModelDetailView;
    await waitUntil(() => !(element as any).loading);
    await element.updateComplete;
    expect(element.shadowRoot?.textContent).to.contain('Built-in');
    const actions = element.shadowRoot?.querySelector(
      'resource-actions'
    ) as HTMLElement & { actions: unknown[] };
    expect(actions.actions).to.deep.equal([]);
    expect((element as any).canEditPrice).to.equal(false);
    expect(
      element.shadowRoot?.querySelector('[data-testid="edit-price"]')
    ).to.equal(null);
    (element as any).openEditModal();
    (element as any).openDeleteConfirm();
    expect((element as any).isEditModalOpen).to.equal(false);
    expect((element as any).isDeleteConfirmOpen).to.equal(false);
  });

  it('renders usage while sessions are pending without mounting a duplicate observer fetch', async () => {
    let release!: () => void;
    sessionsGate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const el = await fixture<AIModelDetailView>(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    );
    try {
      await waitUntil(
        () => !!(el as any).summary && !(el as any).summaryLoading
      );
      await el.updateComplete;
      expect(el.shadowRoot!.textContent).to.include('Claude Sonnet Primary');
      expect(el.shadowRoot!.textContent).to.include('Usage summary');
      expect(el.shadowRoot!.textContent).to.include('Loading model sessions');
      expect(el.shadowRoot!.querySelector('preloop-session-observer')).not.to
        .exist;
    } finally {
      release();
    }
    await waitUntil(() => !(el as any).sessionsLoading);
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('preloop-session-observer')).to.exist;
  });

  it('requests interactions only after the summary resolves', async () => {
    let releaseSummary!: () => void;
    summaryGate = new Promise<void>((resolve) => {
      releaseSummary = resolve;
    });
    const el = await fixture<AIModelDetailView>(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    );
    const interactionCalls = () =>
      fetchStub
        .getCalls()
        .filter((call) => String(call.args[0]).includes('/interactions'));
    try {
      await waitUntil(() =>
        fetchStub
          .getCalls()
          .some((call) => String(call.args[0]).includes('/summary'))
      );
      await el.updateComplete;
      // The summary request is still open. Interactions must not start.
      expect(interactionCalls()).to.have.length(0);
      expect((el as any).summary).to.equal(null);
    } finally {
      releaseSummary();
    }
    await waitUntil(
      () => interactionCalls().length > 0 && !!(el as any).summary
    );
  });

  it('keeps usage and interactions when sessions fail', async () => {
    sessionsFail = true;
    const el = await fixture<AIModelDetailView>(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    );
    await waitUntil(
      () =>
        !!(el as any).sessionsError &&
        !!(el as any).summary &&
        !!(el as any).interactions
    );
    await el.updateComplete;
    expect((el as any).summary.total_requests).to.equal(18);
    expect((el as any).interactions.items).to.have.length(1);
    expect(el.shadowRoot!.querySelector('preloop-session-observer')).not.to
      .exist;
  });

  it('lists configured agents and flows apart from observed traffic', async () => {
    usedByBody = {
      agents: [
        { id: 'agent-9', name: 'Configured agent', agent_kind: 'codex' },
      ],
      flows: [{ id: 'flow-9', name: 'Configured flow' }],
      truncated: false,
    };
    try {
      const element = (await fixture(
        html`<ai-model-detail-view
          .modelId=${'model-1'}
        ></ai-model-detail-view>`
      )) as AIModelDetailView;
      const root = element.shadowRoot!;
      await waitUntil(
        () => root.querySelector('[data-testid="model-observed"]'),
        'observed usage did not render',
        { timeout: 5000 }
      );
      const card = root.querySelector('[data-testid="model-used-by"]')!;
      expect(card.textContent).to.contain('1 agent');
      expect(card.querySelector('a[href="/console/agents/agent-9"]')).to.exist;
      expect(card.querySelector('a[href="/console/flows/flow-9"]')).to.exist;
      const observed = root.querySelector('[data-testid="model-observed"]')!;
      expect(observed.textContent).to.contain('Observed, not configured');
      // The session's flow called the model but is not configured to.
      expect(observed.querySelector('a[href*="/console/flows/flow-1"]')).to
        .exist;
      expect(observed.querySelector('a[href*="flow-9"]')).to.not.exist;
    } finally {
      usedByBody = { agents: [], flows: [], truncated: false };
    }
  });

  it("drops the previous model's consumers when navigating to another model", async () => {
    usedByBody = {
      agents: [
        { id: 'agent-9', name: 'Configured agent', agent_kind: 'codex' },
      ],
      flows: [],
      truncated: false,
    };
    try {
      const element = (await fixture(
        html`<ai-model-detail-view
          .modelId=${'model-1'}
        ></ai-model-detail-view>`
      )) as AIModelDetailView;
      const root = element.shadowRoot!;
      const card = () =>
        root.querySelector('[data-testid="model-used-by"]')?.textContent || '';
      await waitUntil(() => card().includes('Configured agent'), undefined, {
        timeout: 5000,
      });
      await waitUntil(() => !(element as any).loading);
      // The next model never answers, so whatever shows is left over.
      fetchStub
        .withArgs(
          sinon.match((url: unknown) => String(url).includes('model-2'))
        )
        .returns(new Promise(() => {}));
      const rest = sinon.spy((element as any).liveReads, 'reset');
      element.onBeforeEnter({ params: { modelId: 'model-1' } });
      expect(rest.called).to.equal(false);
      element.onBeforeEnter({ params: { modelId: 'model-2' } });
      // The rest after a slow read of the first model does not carry over.
      expect(rest.called).to.equal(true);
      await element.updateComplete;
      expect(card()).to.not.contain('Configured agent');
      expect(root.querySelector('[data-testid="model-observed"]')).to.not.exist;
    } finally {
      usedByBody = { agents: [], flows: [], truncated: false };
    }
  });

  it('says how to configure a model nothing uses, and retries a failed read', async () => {
    usedByFail = true;
    try {
      const element = (await fixture(
        html`<ai-model-detail-view
          .modelId=${'model-1'}
        ></ai-model-detail-view>`
      )) as AIModelDetailView;
      const root = element.shadowRoot!;
      await waitUntil(
        () =>
          root.querySelector('[data-testid="model-used-by"] [role="alert"]'),
        'used-by error did not render',
        { timeout: 5000 }
      );
      usedByFail = false;
      (
        root.querySelector(
          '[data-testid="model-used-by"] [role="alert"] a'
        ) as HTMLAnchorElement
      ).click();
      await waitUntil(
        () =>
          root
            .querySelector('[data-testid="model-used-by"]')
            ?.textContent?.includes('No agent or flow is configured'),
        'empty used-by did not render',
        { timeout: 5000 }
      );
    } finally {
      usedByFail = false;
    }
  });

  it('puts usage before the Settings section with budget and pricing (#1692)', async () => {
    const element = (await fixture(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    )) as AIModelDetailView;
    await waitUntil(() => !(element as any).loading, 'did not load', {
      timeout: 5000,
    });
    await element.updateComplete;
    const root = element.shadowRoot!;
    const settings = root.querySelector('[data-model-settings]');
    expect(settings).to.exist;
    expect(settings!.querySelector('budget-policy-editor')).to.exist;
    expect(settings!.querySelector('#pricing')).to.exist;
    // Identifiers and credentials are reference: they sit with the settings.
    expect(settings!.querySelector('[data-model-details]')).to.exist;
    const usage = Array.from(root.querySelectorAll('.model-title')).find(
      (node) => node.textContent?.trim() === 'Usage summary'
    );
    expect(usage).to.exist;
    expect(
      usage!.compareDocumentPosition(settings!) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).to.not.equal(0);
  });

  it('keeps request facts in model sessions when the server withholds cost', async () => {
    fetchStub
      .withArgs(sinon.match(/ai-models\/model-1\/runtime-sessions/))
      .callsFake(
        async () =>
          new Response(
            JSON.stringify({
              items: [
                {
                  id: 'session-one',
                  title: 'Review',
                  total_requests: 3,
                  token_usage: {
                    prompt_tokens: 80,
                    completion_tokens: 20,
                    total_tokens: 100,
                  },
                  estimated_cost: 1.25,
                  cost_withheld: true,
                },
              ],
            })
          )
      );
    const el = await fixture<AIModelDetailView>(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    );
    const metrics = (): string =>
      el
        .shadowRoot!.querySelector('preloop-session-observer')
        ?.shadowRoot?.querySelector('session-list-panel')
        ?.shadowRoot?.querySelector('.metric-row')?.textContent ?? '';
    await waitUntil(() => metrics().includes('3 requests'));
    expect(metrics()).to.contain('Withheld');
    expect(metrics()).not.to.contain('$');
  });

  it('renders model observability summary, sessions, and interactions', async () => {
    const element = (await fixture(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    )) as AIModelDetailView;

    await waitUntil(
      () =>
        element.shadowRoot?.querySelector('.summary-strip') &&
        element.shadowRoot?.querySelector('preloop-session-observer') &&
        element.shadowRoot?.querySelector('a[href="/console/agents/agent-1"]'),
      'AI model data did not finish rendering',
      { timeout: 5000 }
    );
    await element.updateComplete;

    const content = element.shadowRoot?.textContent || '';
    expect(content).to.contain('Claude Sonnet Primary');
    // The card is named for what it holds, not for a product feature.
    expect(content).to.contain('Details');
    expect(content).to.not.contain('Model Observability');
    expect(content).to.contain('Anthropic');
    expect(content).to.contain('claude-sonnet-4');
    expect(content).to.contain('preloop/anthropic/claude-sonnet-4');
    expect(content).to.contain('Mini Claw');
    expect(content).to.contain('Try through the gateway');
    expect(content).to.contain('18');
    expect(content).to.contain('$1.42');
    expect(content).to.contain('8.5K');
    expect(content).to.contain('Session observer');

    const observer = element.shadowRoot?.querySelector(
      'preloop-session-observer'
    );
    expect(observer).to.exist;

    const agentLink = element.shadowRoot?.querySelector(
      'a[href="/console/agents/agent-1"]'
    );
    expect(agentLink).to.not.equal(null);

    const summaryCall = fetchStub
      .getCalls()
      .find((call) =>
        String(call.args[0]).startsWith('/api/v1/ai-models/model-1/summary')
      );
    const sessionsCall = fetchStub
      .getCalls()
      .find((call) =>
        String(call.args[0]).startsWith(
          '/api/v1/ai-models/model-1/runtime-sessions'
        )
      );
    const interactionsCall = fetchStub
      .getCalls()
      .find((call) =>
        String(call.args[0]).startsWith(
          '/api/v1/ai-models/model-1/interactions'
        )
      );

    expect(summaryCall).to.not.equal(undefined);
    expect(String(summaryCall?.args[0])).to.contain('start_date=');
    expect(String(summaryCall?.args[0])).to.contain('end_date=');
    expect(sessionsCall).to.not.equal(undefined);
    expect(String(sessionsCall?.args[0])).to.contain('limit=10');
    expect(interactionsCall).to.not.equal(undefined);
    expect(String(interactionsCall?.args[0])).to.contain('limit=10');
    expect(connectStub.callCount).to.be.at.least(1);
    expect(subscribeStub.callCount).to.be.at.least(4);
  });

  it('keeps the gateway URL when it enables gateway routing', async () => {
    // A model onboarded by `preloop agents onboard` carries the gateway URL
    // its runtime can actually reach. Re-enabling routing from the console
    // used to rewrite the gateway block from scratch and drop that URL, after
    // which the server fell back to a default host and every model call from
    // that model 404'd.
    modelPayload.meta_data.gateway = {
      enabled: false,
      url: 'https://gateway.example/openai/v1',
      transport_mode: 'preloop_gateway',
    };

    const element = (await fixture(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    )) as AIModelDetailView;
    // The model can load before the profile enables the routing button.
    await waitUntil(
      () =>
        !element['loading'] &&
        element['editPermissions'].allows('edit_ai_models'),
      'AI model or edit permission did not become available',
      { timeout: 5000 }
    );

    await (element as any).enableGatewayRouting();

    const write = modelWrites.find((entry) => entry.method === 'PUT');
    expect(write).to.not.equal(undefined);
    expect(write?.body.meta_data.gateway).to.deep.equal({
      enabled: true,
      url: 'https://gateway.example/openai/v1',
      transport_mode: 'preloop_gateway',
      provider_adapter: 'preloop',
      model_alias: 'anthropic/claude-sonnet-4',
    });
  });

  it('leaves the gateway URL absent when the model never had one', async () => {
    // Nothing is invented for a model without a URL: the server picks the
    // right in-cluster or public gateway for the deployment it runs in.
    modelPayload.meta_data.gateway = { enabled: false };

    const element = (await fixture(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    )) as AIModelDetailView;
    await waitUntil(
      () => !(element as any).loading,
      'AI model detail view did not finish loading',
      { timeout: 5000 }
    );

    await (element as any).enableGatewayRouting();

    const write = modelWrites.find((entry) => entry.method === 'PUT');
    expect(write?.body.meta_data.gateway).to.not.have.property('url');
  });

  it('sends a test request through the gateway', async () => {
    const element = (await fixture(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    )) as AIModelDetailView;

    await waitUntil(
      () => !(element as any).loading,
      'AI model detail view did not finish loading',
      { timeout: 5000 }
    );
    await element.updateComplete;

    localStorage.setItem('accessToken', 'test-access-token');
    await (element as any).runValidationPrompt();

    await waitUntil(
      () =>
        fetchStub
          .getCalls()
          .some((call) =>
            String(call.args[0]).includes('/openai/v1/responses')
          ),
      'Gateway request was not sent',
      { timeout: 5000 }
    );
    await element.updateComplete;

    const requestCall = fetchStub
      .getCalls()
      .find((call) => String(call.args[0]).includes('/openai/v1/responses'));
    expect(requestCall).to.not.equal(undefined);
    expect(requestCall?.args[1]).to.deep.include({ method: 'POST' });
    expect(String((requestCall?.args[1] as RequestInit)?.body)).to.contain(
      'preloop/anthropic/claude-sonnet-4'
    );
    expect(element.shadowRoot?.textContent || '').to.contain(
      'Welcome acknowledged.'
    );
  });

  it('surfaces the upstream provider error from an OpenAI-shaped error body', async () => {
    const element = (await fixture(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    )) as AIModelDetailView;

    await waitUntil(
      () => !(element as any).loading,
      'AI model detail view did not finish loading',
      { timeout: 5000 }
    );
    await element.updateComplete;

    // Real staging failure: the gateway relays the scrubbed upstream message
    // in an OpenAI-error-shaped body. The UI must show it, not the generic
    // "Failed to run model request".
    fetchStub
      .withArgs(
        sinon.match((value: any) =>
          String(value).includes('/openai/v1/responses')
        )
      )
      .callsFake(
        async () =>
          new Response(
            JSON.stringify({
              error: {
                message:
                  'litellm.NotFoundError: OpenrouterException - No allowed providers are available for the selected model.',
                type: 'not_found_error',
                code: '404',
              },
            }),
            { status: 404, headers: { 'Content-Type': 'application/json' } }
          )
      );

    localStorage.setItem('accessToken', 'test-access-token');
    await (element as any).runValidationPrompt();
    await element.updateComplete;

    const message = (element as any).validationError as string;
    expect(message).to.contain('No allowed providers');
    // No endpoint URLs or key-shaped material may leak into the UI message.
    expect(message).to.not.contain('http://');
    expect(message).to.not.contain('https://');
    expect(message).to.not.match(/sk-[A-Za-z0-9]/);
  });

  it('opens the shared edit dialog from the header Edit action', async () => {
    const element = (await fixture(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    )) as AIModelDetailView;

    await waitUntil(
      () => !(element as any).loading,
      'AI model detail view did not finish loading',
      { timeout: 5000 }
    );
    await element.updateComplete;

    const actions = element.shadowRoot?.querySelector('resource-actions');
    expect(actions).to.exist;
    const clickable = Array.from(
      actions!.shadowRoot?.querySelectorAll('sl-button, sl-menu-item') || []
    ).find((el) => (el.textContent || '').includes('Edit'));
    expect(clickable).to.exist;
    (clickable as HTMLElement).click();
    await element.updateComplete;

    const modal = element.shadowRoot?.querySelector(
      'add-ai-model-modal'
    ) as HTMLElement & { open: boolean; model: { id?: string } | null };
    expect(modal).to.exist;
    expect(modal.open).to.equal(true);
    expect(modal.model?.id).to.equal('model-1');
  });

  it('opens a delete confirmation from the header Delete action', async () => {
    const element = (await fixture(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    )) as AIModelDetailView;

    await waitUntil(
      () => !(element as any).loading,
      'AI model detail view did not finish loading',
      { timeout: 5000 }
    );
    await element.updateComplete;

    const actions = element.shadowRoot?.querySelector('resource-actions');
    const clickable = Array.from(
      actions!.shadowRoot?.querySelectorAll('sl-button, sl-menu-item') || []
    ).find((el) => (el.textContent || '').includes('Delete'));
    expect(clickable).to.exist;
    (clickable as HTMLElement).click();
    await element.updateComplete;

    expect((element as any).isDeleteConfirmOpen).to.equal(true);
    const dialog = element.shadowRoot?.querySelector('sl-dialog');
    expect(dialog).to.exist;
    expect(dialog?.getAttribute('label') || (dialog as any).label).to.contain(
      'Delete model'
    );
  });

  /** The server refuses the first delete with its own counts, then accepts. */
  function stubRefusingDelete(refusal: Record<string, unknown>): string[] {
    const deletes: string[] = [];
    fetchStub
      .withArgs(
        sinon.match((url: unknown) =>
          String(url).startsWith('/api/v1/ai-models/model-1')
        ),
        sinon.match.has('method', 'DELETE')
      )
      .callsFake(async (input: RequestInfo | URL) => {
        const url = String(input);
        deletes.push(url);
        if (url.endsWith('force=true'))
          return new Response(null, { status: 204 });
        return new Response(
          JSON.stringify({ detail: { code: 'model_in_use', ...refusal } }),
          { status: 409, headers: { 'Content-Type': 'application/json' } }
        );
      });
    return deletes;
  }

  it('names the flows a delete would orphan and forces only after that', async () => {
    usedByBody = {
      agents: [],
      flows: [{ id: 'flow-9', name: 'Review flow' }],
      truncated: false,
    };
    sinon.stub(Router, 'go');
    try {
      const element = (await fixture(
        html`<ai-model-detail-view
          .modelId=${'model-1'}
        ></ai-model-detail-view>`
      )) as AIModelDetailView;
      const root = element.shadowRoot!;
      await waitUntil(
        () => (element as any).usedBy?.flows.length === 1,
        'used-by did not load',
        { timeout: 5000 }
      );
      (element as any).isDeleteConfirmOpen = true;
      element.requestUpdate();
      await element.updateComplete;
      const consumers = root.querySelector(
        '[data-testid="delete-model-consumers"]'
      )!;
      expect(consumers.textContent).to.contain('Used by 1 flow');
      expect(root.querySelector('sl-dialog a[href="/console/flows/flow-9"]')).to
        .exist;

      const deletes = stubRefusingDelete({
        message: '3 enabled flows still use this model.',
        flow_count: 3,
        disabled_flow_count: 0,
        flows: [{ id: 'flow-9', name: 'Review flow' }],
      });
      await (element as any).confirmDelete();
      await element.updateComplete;
      // The server's count wins over the visible list.
      expect(
        root.querySelector('[data-testid="delete-model-consumers"]')!
          .textContent
      ).to.contain('Used by 3 flows');
      expect((element as any).isDeleteConfirmOpen).to.equal(true);
      await (element as any).confirmDelete();
      expect(deletes).to.deep.equal([
        '/api/v1/ai-models/model-1',
        '/api/v1/ai-models/model-1?force=true',
      ]);
    } finally {
      usedByBody = { agents: [], flows: [], truncated: false };
      (Router.go as sinon.SinonStub).restore();
    }
  });

  it('tells enabled flows from disabled ones and forces only for enabled', async () => {
    usedByBody = {
      agents: [],
      flows: [
        { id: 'flow-9', name: 'Live flow', is_enabled: true } as any,
        { id: 'flow-8', name: 'Paused flow', is_enabled: false } as any,
      ],
      truncated: false,
    };
    (usedByBody as any).enabled_flow_count = 1;
    (usedByBody as any).disabled_flow_count = 1;
    sinon.stub(Router, 'go');
    try {
      const element = (await fixture(
        html`<ai-model-detail-view
          .modelId=${'model-1'}
        ></ai-model-detail-view>`
      )) as AIModelDetailView;
      const root = element.shadowRoot!;
      await waitUntil(
        () => (element as any).usedBy?.flows.length === 2,
        'used-by did not load',
        { timeout: 5000 }
      );
      await element.updateComplete;
      expect(
        root.querySelector('[data-testid="model-used-by"]')!.textContent
      ).to.contain('1 enabled flow · 1 disabled');
      (element as any).isDeleteConfirmOpen = true;
      element.requestUpdate();
      await element.updateComplete;
      const consumers = root.querySelector(
        '[data-testid="delete-model-consumers"]'
      )!;
      expect(consumers.textContent).to.contain('Used by 1 flow');
      expect(root.querySelector('sl-dialog a[href="/console/flows/flow-8"]')).to
        .not.exist;
      expect(
        root.querySelector('[data-testid="delete-model-disabled"]')!.textContent
      ).to.contain('1 disabled flow');

      // Only disabled flows remain: the server accepts the first delete.
      const deletes: string[] = [];
      fetchStub
        .withArgs(
          sinon.match((url: unknown) =>
            String(url).startsWith('/api/v1/ai-models/model-1')
          ),
          sinon.match.has('method', 'DELETE')
        )
        .callsFake(async (input: RequestInfo | URL) => {
          deletes.push(String(input));
          return new Response(null, { status: 204 });
        });
      await (element as any).confirmDelete();
      expect(deletes).to.deep.equal(['/api/v1/ai-models/model-1']);
    } finally {
      usedByBody = { agents: [], flows: [], truncated: false };
      (Router.go as sinon.SinonStub).restore();
    }
  });

  it('states when the stored login expires and was last refreshed', async () => {
    modelPayload = {
      ...modelPayload,
      has_api_key: true,
      credentials_expires_at: '2026-12-01T12:00:00Z',
      credentials_last_verified_at: '2026-11-13T09:00:00Z',
    };
    const element = (await fixture(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    )) as AIModelDetailView;
    await waitUntil(
      () =>
        element.shadowRoot!.querySelector(
          '[data-testid="credential-lifetime"]'
        ),
      'credential lifetime did not render',
      { timeout: 5000 }
    );
    const text = element.shadowRoot!.querySelector(
      '[data-testid="credential-lifetime"]'
    )!.textContent!;
    expect(text).to.contain('Login expires');
    expect(text).to.contain('Last refreshed');
  });

  it('warns when a dedicated Claude token is within fourteen days of expiry', async () => {
    modelPayload = {
      ...modelPayload,
      has_api_key: true,
      credentials_setup_token: true,
      credentials_expires_at: new Date(Date.now() + 2 * 86400000).toISOString(),
    };
    const element = (await fixture(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    )) as AIModelDetailView;
    await waitUntil(
      () => !(element as any).loading,
      'model detail did not finish loading'
    );
    const warning = () =>
      element.shadowRoot!.querySelector(
        '[data-testid="setup-token-expiry-warning"]'
      );
    expect(warning()?.textContent).to.contain('expires soon');
    expect(warning()?.querySelector('code')?.textContent).to.contain(
      '--setup-token'
    );
    (element as any).model = {
      ...(element as any).model,
      credentials_setup_token: false,
    };
    await element.updateComplete;
    expect(warning()).to.not.exist;
    (element as any).model = {
      ...(element as any).model,
      credentials_setup_token: true,
      credentials_expires_at: new Date(
        Date.now() + 15 * 86400000
      ).toISOString(),
    };
    await element.updateComplete;
    expect(warning()).to.not.exist;
  });

  it('sets the header Delete apart as an outline action', async () => {
    const element = (await fixture(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    )) as AIModelDetailView;
    await waitUntil(
      () => !(element as any).loading,
      'AI model detail view did not finish loading',
      { timeout: 5000 }
    );
    await element.updateComplete;

    const actions = element.shadowRoot?.querySelector('resource-actions');
    const deleteAction = (
      actions as unknown as {
        actions: {
          id: string;
          variant?: string;
          outline?: boolean;
          separated?: boolean;
        }[];
      }
    ).actions.find((action) => action.id === 'delete');
    expect(deleteAction?.variant).to.equal('danger');
    expect(deleteAction?.outline).to.equal(true);
    expect(deleteAction?.separated).to.equal(true);
  });

  it('shows Never for a model that was never updated and a hairline usage strip', async () => {
    modelPayload = {
      ...modelPayload,
      updated_at: null,
    };

    const element = (await fixture(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    )) as AIModelDetailView;
    await waitUntil(
      () => element.shadowRoot?.querySelector('.summary-strip'),
      'AI model usage summary did not render',
      { timeout: 5000 }
    );
    await element.updateComplete;

    const content = (element.shadowRoot?.textContent || '').replace(
      /\s+/g,
      ' '
    );
    expect(content).to.contain('Updated: Never');

    // The summary is a hairline row inside the card, not boxes inside a box.
    expect(element.shadowRoot?.querySelector('.summary-strip')).to.exist;
    expect(element.shadowRoot?.querySelector('.stat-card')).to.equal(null);
    // The period is stated once, in the card header.
    expect(content).to.contain('Usage summary');
    expect(content).to.contain('30 days ·');
  });
  const mountModel = async (): Promise<AIModelDetailView> => {
    const element = (await fixture(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    )) as AIModelDetailView;
    await waitUntil(
      () => !(element as any).loading && (element as any).pricing !== null,
      'AI model detail view did not finish loading',
      { timeout: 5000 }
    );
    await element.updateComplete;
    return element;
  };

  const pricingCard = (element: AIModelDetailView): HTMLElement =>
    element.shadowRoot!.querySelector('#pricing') as HTMLElement;

  it('says what the model costs and where the price came from', async () => {
    const element = await mountModel();

    const card = pricingCard(element);
    const text = card.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('Provider catalog');
    expect(text).to.contain('$3.00');
    expect(text).to.contain('$15.00');
    expect(text).to.contain('$0.3');
    expect(text).to.contain('per 1M tokens');
    expect(text).to.contain('Catalog entry anthropic/claude-sonnet-4');
    // Per request has no price here, and saying "$0" would be a lie.
    expect(text).to.contain('Not priced');
  });

  it('names the provider that does not publish prices', async () => {
    const element = await mountModel();

    const fetchButton = pricingCard(element).querySelector(
      '[data-testid="fetch-price"]'
    ) as HTMLElement;
    expect(fetchButton.hasAttribute('disabled')).to.be.true;
    expect(fetchButton.textContent!.replace(/\s+/g, ' ')).to.contain(
      'Not offered by Anthropic'
    );
  });

  it('offers no price editor without the price override feature', async () => {
    const element = await mountModel();

    expect(pricingCard(element).querySelector('[data-testid="edit-price"]')).to
      .not.exist;
    expect(pricingCard(element).textContent!.replace(/\s+/g, ' ')).to.contain(
      'Preloop Cloud and Enterprise'
    );
  });

  for (const enabled of [false, true]) {
    for (const missing of [false, true]) {
      it(`returns to Spend from a ${missing ? 'missing' : 'valid'} price link with the new frame ${enabled ? 'on' : 'off'}`, async () => {
        featureFlags = { model_price_overrides: true };
        const previous = location.href;
        const id = missing ? 'missing' : 'model-1';
        const back =
          (enabled ? '/console/spend' : '/console/cost/spend') +
          '?range=last-7#prices';
        const target =
          (enabled ? '/console/models/' : '/console/ai-models/') + id;
        history.replaceState(
          {},
          '',
          target + '?' + new URLSearchParams({ pricing: 'edit', back })
        );
        setNewConsoleForTest(enabled);
        try {
          if (missing)
            fetchStub
              .withArgs(sinon.match(/ai-models\/missing/))
              .callsFake(async () => new Response('{}', { status: 404 }));
          const element = await fixture<AIModelDetailView>(
            html`<ai-model-detail-view .modelId=${id}></ai-model-detail-view>`
          );
          await waitUntil(() =>
            missing ? Boolean(element['error']) : element['pricingEditOpen']
          );
          expect(
            element
              .shadowRoot!.querySelector(
                'sl-button[slot], view-header sl-button'
              )
              ?.getAttribute('href')
          ).to.equal(back);
          expect(element['pricingEditOpen']).to.equal(!missing);
          expect(overrideWrites).to.be.empty;
        } finally {
          resetConsolePreferencesForTest();
          history.replaceState({}, '', previous);
        }
      });
    }
  }

  it('opens the price editor when the attention link asks for it', async () => {
    featureFlags = { model_price_overrides: true };
    const original = window.location.search;
    window.history.replaceState({}, '', '?pricing=edit');
    try {
      const element = await mountModel();
      await waitUntil(
        () => Boolean((element as any).pricingEditOpen),
        'price editor did not open'
      );
      await element.updateComplete;
      expect(pricingCard(element).querySelector('[data-testid="price-form"]'))
        .to.exist;
    } finally {
      window.history.replaceState({}, '', original || window.location.pathname);
    }
  });

  it('fills the form from the provider without saving anything', async () => {
    featureFlags = { model_price_overrides: true };
    pricingResponse.provider_name = 'OpenRouter';
    pricingResponse.fetch_supported = true;
    pricingResponse.fetch_provider_label = 'OpenRouter';
    const element = await mountModel();

    (
      pricingCard(element).querySelector(
        '[data-testid="fetch-price"]'
      ) as HTMLElement
    ).click();
    await waitUntil(
      () => Boolean((element as any).pricingEditOpen),
      'price editor did not open'
    );
    await element.updateComplete;

    const input = pricingCard(element).querySelector(
      '[data-testid="price-input"]'
    ) as HTMLInputElement;
    expect(input.value).to.equal('2.75');
    expect(pricingCard(element).textContent!.replace(/\s+/g, ' ')).to.contain(
      'OpenRouter lists anthropic/claude-sonnet-4'
    );
    // A fetched price is a proposal. Nothing is written until somebody saves.
    expect(overrideWrites).to.have.length(0);
  });

  describe('current price editor', () => {
    const originalUrl = location.href;
    /** The element that holds keyboard focus, through open shadow roots. */
    const focused = (): Element | null => {
      let active = document.activeElement;
      while (active?.shadowRoot?.activeElement)
        active = active.shadowRoot.activeElement;
      return active;
    };
    /** The host sl-button that holds focus, if focus is inside one. */
    const focusedButton = (): Element | null => {
      const active = focused();
      const host = (active?.getRootNode() as ShadowRoot | null)?.host;
      return active?.localName === 'sl-button'
        ? active
        : host?.localName === 'sl-button'
          ? host
          : null;
    };
    const q = (element: AIModelDetailView, id: string) =>
      element.shadowRoot!.querySelector(
        `[data-testid="${id}"]`
      ) as HTMLElement & {
        disabled?: boolean;
        loading?: boolean;
        updateComplete: Promise<unknown>;
      };
    /** A reply the test releases by hand. */
    const deferred = () => {
      let release!: (response: Response) => void;
      const reply = new Promise<Response>((resolve) => (release = resolve));
      return { reply, release };
    };
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      });

    let cache: ConsoleReadCache | null = null;
    afterEach(() => {
      history.replaceState(null, '', originalUrl);
      setConsoleSession(null);
      cache = null;
      resetConsolePreferencesForTest();
    });

    /** Mount in the old frame or the new one, with editing allowed. */
    function setupFrame(redesigned: boolean | null): void {
      featureFlags = { model_price_overrides: true };
      pricingResponse.fetch_supported = true;
      pricingResponse.fetch_provider_label = 'OpenRouter';
      cache = new ConsoleReadCache({
        person: 'p',
        effectivePerson: 'p',
        account: 'abcd0000-0000-4000-8000-000000000004',
        scope: 'own',
        accessRevision: '1',
      });
      setConsoleSession({ enabled: !!redesigned, permissions: null, cache });
      if (redesigned !== null) setNewConsoleForTest(redesigned);
      fetchStub
        .withArgs(sinon.match(/ai-models\/model-2/))
        .callsFake((url: string) => {
          const alias = 'sample/second';
          if (url.endsWith('/pricing'))
            return Promise.resolve(
              json({
                ...pricingResponse,
                ai_model_id: 'model-2',
                model_alias: alias,
                price: { input_per_1m: 11 },
              })
            );
          if (url.endsWith('/model-2'))
            return Promise.resolve(
              json({
                ...modelPayload,
                id: 'model-2',
                name: 'Second model',
                meta_data: { gateway: { model_alias: alias } },
              })
            );
          return fetchStub(url.replace('model-2', 'model-1'));
        });
    }

    async function mountIn(redesigned: boolean): Promise<AIModelDetailView> {
      setupFrame(redesigned);
      const element = await mountModel();
      expect(element['redesigned']).to.equal(redesigned);
      return element;
    }

    describe('pricing return links', () => {
      async function returnLink(
        back?: string,
        modern = true
      ): Promise<HTMLElement> {
        const path = modern ? '/console/models/' : '/console/ai-models/';
        const params = new URLSearchParams({ pricing: 'edit' });
        if (back !== undefined) params.set('back', back);
        history.replaceState(null, '', path + 'model-1?' + params);
        const element = await mountIn(modern);
        await waitUntil(() => element['pricingEditOpen']);
        await element.updateComplete;
        const header = element.shadowRoot!.querySelector('view-header')!;
        return modern
          ? header.shadowRoot!.querySelector<HTMLElement>('.page-crumb a')!
          : header.querySelector<HTMLElement>('[slot="top"] sl-button')!;
      }

      for (const path of ['/console/spend/gateway', '/console/cost/gateway']) {
        it(`returns by keyboard to Gateway traffic from ${path}`, async () => {
          const filters =
            '?range=last-7&result=unpriced&q=sample%2Fmodel#request-1';
          const link = await returnLink(path + filters);
          const href = '/console/spend/gateway' + filters;
          expect(link.textContent!.trim()).to.equal('Gateway traffic');
          expect(link.getAttribute('href')).to.equal(href);
          expect(link.tabIndex).to.equal(0);
          let activated = false;
          link.addEventListener('click', (event) => {
            event.preventDefault();
            activated = true;
          });
          link.focus();
          expect(focused()).to.equal(link);
          await sendKeys({ press: 'Enter' });
          expect(activated).to.be.true;
          expect(overrideWrites).to.be.empty;
        });
      }

      it('keeps the case label for a run with Gateway in its query', async () => {
        const back = '/console/runs/run-1?q=/console/spend/gateway#step-2';
        const link = await returnLink(back);
        expect(link.textContent!.trim()).to.equal('Case');
        expect(link.getAttribute('href')).to.equal(back);
      });

      for (const back of [
        undefined,
        'https://example.com/console/spend/gateway',
        '/console/spend/gateway/extra',
        '/console/api-usage',
      ]) {
        it(`falls back to Models for ${back ?? 'a missing return'}`, async () => {
          const link = await returnLink(back);
          expect(link.textContent!.trim()).to.equal('Models');
          expect(link.getAttribute('href')).to.equal('/console/models');
        });
      }

      it('keeps Classic Gateway returns on Models', async () => {
        const link = await returnLink('/console/cost/gateway', false);
        expect(link.textContent!.trim()).to.equal('Back to models');
        expect(link.getAttribute('href')).to.equal('/console/ai-models');
      });

      it('preserves a permitted Classic Spend return', async () => {
        const back = '/console/cost/spend?range=last-7#prices';
        const link = await returnLink(back, false);
        expect(link.textContent!.trim()).to.equal('Back to Spend');
        expect(link.getAttribute('href')).to.equal(back);
      });
    });

    async function openByKeyboard(element: AIModelDetailView): Promise<void> {
      // Pricing can render before the profile confirms edit permission.
      await waitUntil(() => {
        const edit = q(element, 'edit-price');
        return !!edit && !edit.disabled;
      }, 'Edit price did not become available');
      const edit = q(element, 'edit-price');
      await edit.updateComplete;
      edit.focus();
      edit.click();
      await waitUntil(() => element['pricingEditOpen']);
      await element.updateComplete;
      const input = q(element, 'price-input');
      await input.updateComplete;
      expect(focused() === input.shadowRoot!.querySelector('input')).to.be.true;
    }

    const uuid = 'abcd0000-0000-4000-8000-000000000001';
    const upper = uuid.toUpperCase();
    const other = 'abcd0000-0000-4000-8000-000000000002';

    it('matches only complete, supported UUID spellings or exact opaque IDs', () => {
      const compact = upper.replace(/-/g, '');
      for (const id of [upper, compact, `{${upper}}`, `urn:uuid:${upper}`]) {
        expect(sameModelId(id, uuid)).to.be.true;
        expect(sameModelId(uuid, id)).to.be.true;
        expect(sameModelId(other, id)).to.be.false;
      }
      for (const invalid of [
        null,
        undefined,
        0,
        [uuid],
        '',
        ' ',
        uuid + '\n',
        ' ' + upper,
        upper.slice(1),
        upper.replace('-', ''),
        upper + '0',
        `{${compact}}`,
        `urn:uuid:${compact}`,
        `URN:UUID:${upper}`,
      ]) {
        expect(sameModelId(uuid, invalid)).to.be.false;
        expect(sameModelId(invalid, uuid)).to.be.false;
      }
      expect(sameModelId(null, null)).to.be.false;
      expect(sameModelId('', '')).to.be.false;
      expect(sameModelId('Model-A', 'Model-A')).to.be.true;
      expect(sameModelId('Model-A', 'model-a')).to.be.false;
      expect(sameModelId('Z' + upper.slice(1), 'z' + uuid.slice(1))).to.be
        .false;
    });

    /** The UUID path parameter serializes back to lowercase in API replies. */
    function serveModel(route: string): void {
      modelPayload.id = uuid;
      modelPayload.account_id = cache!.scope.account;
      pricingQuote.ai_model_id = uuid;
      Object.assign(pricingResponse, {
        ai_model_id: uuid,
        model_alias: modelPayload.meta_data.gateway.model_alias,
        source: 'override',
        override_id: 'abcd0000-0000-4000-8000-000000000003',
        price: {
          input_per_1m: 2.5,
          output_per_1m: 8.75,
          cached_input_per_1m: 0.25,
          request_price: 0.004,
        },
      });
      const path = '/api/v1/ai-models/' + encodeURIComponent(route);
      fetchStub
        .withArgs(sinon.match(path))
        .callsFake((url: string) =>
          fetchStub(url.replace(path, '/api/v1/ai-models/model-1'))
        );
    }

    async function mountUuid(route = upper): Promise<AIModelDetailView> {
      serveModel(route);
      const element = await fixture<AIModelDetailView>(
        html`<ai-model-detail-view .modelId=${route}></ai-model-detail-view>`
      );
      await waitUntil(
        () => !!element['error'] || element['priceOverridesEnabled']
      );
      expect(element['error']).to.be.null;
      expect(element['model']?.id).to.equal(uuid);
      expect(element['pricing']?.ai_model_id).to.equal(uuid);
      return element;
    }

    for (const choice of [null, false, true]) {
      const frame = choice === null ? 'unset' : choice ? 'on' : 'off';
      for (const [label, route] of [
        ['upper', upper],
        ['mixed', uuid.replace('abcd', 'aBcD')],
        ['lower', uuid],
      ]) {
        it(`opens the ${label} case UUID price link with the switch ${frame}`, async () => {
          setupFrame(choice);
          const path = choice ? '/console/models/' : '/console/ai-models/';
          history.replaceState(null, '', path + route + '?pricing=edit');
          const element = await mountUuid(route);
          await waitUntil(() => element['pricingEditOpen']);
          expect(element['priceDraft']).to.include({
            input: '2.5',
            output: '8.75',
            cachedInput: '0.25',
            request: '0.004',
          });
          const input = q(element, 'price-input');
          Object.assign(input, { value: '17' });
          input.dispatchEvent(new CustomEvent('sl-input'));
          await element['loadData']();
          expect(element['priceDraft'].input).to.equal('17');
          q(element, 'price-cancel').click();
          await element.updateComplete;
          await openByKeyboard(element);
          expect(element['priceDraft'].input).to.equal('2.5');
          expect(overrideWrites).to.be.empty;
        });
      }
    }

    it('keeps Edit price hidden until the old frame receives edit permission', async () => {
      const profile = deferred();
      fetchStub.withArgs(sinon.match('/auth/users/me')).returns(profile.reply);
      const element = await mountIn(false);
      expect(q(element, 'edit-price')).to.not.exist;

      const opening = openByKeyboard(element);
      profile.release(
        json({
          id: 'member',
          account_id: 'account',
          permissions: ['view_ai_models', 'edit_ai_models'],
        })
      );
      await opening;
      expect(q(element, 'price-form')).to.exist;
      expect(overrideWrites).to.be.empty;
    });

    for (const redesigned of [false, true]) {
      const frame = redesigned ? 'new' : 'old';

      it(`keeps an uppercase UUID read-only without edit permission in the ${frame} frame`, async () => {
        setupFrame(redesigned);
        setConsoleSession({
          enabled: redesigned,
          permissions: ['view_ai_models'],
          cache: cache!,
        });
        history.replaceState(null, '', '?pricing=edit');
        const element = await mountUuid();
        expect(element['pricing']?.price.request_price).to.equal(0.004);
        expect(element['canEditPrice']).to.be.false;
        expect(!!q(element, 'price-form')).to.be.false;
        expect(overrideWrites).to.be.empty;
      });

      it(`returns focus to Edit price after Cancel in the ${frame} frame`, async () => {
        const element = await mountIn(redesigned);
        await openByKeyboard(element);
        q(element, 'price-cancel').focus();
        q(element, 'price-cancel').click();
        await waitUntil(
          () => focusedButton() === q(element, 'edit-price'),
          'focus did not return to Edit price'
        );
        expect(element['pricingEditOpen']).to.equal(false);
        expect(overrideWrites).to.be.empty;
      });

      it(`closes on Escape and returns focus in the ${frame} frame`, async () => {
        const element = await mountIn(redesigned);
        await openByKeyboard(element);
        const input = q(element, 'price-input');
        input.focus();
        input.dispatchEvent(
          new KeyboardEvent('keydown', {
            key: 'Escape',
            bubbles: true,
            composed: true,
          })
        );
        await waitUntil(
          () => focusedButton() === q(element, 'edit-price'),
          'focus did not return to Edit price'
        );
        expect(element['pricingEditOpen']).to.equal(false);
        expect(overrideWrites).to.be.empty;
      });

      it(`keeps a focus the person chose elsewhere in the ${frame} frame`, async () => {
        const element = await mountIn(redesigned);
        await openByKeyboard(element);
        const elsewhere = document.createElement('button');
        document.body.append(elsewhere);
        try {
          element['closePriceEditor']();
          elsewhere.focus();
          await element.updateComplete;
          await new Promise((r) => setTimeout(r, 50));
          expect(document.activeElement).to.equal(elsewhere);
        } finally {
          elsewhere.remove();
        }
      });

      it(`returns focus to Edit price after a save in the ${frame} frame`, async () => {
        const element = await mountIn(redesigned);
        sinon.stub(Router, 'go');
        try {
          await openByKeyboard(element);
          element['setPriceField']('input', '4');
          element['setPriceField']('effectiveFrom', '2026-08-01');
          await element.updateComplete;
          q(element, 'save-price').focus();
          q(element, 'save-price').click();
          await waitUntil(() => overrideWrites.length > 0);
          await waitUntil(
            () => focusedButton() === q(element, 'edit-price'),
            'focus did not return to Edit price'
          );
        } finally {
          (Router.go as sinon.SinonStub).restore();
        }
      });

      it(`ignores a provider price that arrives after Cancel in the ${frame} frame`, async () => {
        const element = await mountIn(redesigned);
        const gate = deferred();
        fetchStub
          .withArgs(sinon.match(/pricing\/fetch/))
          .callsFake(() => gate.reply);
        await openByKeyboard(element);
        q(element, 'fetch-price').click();
        await waitUntil(() => element['pricingFetching']);
        await element.updateComplete;
        // Save cannot look ready while a fetch may still replace the numbers.
        expect(q(element, 'save-price').disabled).to.equal(true);
        q(element, 'price-cancel').click();
        await element.updateComplete;
        expect(element['pricingEditOpen']).to.equal(false);
        gate.release(json(pricingQuote));
        await new Promise((r) => setTimeout(r, 50));
        await element.updateComplete;
        expect(element['pricingEditOpen']).to.equal(false);
        expect(element['pricingFetching']).to.equal(false);
        expect(element['pricingNotice']).to.equal(null);
        expect(overrideWrites).to.be.empty;
      });

      it(`ignores a provider price that arrives after Cancel and reopen in the ${frame} frame`, async () => {
        const element = await mountIn(redesigned);
        const gate = deferred();
        fetchStub
          .withArgs(sinon.match(/pricing\/fetch/))
          .callsFake(() => gate.reply);
        await openByKeyboard(element);
        q(element, 'fetch-price').click();
        await waitUntil(() => element['pricingFetching']);
        q(element, 'price-cancel').click();
        await element.updateComplete;
        await openByKeyboard(element);
        element['setPriceField']('input', '9');
        gate.release(json(pricingQuote));
        await new Promise((r) => setTimeout(r, 50));
        await element.updateComplete;
        expect(element['priceDraft'].input).to.equal('9');
        expect(element['pricingFetching']).to.equal(false);
        expect(q(element, 'save-price').disabled).to.not.equal(true);
      });

      it(`ignores a failed provider fetch after Cancel in the ${frame} frame`, async () => {
        const element = await mountIn(redesigned);
        const gate = deferred();
        fetchStub
          .withArgs(sinon.match(/pricing\/fetch/))
          .callsFake(() => gate.reply);
        await openByKeyboard(element);
        q(element, 'fetch-price').click();
        await waitUntil(() => element['pricingFetching']);
        q(element, 'price-cancel').click();
        await element.updateComplete;
        gate.release(json({ detail: 'Provider unavailable' }, 502));
        await new Promise((r) => setTimeout(r, 50));
        expect(element['pricingError']).to.equal(null);
        expect(element['pricingFetching']).to.equal(false);
      });

      it(`holds Cancel while a save is in flight in the ${frame} frame`, async () => {
        const element = await mountIn(redesigned);
        const gate = deferred();
        fetchStub
          .withArgs(sinon.match(/pricing-overrides/))
          .callsFake((_url: unknown, init?: RequestInit) => {
            overrideWrites.push({
              url: String(_url),
              method: (init?.method || 'GET').toUpperCase(),
              body: init?.body ? JSON.parse(String(init.body)) : null,
            });
            return gate.reply;
          });
        await openByKeyboard(element);
        element['setPriceField']('input', '4');
        element['setPriceField']('effectiveFrom', '2026-08-01');
        await element.updateComplete;
        q(element, 'save-price').click();
        await waitUntil(() => element['pricingSaving']);
        await element.updateComplete;
        // The write has gone out; Cancel cannot claim to take it back.
        expect(q(element, 'price-cancel').disabled).to.equal(true);
        element['closePriceEditor']();
        const input = q(element, 'price-input');
        input.dispatchEvent(
          new KeyboardEvent('keydown', {
            key: 'Escape',
            bubbles: true,
            composed: true,
          })
        );
        await element.updateComplete;
        expect(element['pricingEditOpen']).to.equal(true);
        gate.release(json({ detail: 'Conflict' }, 409));
        await waitUntil(() => !element['pricingSaving']);
        await element.updateComplete;
        // A refused save keeps the draft for another try.
        expect(element['pricingEditOpen']).to.equal(true);
        expect(element['priceDraft'].input).to.equal('4');
        expect(q(element, 'price-cancel').disabled).to.not.equal(true);
      });

      /** Hold every override write until the test releases it. */
      const holdSaves = () => {
        const gates: Array<ReturnType<typeof deferred>> = [];
        fetchStub
          .withArgs(sinon.match(/pricing-overrides/))
          .callsFake((url: unknown, init?: RequestInit) => {
            overrideWrites.push({
              url: String(url),
              method: (init?.method || 'GET').toUpperCase(),
              body: init?.body ? JSON.parse(String(init.body)) : null,
            });
            const gate = deferred();
            gates.push(gate);
            return gate.reply;
          });
        return gates;
      };
      const startSave = async (element: AIModelDetailView, value: string) => {
        await openByKeyboard(element);
        element['setPriceField']('input', value);
        element['setPriceField']('effectiveFrom', '2026-08-01');
        await element.updateComplete;
        const finished = element['savePrice']();
        await waitUntil(() => element['pricingSaving']);
        return { finished };
      };
      /** The detail resets while the same model comes back (A to B to A). */
      const resetSameModel = async (element: AIModelDetailView) => {
        element['resetDetail']();
        expect(element.modelId).to.equal('model-1');
        await element.updateComplete;
      };
      const settle = async (element: AIModelDetailView) => {
        await new Promise((r) => setTimeout(r, 50));
        await element.updateComplete;
      };

      for (const reply of [
        'matching',
        'model',
        'alias',
        'account',
        'override',
      ]) {
        it(`checks the override reply before offering history in the ${frame} frame (${reply})`, async () => {
          setupFrame(redesigned);
          const element = await mountUuid();
          await openByKeyboard(element);
          await element['fetchProviderPrice']();
          expect(element['priceDraft'].input).to.equal('2.75');
          element['setPriceField']('effectiveFrom', '2026-08-01');
          const gates = holdSaves();
          const saved = element['savePrice']();
          await waitUntil(() => gates.length === 1);
          const { body } = overrideWrites[0];
          expect(body.input_price_per_1k).to.equal(0.00275);
          expect(body.ai_model_id.toLowerCase()).to.equal(uuid);
          gates[0].release(
            json({
              ...body,
              id: reply === 'override' ? other : pricingResponse.override_id,
              account_id: reply === 'account' ? other : cache!.scope.account,
              ai_model_id: reply === 'model' ? other : uuid,
              model_alias:
                reply === 'alias'
                  ? body.model_alias.toUpperCase()
                  : body.model_alias,
            })
          );
          await saved;
          await element.updateComplete;
          expect(!!element['pricingNotice']).to.equal(reply === 'matching');
          const offer = redesigned
            ? element.shadowRoot!.querySelector('model-price-history')
            : q(element, 'reprice-offer');
          expect(!!offer).to.equal(reply === 'matching');
          expect(repriceCalls).to.be.empty;
        });
      }

      it(`rejects a different UUID on price and detail refresh in the ${frame} frame`, async () => {
        setupFrame(redesigned);
        const element = await mountUuid();
        await openByKeyboard(element);
        pricingResponse.ai_model_id = other;
        await element['loadData']();
        await waitUntil(() => !element['pricing']);
        expect(cache!.peek(priceQuery(upper))).to.be.undefined;
        expect(element['pricingEditOpen']).to.be.false;
        pricingResponse.ai_model_id = uuid;
        modelPayload.id = other;
        await element['loadData']();
        await waitUntil(() => !!element['error']);
        expect(element['model']).to.be.null;
        expect(element['canEditPrice']).to.be.false;
        expect(overrideWrites).to.be.empty;
      });

      it(`ignores the canonical Save reply after Back from a UUID link in the ${frame} frame`, async () => {
        setupFrame(redesigned);
        serveModel(upper);
        const outlet = await fixture<HTMLDivElement>(html`<div></div>`);
        const router = new Router(outlet);
        const path = redesigned ? '/console/models/' : '/console/ai-models/';
        try {
          await router.setRoutes(
            [{ path: path + ':modelId', component: 'ai-model-detail-view' }],
            true
          );
          await router.render(path + 'model-2', { history: 'push' });
          const element = outlet.firstElementChild as AIModelDetailView;
          await waitUntil(() => element['canEditPrice']);
          await router.render(path + upper, { history: 'push' });
          await waitUntil(() => element['canEditPrice']);
          const gates = holdSaves();
          const { finished } = await startSave(element, '17');
          history.back();
          await waitUntil(() => element['pricing']?.ai_model_id === 'model-2');
          expect(element['pricingEditOpen']).to.be.false;
          await openByKeyboard(element);
          gates[0].release(
            json({
              ...overrideWrites[0].body,
              ai_model_id: uuid,
              id: pricingResponse.override_id,
            })
          );
          await finished;
          expect(element['priceDraft'].input).to.equal('11');
          expect(element['pricingNotice']).to.be.null;
          expect(element['repriceSince']).to.be.null;
          expect(overrideWrites).to.have.length(1);
        } finally {
          router.unsubscribe();
        }
      });

      it(`focuses the input on Enter and follows form order in the ${frame} frame`, async () => {
        const element = await mountIn(redesigned);
        q(element, 'edit-price').focus();
        await sendKeys({ press: 'Enter' });
        await element.updateComplete;
        expect(
          focused() ===
            q(element, 'price-input').shadowRoot!.querySelector('input')
        ).to.be.true;
        await sendKeys({ press: 'Tab' });
        expect(focused()).to.equal(
          q(element, 'price-output').shadowRoot!.querySelector('input')
        );
        await sendKeys({ press: 'Escape' });
        expect(focusedButton()).to.equal(q(element, 'edit-price'));
        expect(overrideWrites).to.be.empty;
      });

      it(`leaves a deliberate focus change during opening in the ${frame} frame`, async () => {
        const element = await mountIn(redesigned);
        const elsewhere = await fixture<HTMLButtonElement>(
          html`<button>Elsewhere</button>`
        );
        q(element, 'edit-price').click();
        elsewhere.focus();
        await element.updateComplete;
        await q(element, 'price-input').updateComplete;
        expect(focused()).to.equal(elsewhere);
      });

      it(`binds a cold detail to the resolved ${frame} scope`, async () => {
        beginConsoleSession();
        let element: AIModelDetailView;
        try {
          element = await fixture<AIModelDetailView>(
            html`<ai-model-detail-view
              modelId="model-1"
            ></ai-model-detail-view>`
          );
          setupFrame(redesigned);
        } finally {
          settleConsoleSession();
        }
        await waitUntil(() => element['canEditPrice']);
        await openByKeyboard(element);
        setConsoleSession(null);
        await element.updateComplete;
        expect(element['pricingEditOpen']).to.be.false;
        expect(element['pricing']).to.be.null;
        expect(overrideWrites).to.be.empty;
      });

      it(`drops drafts on Back and Forward in a reused ${frame} detail`, async () => {
        setupFrame(redesigned);
        const outlet = await fixture<HTMLDivElement>(html`<div></div>`);
        const router = new Router(outlet);
        const path = redesigned ? '/console/models/' : '/console/ai-models/';
        try {
          await router.setRoutes(
            [{ path: path + ':modelId', component: 'ai-model-detail-view' }],
            true
          );
          await router.render(path + 'model-2', { history: 'push' });
          const element = outlet.firstElementChild as AIModelDetailView;
          const ready = async (id: string) => {
            await waitUntil(
              () =>
                element['model']?.id === id &&
                element['pricing']?.ai_model_id === id &&
                element['canEditPrice']
            );
            await element.updateComplete;
            expect(outlet.firstElementChild).to.equal(element);
          };
          await ready('model-2');
          await router.render(path + 'model-1', { history: 'push' });
          await ready('model-1');
          await openByKeyboard(element);
          element['setPriceField']('input', '17');
          const staleSave = q(element, 'save-price');
          const staleInput = q(element, 'price-input');
          history.back();
          await ready('model-2');
          expect(!!q(element, 'price-form')).to.be.false;
          await openByKeyboard(element);
          staleInput.dispatchEvent(new CustomEvent('sl-input'));
          staleSave.click();
          expect(element['priceDraft'].input).to.equal('11');
          element['setPriceField']('input', '22');
          history.forward();
          await ready('model-1');
          // A deep link may open a fresh editor on Forward.
          if (!element['pricingEditOpen']) await openByKeyboard(element);
          expect(element['priceDraft'].input).to.equal('3');
          expect(overrideWrites).to.be.empty;
        } finally {
          router.unsubscribe();
        }
      });

      it(`keeps the next model loading when the prior Save succeeds in the ${frame} frame`, async () => {
        const element = await mountIn(redesigned);
        const gates = holdSaves();
        const { finished } = await startSave(element, '17');
        const next = deferred();
        const read = fetchStub
          .withArgs(sinon.match(/model-2\/pricing$/))
          .returns(next.reply);
        element.onBeforeEnter({ params: { modelId: 'model-2' } });
        await waitUntil(() => read.called);
        gates[0].release(json(overrideWrites[0].body));
        await finished;
        next.release(
          json({
            ...pricingResponse,
            ai_model_id: 'model-2',
            model_alias: 'sample/second',
          })
        );
        await waitUntil(() => !!element['pricing'] || !!element['priceIssue']);
        expect(element['priceIssue']).to.equal('');
        expect(element['pricing']?.ai_model_id).to.equal('model-2');
        expect(element['pricingNotice']).to.be.null;
        expect(overrideWrites).to.have.length(1);
      });

      it(`keeps a draft across a matching refresh and updates its original override in the ${frame} frame`, async () => {
        pricingResponse.override_id = 'override-1';
        const element = await mountIn(redesigned);
        await openByKeyboard(element);
        element['setPriceField']('input', '17');
        await element['loadPricing']();
        await element.updateComplete;
        expect(element['priceDraft'].input).to.equal('17');
        expect(overrideWrites).to.be.empty;
        q(element, 'save-price').click();
        await waitUntil(() => !element['pricingSaving']);
        expect(overrideWrites).to.have.length(1);
        expect(overrideWrites[0].method).to.equal('PUT');
        expect(overrideWrites[0].url).to.match(
          /pricing-overrides\/override-1$/
        );
        expect(overrideWrites[0].body).to.include({
          ai_model_id: 'model-1',
          model_alias: pricingResponse.model_alias,
          input_price_per_1k: 0.017,
        });
        expect(element['pricingNotice']).to.contain('Price saved');
      });

      it(`drops a delayed quote after switching identity in the ${frame} frame`, async () => {
        const element = await mountIn(redesigned);
        const gate = deferred();
        fetchStub.withArgs(sinon.match(/pricing\/fetch/)).returns(gate.reply);
        const pending = element['fetchProviderPrice']();
        setConsoleSession({
          enabled: redesigned,
          permissions: null,
          cache: new ConsoleReadCache({
            ...cache!.scope,
            effectivePerson: 'second',
          }),
        });
        expect(element['pricingFetching']).to.be.false;
        gate.release(json(pricingQuote));
        await pending;
        expect(element['pricingEditOpen']).to.be.false;
        expect(element['pricingNotice']).to.be.null;
        expect(overrideWrites).to.be.empty;
      });

      it(`refuses a different model returned during a ${frame} refresh`, async () => {
        const element = await mountIn(redesigned);
        await openByKeyboard(element);
        modelPayload.id = 'model-2';
        await element['loadData']();
        await element.updateComplete;
        expect(element['model']).to.be.null;
        expect(element['pricingEditOpen']).to.be.false;
        expect(overrideWrites).to.be.empty;
      });

      for (const success of [false, true]) {
        it(`ignores a late ${success ? 'successful' : 'failed'} Save after changing routes in the ${frame} frame`, async () => {
          const element = await mountIn(redesigned);
          const gates = holdSaves();
          const { finished } = await startSave(element, '17');
          element.onBeforeEnter({ params: { modelId: 'model-2' } });
          await waitUntil(() => element['pricing']?.ai_model_id === 'model-2');
          expect(!!q(element, 'price-form')).to.be.false;
          expect(element['pricingSaving']).to.be.false;
          await startSave(element, '12');
          gates[0].release(
            success
              ? json(overrideWrites[0].body)
              : json({ detail: 'Conflict' }, 409)
          );
          await finished;
          expect(element['pricingSaving']).to.be.true;
          expect(element['pricingError']).to.be.null;
          expect(element['pricingNotice']).to.be.null;
          expect(element['priceDraft'].input).to.equal('12');
          expect(
            overrideWrites.map(({ body }) => [
              body.ai_model_id,
              body.model_alias,
              body.input_price_per_1k,
            ])
          ).to.deep.equal([
            ['model-1', pricingResponse.model_alias, 0.017],
            ['model-2', 'sample/second', 0.012],
          ]);
          gates[1].release(json({ detail: 'Conflict' }, 409));
          await waitUntil(() => !element['pricingSaving']);
          expect(element['priceDraft'].input).to.equal('12');
          expect(element['pricingError']).to.include('Conflict');
        });
      }

      for (const change of [
        'alias',
        'model alias',
        'owner',
        'override',
        'gateway',
        'permission',
        'capability',
        'scope',
        'identity',
        'model',
      ]) {
        it(`refuses a stale Save before rendering a change to ${change} in the ${frame} frame`, async () => {
          const element = await mountIn(redesigned);
          await openByKeyboard(element);
          element['setPriceField']('input', '17');
          const save = q(element, 'save-price');
          if (change === 'permission') {
            setConsoleSession({
              enabled: redesigned,
              permissions: ['view_ai_models'],
              cache: cache!,
            });
          } else if (change === 'scope' || change === 'identity') {
            const next = new ConsoleReadCache({
              ...cache!.scope,
              [change === 'scope' ? 'account' : 'effectivePerson']: 'second',
            });
            setConsoleSession({
              enabled: redesigned,
              permissions: null,
              cache: next,
            });
          } else if (change === 'capability') {
            element['priceOverridesEnabled'] = false;
          } else if (change === 'gateway') {
            element['model'] = {
              ...modelPayload,
              meta_data: { gateway: { model_alias: 'changed' } },
            };
          } else if (
            change === 'model' ||
            change === 'model alias' ||
            change === 'owner'
          ) {
            const field =
              change === 'model'
                ? 'id'
                : change === 'owner'
                  ? 'account_id'
                  : 'alias';
            element['model'] = { ...modelPayload, [field]: 'changed' };
          } else {
            element['pricing'] = {
              ...pricingResponse,
              [change === 'alias' ? 'model_alias' : 'override_id']: 'changed',
            };
          }
          save.click();
          await element.updateComplete;
          expect(!!q(element, 'price-form')).to.be.false;
          expect(element['priceDraft'].input).not.to.equal('17');
          expect(overrideWrites).to.be.empty;
        });
      }

      it(`discards a pending fetch when the alias changes in the ${frame} frame`, async () => {
        const element = await mountIn(redesigned);
        const gate = deferred();
        fetchStub.withArgs(sinon.match(/pricing\/fetch/)).returns(gate.reply);
        const pending = element['fetchProviderPrice']();
        element['pricing'] = { ...pricingResponse, model_alias: 'changed' };
        await element.updateComplete;
        expect(element['pricingFetching']).to.be.false;
        gate.release(json(pricingQuote));
        await pending;
        expect(element['pricingEditOpen']).to.be.false;
        expect(element['pricingNotice']).to.be.null;
        expect(overrideWrites).to.be.empty;
      });

      it(`ignores a Save after permission loss in the ${frame} frame`, async () => {
        const element = await mountIn(redesigned);
        const gates = holdSaves();
        const { finished } = await startSave(element, '17');
        setConsoleSession({
          enabled: redesigned,
          permissions: ['view_ai_models'],
          cache: cache!,
        });
        gates[0].release(json(overrideWrites[0].body));
        await finished;
        expect(element['pricingNotice']).to.be.null;
        expect(element['pricingEditOpen']).to.be.false;
        expect(element['pricingSaving']).to.be.false;
        expect(element['repriceSince']).to.be.null;
      });

      it(`rejects a quote and Save reply for a different model in the ${frame} frame`, async () => {
        const element = await mountIn(redesigned);
        pricingQuote.ai_model_id = 'model-2';
        await element['fetchProviderPrice']();
        expect(element['pricingEditOpen']).to.be.false;
        expect(element['pricingNotice']).to.be.null;
        const gates = holdSaves();
        await startSave(element, '17');
        gates[0].release(
          json({ ...overrideWrites[0].body, ai_model_id: 'model-2' })
        );
        await waitUntil(() => !element['pricingSaving']);
        expect(element['pricingNotice']).to.be.null;
        expect(element['repriceSince']).to.be.null;
        expect(overrideWrites).to.have.length(1);
      });

      it(`cannot edit a price returned for another model in the ${frame} frame`, async () => {
        const element = await mountIn(redesigned);
        await openByKeyboard(element);
        pricingResponse.ai_model_id = 'model-2';
        await element['loadData']();
        await waitUntil(() => !element['pricing'] || !!element['priceIssue']);
        await element.updateComplete;
        expect(!!q(element, 'price-form')).to.be.false;
        expect(!!q(element, 'edit-price')).to.be.false;
        expect(element['pricing']).to.be.null;
        expect(overrideWrites).to.be.empty;
      });

      it(`ignores an earlier price read after leaving and returning to the same ${frame} model`, async () => {
        const element = await mountIn(redesigned);
        const gate = deferred();
        fetchStub
          .withArgs(sinon.match(/model-1\/pricing$/))
          .returns(gate.reply);
        const pending = element['loadPricing']();
        await waitUntil(
          () =>
            fetchStub
              .getCalls()
              .filter((call) =>
                String(call.args[0]).endsWith('model-1/pricing')
              ).length === 2
        );
        fetchStub
          .withArgs(sinon.match(/model-1\/pricing$/))
          .callsFake(async () => json(pricingResponse));
        element.onBeforeEnter({ params: { modelId: 'model-2' } });
        await waitUntil(() => element['pricing']?.ai_model_id === 'model-2');
        element.onBeforeEnter({ params: { modelId: 'model-1' } });
        await waitUntil(() => element['pricing']?.ai_model_id === 'model-1');
        gate.release(json({}, 500));
        await pending;
        expect(element['pricing']?.price.input_per_1m).to.equal(3);
      });

      it(`drops a provider price that arrives after the detail resets in the ${frame} frame`, async () => {
        const element = await mountIn(redesigned);
        const gate = deferred();
        fetchStub
          .withArgs(sinon.match(/pricing\/fetch/))
          .callsFake(() => gate.reply);
        await openByKeyboard(element);
        q(element, 'fetch-price').click();
        await waitUntil(() => element['pricingFetching']);
        await resetSameModel(element);
        expect(element['pricingFetching']).to.equal(false);
        gate.release(json(pricingQuote));
        await settle(element);
        expect(element['pricingEditOpen']).to.equal(false);
        expect(element['priceDraft'].input).to.equal('');
        expect(element['pricingNotice']).to.equal(null);
        expect(overrideWrites).to.be.empty;
      });

      it(`drops a save error that arrives after the detail resets in the ${frame} frame`, async () => {
        const element = await mountIn(redesigned);
        const gates = holdSaves();
        await startSave(element, '4');
        await resetSameModel(element);
        expect(element['pricingSaving']).to.equal(false);
        gates[0].release(json({ detail: 'Conflict' }, 409));
        await settle(element);
        expect(element['pricingError']).to.equal(null);
        expect(element['pricingEditOpen']).to.equal(false);
      });

      it(`keeps a newer pending save when an older one settles in the ${frame} frame`, async () => {
        const element = await mountIn(redesigned);
        const gates = holdSaves();
        await startSave(element, '4');
        await resetSameModel(element);
        // The same model loads again before the first save settles.
        void element['loadData']();
        await waitUntil(
          () => element['pricing'] !== null && !element['loading']
        );
        await element.updateComplete;
        await startSave(element, '5');
        expect(overrideWrites).to.have.length(2);
        gates[0].release(json({ detail: 'Conflict' }, 409));
        await settle(element);
        // The older reply neither clears the newer pending save nor reports.
        expect(element['pricingSaving']).to.equal(true);
        expect(element['pricingError']).to.equal(null);
        expect(element['priceDraft'].input).to.equal('5');
        gates[1].release(json({ id: 'override-1', ...overrideWrites[1].body }));
        await waitUntil(() => !element['pricingSaving']);
        expect(overrideWrites).to.have.length(2);
      });

      it(`neither reports nor navigates for a save accepted after the detail resets in the ${frame} frame`, async () => {
        const element = await mountIn(redesigned);
        const go = sinon.stub(Router, 'go');
        sinon
          .stub(element as any, 'spendHandoff')
          .returns('/console/spend?model=x');
        try {
          const gates = holdSaves();
          await startSave(element, '4');
          await resetSameModel(element);
          gates[0].release(
            json({ id: 'override-1', ...overrideWrites[0].body })
          );
          await settle(element);
          expect(go.called).to.equal(false);
          expect(element['pricingNotice']).to.equal(null);
          expect(element['pricingEditOpen']).to.equal(false);
          expect(overrideWrites).to.have.length(1);
        } finally {
          go.restore();
        }
      });

      it(`does not navigate when the detail changes while the saved price reloads in the ${frame} frame`, async () => {
        const element = await mountIn(redesigned);
        const go = sinon.stub(Router, 'go');
        sinon
          .stub(element as any, 'spendHandoff')
          .returns('/console/spend?model=x');
        const reload = deferred();
        try {
          await startSave(element, '4');
          fetchStub
            .withArgs(sinon.match(/ai-models\/model-1\/pricing$/))
            .callsFake(() => reload.reply);
          await waitUntil(() =>
            fetchStub
              .getCalls()
              .some((c) =>
                /ai-models\/model-1\/pricing$/.test(String(c.args[0]))
              )
          );
          await resetSameModel(element);
          reload.release(json(pricingResponse));
          await settle(element);
          expect(go.called).to.equal(false);
          expect(element['pricingSaving']).to.equal(false);
        } finally {
          go.restore();
        }
      });
    }

    it('offers no editor and no fetch for a model this person cannot edit', async () => {
      featureFlags = {};
      pricingResponse.fetch_supported = true;
      const element = await mountModel();
      expect(q(element, 'edit-price')).to.not.exist;
      expect(q(element, 'price-cancel')).to.not.exist;
      expect(overrideWrites).to.be.empty;
    });
  });

  it('saves a typed price per million as an override per thousand', async () => {
    featureFlags = { model_price_overrides: true };
    const element = await mountModel();

    await openPriceEditor(element);

    (element as any).setPriceField('input', '4');
    (element as any).setPriceField('output', '20');
    (element as any).setPriceField('cachedInput', '');
    (element as any).setPriceField('effectiveFrom', '2026-09-01');
    await element.updateComplete;

    (
      pricingCard(element).querySelector(
        '[data-testid="save-price"]'
      ) as HTMLElement
    ).click();
    await waitUntil(() => overrideWrites.length > 0, 'override written');

    expect(overrideWrites[0].method).to.equal('POST');
    expect(overrideWrites[0].body.input_price_per_1k).to.equal(0.004);
    expect(overrideWrites[0].body.output_price_per_1k).to.equal(0.02);
    // An empty field says nothing about cached input; it does not say free.
    expect(overrideWrites[0].body.cache_read_input_price_per_1k).to.equal(null);
    expect(overrideWrites[0].body.model_alias).to.equal(
      'anthropic/claude-sonnet-4'
    );
    // The date is read as local midnight, which is the day the operator meant.
    expect(overrideWrites[0].body.effective_from).to.equal(
      new Date('2026-09-01T00:00:00').toISOString()
    );
  });

  async function openPriceEditor(element: AIModelDetailView): Promise<void> {
    // Pricing can render before the profile confirms edit permission.
    const editPrice = (): SlButton | null =>
      pricingCard(element).querySelector<SlButton>(
        '[data-testid="edit-price"]'
      );
    await waitUntil(
      () => {
        const button = editPrice();
        return button !== null && !button.disabled;
      },
      'Edit price did not become available',
      {
        timeout: 5000,
      }
    );
    editPrice()!.click();
    await element.updateComplete;
  }

  async function saveAPrice(element: AIModelDetailView): Promise<void> {
    await openPriceEditor(element);
    (element as any).setPriceField('input', '4');
    (element as any).setPriceField('output', '20');
    (element as any).setPriceField('effectiveFrom', '2026-08-01');
    await element.updateComplete;
    (
      pricingCard(element).querySelector(
        '[data-testid="save-price"]'
      ) as HTMLElement
    ).click();
    await waitUntil(() => overrideWrites.length > 0, 'override written');
    // The save is not done when the request goes out: the reload of the
    // price follows it.
    await waitUntil(
      () => Boolean((element as any).repriceSince),
      'the save did not settle'
    );
    await element.updateComplete;
  }

  it('says a new price does not touch what is already recorded', async () => {
    const element = await mountModel();
    expect(
      pricingCard(element)
        .querySelector('[data-testid="pricing-history-note"]')!
        .textContent!.replace(/\s+/g, ' ')
    ).to.contain('keeps the cost it was given until it is repriced');
  });

  it('offers to apply a saved price to past usage, from the date it starts', async () => {
    featureFlags = { model_price_overrides: true };
    const element = await mountModel();
    expect(
      pricingCard(element).querySelector('[data-testid="reprice-offer"]'),
      'nothing offered before a save'
    ).to.not.exist;

    await saveAPrice(element);

    const offer = pricingCard(element).querySelector(
      '[data-testid="reprice-offer"]'
    ) as HTMLElement;
    expect(offer, 'the offer follows the save').to.exist;
    const button = offer.querySelector(
      '[data-testid="apply-past-usage"]'
    ) as HTMLElement;
    expect(button.textContent!.replace(/\s+/g, ' ').trim()).to.equal(
      'Apply to past usage since Aug 1, 2026'
    );
    // The button reprices the account window, which is worth saying before
    // somebody presses it.
    expect(offer.textContent!.replace(/\s+/g, ' ')).to.contain(
      'recosts every gateway row since Aug 1, 2026'
    );

    button.click();
    await waitUntil(() => repriceCalls.length > 0, 'reprice requested');
    await waitUntil(
      () => Boolean((element as any).repriceNotice),
      'the reprice never reported back'
    );
    await element.updateComplete;

    expect(repriceCalls[0].start_date).to.equal(
      new Date('2026-08-01T00:00:00').toISOString()
    );
    // A row costed with the old price has a cost, so unpriced-only would
    // leave the very rows the offer is about untouched.
    expect(repriceCalls[0].only_unpriced).to.equal(false);
    expect(
      pricingCard(element)
        .querySelector('[data-testid="reprice-result"]')!
        .textContent!.replace(/\s+/g, ' ')
        .trim()
    ).to.equal('Repriced 1,120 of 1,284 rows since Aug 1, 2026.');
  });

  it('does not offer to reprice when the new price starts in the future', async () => {
    featureFlags = { model_price_overrides: true };
    const element = await mountModel();
    await openPriceEditor(element);
    (element as any).setPriceField('input', '4');
    (element as any).setPriceField('output', '20');
    (element as any).setPriceField('effectiveFrom', '2027-01-01');
    await element.updateComplete;
    (
      pricingCard(element).querySelector(
        '[data-testid="save-price"]'
      ) as HTMLElement
    ).click();
    await waitUntil(() => overrideWrites.length > 0, 'override written');
    await waitUntil(
      () => Boolean((element as any).pricingNotice),
      'the save did not settle'
    );
    await element.updateComplete;

    expect((element as any).repriceSince).to.equal(null);
    expect(
      pricingCard(element).querySelector('[data-testid="reprice-offer"]'),
      'a future start date has no past window to reprice'
    ).to.not.exist;
  });

  describe('removing the override', () => {
    // The price this account set, which is the only kind that can be taken
    // back. Per 1M in the response; the stored row is per 1K.
    const overridePricing = () => ({
      ai_model_id: 'model-1',
      model_alias: 'anthropic/claude-sonnet-4',
      provider_name: 'Anthropic',
      source: 'override',
      price: {
        input_per_1m: 0,
        output_per_1m: 0,
        cached_input_per_1m: null,
        blended_per_1m: null,
        request_price: null,
      },
      currency: 'USD',
      override_id: 'override-1',
      effective_from: '2026-08-01T00:00:00Z',
      effective_until: null,
      catalog_key: null,
      fetch_supported: false,
      fetch_provider_label: 'Anthropic',
    });

    const removeButton = (element: AIModelDetailView) =>
      pricingCard(element).querySelector(
        '[data-testid="remove-override"]'
      ) as HTMLElement | null;

    const removeDialog = (element: AIModelDetailView) =>
      pricingCard(element).querySelector(
        '[data-testid="remove-override-dialog"]'
      ) as HTMLElement;

    const deletes = () =>
      overrideWrites.filter((write) => write.method === 'DELETE');

    beforeEach(() => {
      featureFlags = { model_price_overrides: true };
    });

    it('offers the removal only for a price this account set', async () => {
      const element = await mountModel();
      // The fixture is priced from the catalog: there is nothing to remove.
      expect(removeButton(element), 'catalog price has no override').to.not
        .exist;

      pricingResponse = {
        ...pricingResponse,
        source: 'none',
        override_id: null,
        price: {
          input_per_1m: null,
          output_per_1m: null,
          cached_input_per_1m: null,
          blended_per_1m: null,
          request_price: null,
        },
      };
      const unpriced = await mountModel();
      expect(removeButton(unpriced), 'an unpriced model has nothing to remove')
        .to.not.exist;

      pricingResponse = overridePricing();
      const overridden = await mountModel();
      expect(removeButton(overridden), 'an override can be taken back').to
        .exist;
    });

    it('confirms with the rates, deletes once and re-reads the price', async () => {
      pricingResponse = overridePricing();
      // The removal is real: the next read of the price is the catalog's.
      onOverrideDelete = () => {
        pricingResponse = {
          ...overridePricing(),
          source: 'catalog',
          override_id: null,
          effective_from: null,
          catalog_key: 'anthropic/claude-sonnet-4',
          price: {
            input_per_1m: 3,
            output_per_1m: 15,
            cached_input_per_1m: 0.3,
            blended_per_1m: null,
            request_price: null,
          },
        };
      };
      const element = await mountModel();

      removeButton(element)!.click();
      await element.updateComplete;
      const prompt = removeDialog(element).textContent!.replace(/\s+/g, ' ');
      expect(prompt).to.contain('anthropic/claude-sonnet-4');
      expect(prompt).to.contain('input $0.00 per 1M');
      expect(prompt).to.contain('output $0.00 per 1M');
      expect(prompt).to.contain('effective from Aug 1, 2026');
      expect(deletes(), 'the confirm alone sends nothing').to.have.length(0);

      (
        removeDialog(element).querySelector(
          '[data-testid="confirm-remove-override"]'
        ) as HTMLElement
      ).click();
      await waitUntil(() => deletes().length > 0, 'no delete was sent');
      await waitUntil(
        () => (element as any).pricing?.source === 'catalog',
        'the price was not re-read'
      );
      await element.updateComplete;

      expect(deletes()).to.have.length(1);
      expect(deletes()[0].url).to.contain(
        '/api/v1/billing/cost/pricing-overrides/override-1'
      );
      const card = pricingCard(element).textContent!.replace(/\s+/g, ' ');
      expect(card).to.contain('Provider catalog');
      expect(card).to.contain('Catalog entry anthropic/claude-sonnet-4');
      expect(card).to.not.contain('Account override');
      expect(removeButton(element), 'a catalog price has nothing to remove').to
        .not.exist;
    });

    it('offers the reprice after a removal when the model has usage', async () => {
      pricingResponse = overridePricing();
      const element = await mountModel();

      removeButton(element)!.click();
      await element.updateComplete;
      (
        removeDialog(element).querySelector(
          '[data-testid="confirm-remove-override"]'
        ) as HTMLElement
      ).click();
      await waitUntil(
        () => Boolean((element as any).repriceSince),
        'no reprice window after the removal'
      );
      await element.updateComplete;

      const card = pricingCard(element).textContent!.replace(/\s+/g, ' ');
      expect(card).to.contain(
        'Rows recorded under it keep the old cost until they are repriced'
      );
      const offer = pricingCard(element).querySelector(
        '[data-testid="reprice-offer"]'
      ) as HTMLElement;
      expect(offer, 'the offer follows the removal').to.exist;
      // Not run for the reader: the reprice is still theirs to ask for.
      expect(repriceCalls).to.have.length(0);

      (
        offer.querySelector('[data-testid="apply-past-usage"]') as HTMLElement
      ).click();
      await waitUntil(() => repriceCalls.length > 0, 'reprice requested');
      // The rows to fix already have a cost: the old one.
      expect(repriceCalls[0].only_unpriced).to.equal(false);
      expect(repriceCalls[0].start_date).to.equal('2026-08-01T00:00:00.000Z');
    });

    it('sends nothing when the confirm is cancelled', async () => {
      pricingResponse = overridePricing();
      const element = await mountModel();

      removeButton(element)!.click();
      await element.updateComplete;
      (
        removeDialog(element).querySelector(
          '[data-testid="cancel-remove-override"]'
        ) as HTMLElement
      ).click();
      await element.updateComplete;

      expect(deletes()).to.have.length(0);
      expect((element as any).overrideRemoveOpen).to.equal(false);
      expect((element as any).pricing.source).to.equal('override');
      expect(removeButton(element), 'the override is still there').to.exist;
    });

    it('keeps the override on screen when the delete is refused', async () => {
      pricingResponse = overridePricing();
      overrideDeleteFailure = {
        status: 403,
        detail: 'Only an account owner can remove a price override.',
      };
      const element = await mountModel();

      removeButton(element)!.click();
      await element.updateComplete;
      (
        removeDialog(element).querySelector(
          '[data-testid="confirm-remove-override"]'
        ) as HTMLElement
      ).click();
      await waitUntil(
        () => Boolean((element as any).pricingError),
        'the refusal was swallowed'
      );
      await element.updateComplete;

      expect(
        pricingCard(element).querySelector('.price-error')!.textContent!.trim()
      ).to.contain('Only an account owner can remove a price override.');
      expect((element as any).pricing.source).to.equal('override');
      expect(pricingCard(element).textContent).to.contain('Account override');
      expect(removeButton(element), 'nothing was removed').to.exist;
      expect((element as any).repriceSince).to.equal(null);
    });
  });

  it('explains a plan restriction on disabled price controls', async () => {
    featureFlags = { model_price_overrides: false };
    pricingResponse.fetch_supported = true;
    const element = await mountModel();
    (element as any).pricingEditOpen = true;
    await element.updateComplete;
    const card = pricingCard(element);
    for (const selector of [
      '[data-testid="fetch-price"]',
      '[data-testid="save-price"]',
    ]) {
      const button = card.querySelector(selector);
      expect(button, selector).to.exist;
      expect(button!.getAttribute('title')).to.equal(
        'Price overrides are part of Preloop Cloud and Enterprise'
      );
    }
  });

  it('leaves legacy async completion unconfirmed', async () => {
    featureFlags = { model_price_overrides: true };
    repriceResponse = {
      submitted_async: true,
      rows_examined: null,
      rows_updated: null,
      rows_skipped: null,
      cost_before: null,
      cost_after: null,
      dry_run: false,
    };
    const element = await mountModel();
    await saveAPrice(element);

    (
      pricingCard(element).querySelector(
        '[data-testid="apply-past-usage"]'
      ) as HTMLElement
    ).click();
    await waitUntil(() => repriceCalls.length > 0, 'reprice requested');
    await waitUntil(
      () => Boolean((element as any).repriceNotice),
      'the reprice never reported back'
    );
    await element.updateComplete;

    const result = pricingCard(element)
      .querySelector('[data-testid="reprice-result"]')!
      .textContent!.replace(/\s+/g, ' ');
    expect(result).to.contain('completion cannot be confirmed');
    expect(result).to.not.contain('0 of 0');
  });

  it('tracks asynchronous past-usage repricing through its job status', async () => {
    featureFlags = { model_price_overrides: true };
    repriceResponse = { submitted_async: true, job_id: 'job-1' };
    const element = await mountModel();
    await saveAPrice(element);
    (
      pricingCard(element).querySelector(
        '[data-testid="apply-past-usage"]'
      ) as HTMLElement
    ).click();
    await waitUntil(() =>
      Boolean(
        pricingCard(element)
          .querySelector('reprice-job-status')
          ?.shadowRoot?.textContent?.includes('succeeded')
      )
    );
    const text =
      pricingCard(element).querySelector('reprice-job-status')!.shadowRoot!
        .textContent!;
    expect(text).to.contain('8 of 10 requests updated, 2 skipped');
    expect(text).to.contain('job-1');
    expect(repriceCalls).to.have.length(1);
    expect(repriceCalls[0].only_unpriced).to.equal(false);
  });

  it('refuses a negative price instead of sending it', async () => {
    featureFlags = { model_price_overrides: true };
    const element = await mountModel();

    await openPriceEditor(element);
    (element as any).setPriceField('input', '-2');
    await element.updateComplete;

    (
      pricingCard(element).querySelector(
        '[data-testid="save-price"]'
      ) as HTMLElement
    ).click();
    await element.updateComplete;

    expect(overrideWrites).to.have.length(0);
    expect(pricingCard(element).textContent).to.contain(
      'Prices must be zero or more.'
    );
  });
  it('carries the shared range control instead of a Filters card', async () => {
    const element = (await fixture(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    )) as AIModelDetailView;

    await waitUntil(
      () => !(element as any).loading,
      'AI model detail view did not finish loading',
      { timeout: 5000 }
    );
    await element.updateComplete;

    // One range vocabulary, shared with the Overview, Cost and API usage.
    const range = element.shadowRoot?.querySelector('time-range-select');
    expect(range).to.exist;
    expect((range as any).value).to.equal('last-7');
    expect(
      element.shadowRoot?.querySelector('sl-select[label="Date range"]')
    ).to.equal(null);
    expect(element.shadowRoot?.querySelector('sl-input[type="date"]')).to.equal(
      null
    );

    const content = element.shadowRoot?.textContent || '';
    expect(content).to.not.contain('Filters');
    expect(content).to.not.contain('Showing model-scoped activity from');

    // The window is restated beside the control that chose it.
    const window = element.shadowRoot
      ?.querySelector('.range-window')
      ?.textContent?.trim();
    expect(window).to.contain(' to ');

    // The window on the wire is the last 7 days. A busy model's 30-day list
    // does not finish in time; Cost and API usage stay on 30 days.
    const summaryCall = fetchStub
      .getCalls()
      .find((call) =>
        String(call.args[0]).startsWith('/api/v1/ai-models/model-1/summary')
      );
    const query = new URLSearchParams(
      String(summaryCall?.args[0]).split('?')[1] || ''
    );
    const start = new Date(query.get('start_date') || '');
    const end = new Date(query.get('end_date') || '');
    const spanDays = (end.getTime() - start.getTime()) / (24 * 60 * 60 * 1000);
    expect(Math.abs(spanDays - 7)).to.be.below(0.01);
  });

  it('sends one window for the summary, sessions, and interactions on all time', async () => {
    const element = (await fixture(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    )) as AIModelDetailView;
    await waitUntil(
      () => !(element as any).loading && !!(element as any).interactions,
      'AI model detail view did not finish loading'
    );
    const callsFor = (part: string) =>
      fetchStub
        .getCalls()
        .map((call) => String(call.args[0]))
        .filter((url) => url.includes(part));
    const before = {
      summary: callsFor('/summary').length,
      sessions: callsFor('/runtime-sessions').length,
      interactions: callsFor('/interactions').length,
    };

    element.shadowRoot?.querySelector('time-range-select')?.dispatchEvent(
      new CustomEvent('range-change', {
        detail: { value: 'all' },
        bubbles: true,
        composed: true,
      })
    );

    await waitUntil(
      () => callsFor('/interactions').length > before.interactions
    );
    await element.updateComplete;
    for (const [part, prior] of [
      ['/summary', before.summary],
      ['/runtime-sessions', before.sessions],
      ['/interactions', before.interactions],
    ] as const) {
      const urls = callsFor(part);
      expect(urls.length, part).to.be.greaterThan(prior);
      const query = new URLSearchParams(
        urls[urls.length - 1].split('?')[1] || ''
      );
      expect(query.get('start_date'), part).to.equal(null);
      expect(query.get('end_date'), part).to.equal(null);
    }
  });

  // A range change is a refinement, not a new page: the answers it is
  // replacing stay readable, the way API usage and Cost behave.
  it('keeps the previous numbers on screen while a new range loads', async () => {
    const element = (await fixture(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    )) as AIModelDetailView;

    await waitUntil(
      () => !(element as any).loading,
      'AI model detail view did not finish loading',
      { timeout: 5000 }
    );
    await element.updateComplete;

    const range = element.shadowRoot?.querySelector('time-range-select');
    range?.dispatchEvent(
      new CustomEvent('range-change', {
        detail: { value: 'last-30' },
        bubbles: true,
        composed: true,
      })
    );
    await element.updateComplete;

    // No spinner card: the usage summary and the session observer are still
    // there, dimmed and marked busy.
    expect((element as any).updating, 'the reload is marked as an update').to.be
      .true;
    expect(element.shadowRoot?.querySelector('.loading-state')).to.equal(null);
    const results = element.shadowRoot?.querySelector('.results');
    expect(results, 'the answers stay mounted').to.exist;
    expect(results?.classList.contains('is-updating')).to.be.true;
    expect(results?.getAttribute('aria-busy')).to.equal('true');
    expect(results?.textContent).to.contain('Usage summary');

    await waitUntil(
      () => !(element as any).updating,
      'the range reload never settled',
      { timeout: 5000 }
    );
    await element.updateComplete;
    expect(
      element.shadowRoot
        ?.querySelector('.results')
        ?.classList.contains('is-updating')
    ).to.be.false;
  });

  // A range change that lands during the 250 ms realtime refresh used to be
  // dropped, leaving the control naming a window nobody fetched.
  it('runs a range change that arrives while a refresh is in flight', async () => {
    const element = (await fixture(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    )) as AIModelDetailView;

    await waitUntil(
      () => !(element as any).loading,
      'AI model detail view did not finish loading',
      { timeout: 5000 }
    );
    await element.updateComplete;

    const summaryCalls = () =>
      fetchStub
        .getCalls()
        .map((call) => String(call.args[0]))
        .filter((url) => url.startsWith('/api/v1/ai-models/model-1/summary'));
    const before = summaryCalls().length;

    // A background refresh takes the lock, then the operator picks 24h.
    void (element as any).loadData({ preserveLoadingState: true });
    (element as any).selectedRange = 'last-24h';
    void (element as any).loadData({
      preserveLoadingState: true,
      markUpdating: true,
    });

    await waitUntil(
      () => summaryCalls().length >= before + 2,
      'the queued range change never ran',
      { timeout: 5000 }
    );
    await waitUntil(
      () => !(element as any).refreshInFlight,
      'the reloads never settled',
      { timeout: 5000 }
    );

    const last = summaryCalls()[summaryCalls().length - 1];
    const query = new URLSearchParams(last.split('?')[1] || '');
    const start = new Date(query.get('start_date') || '');
    const end = new Date(query.get('end_date') || '');
    const spanDays = (end.getTime() - start.getTime()) / (24 * 60 * 60 * 1000);
    expect(Math.abs(spanDays - 1)).to.be.below(0.01);
  });

  // "All time" survived the Filters card here too.
  it('offers All time and asks for it without date bounds', async () => {
    const element = (await fixture(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    )) as AIModelDetailView;

    await waitUntil(
      () => !(element as any).loading,
      'AI model detail view did not finish loading',
      { timeout: 5000 }
    );
    await element.updateComplete;

    const range = element.shadowRoot?.querySelector('time-range-select');
    expect(
      ((range as any).options as { value: string; label: string }[]).map(
        (option) => option.value
      )
    ).to.contain('all');

    const summaryCalls = () =>
      fetchStub
        .getCalls()
        .map((call) => String(call.args[0]))
        .filter((url) => url.startsWith('/api/v1/ai-models/model-1/summary'));
    const before = summaryCalls().length;

    range?.dispatchEvent(
      new CustomEvent('range-change', {
        detail: { value: 'all' },
        bubbles: true,
        composed: true,
      })
    );
    await waitUntil(
      () => summaryCalls().length > before,
      'the All time reload never reached the server',
      { timeout: 3000 }
    );

    const url = summaryCalls().slice(before)[0];
    expect(url).to.not.contain('start_date=');
    expect(url).to.not.contain('end_date=');
  });

  // Only the captured interactions depend on the query, so a pause in typing
  // costs one request, not the five the whole page costs.
  it('spends one request on an interaction search and shows the results', async () => {
    const element = (await fixture(
      html`<ai-model-detail-view .modelId=${'model-1'}></ai-model-detail-view>`
    )) as AIModelDetailView;

    await waitUntil(
      // Progressive rendering releases loading before the initial summary,
      // sessions and failure-window reads finish. Settle those before taking
      // the baseline, so the search assertions only count search work.
      () => !(element as any).loading && !(element as any).refreshInFlight,
      'AI model detail view did not finish its initial data load',
      { timeout: 5000 }
    );
    await element.updateComplete;

    // The search field promises a list, so the list is on the page.
    expect(element.shadowRoot?.textContent).to.contain('Captured interactions');

    // Count this model's API reads. The embedded observer loads its own
    // session detail/timeline independently of a model-page reload.
    const apiCalls = () =>
      fetchStub
        .getCalls()
        .map((call) => String(call.args[0]))
        .filter((url) => url.startsWith('/api/v1/ai-models/model-1/'));
    const callsAfterLoad = apiCalls().length;

    const search = element.shadowRoot?.querySelector(
      'sl-input.interaction-search'
    ) as HTMLInputElement;
    search.value = 'timeout';
    search.dispatchEvent(new CustomEvent('sl-input', { bubbles: true }));

    // Release a concurrent observer timeline read after the request baseline.
    // It must not be mistaken for a reload of the model's sessions list.
    const callsBeforeObserverRead = fetchStub.getCalls().length;
    await getAccountRuntimeSessionActivityTimeline('runtime-session-1').catch(
      () => undefined
    );
    expect(
      fetchStub
        .getCalls()
        .slice(callsBeforeObserverRead)
        .some((call) =>
          String(call.args[0]).startsWith(
            '/api/v1/runtime-sessions/runtime-session-1/activity'
          )
        )
    ).to.equal(true);

    // The debounce is 300ms. A late price, summary, or failure-window read
    // can land first, so this waits for the interactions request itself and
    // fails if that request never arrives. Other calls in the same pause
    // are not this search.
    const searchCalls = () =>
      apiCalls()
        .slice(callsAfterLoad)
        .filter(
          (url) =>
            url.includes('/interactions') && url.includes('query=timeout')
        );
    await waitUntil(
      () => searchCalls().length >= 1,
      'the debounced search never reached the server',
      { timeout: 3000 }
    );
    await waitUntil(
      () => searchCalls().length === 1 && !(element as any).interactionsLoading,
      'the search never settled',
      { timeout: 3000 }
    );
    await element.updateComplete;

    expect(searchCalls()).to.have.length(1);
    expect(searchCalls()[0]).to.contain(
      '/api/v1/ai-models/model-1/interactions'
    );
    expect(searchCalls()[0]).to.contain('query=timeout');
    // Late price, summary, or sessions reads from the initial load can land
    // before this search. Only calls after the search request are a reload.
    const ordered = apiCalls().slice(callsAfterLoad);
    const searchAt = ordered.findIndex(
      (url) => url.includes('/interactions') && url.includes('query=timeout')
    );
    expect(
      ordered
        .slice(searchAt + 1)
        .filter(
          (url) => url.includes('/summary') || url.includes('/runtime-sessions')
        )
    ).to.have.length(0);
    expect(element.shadowRoot?.textContent).to.contain(
      'Deployment risk summary completed'
    );

    // The scoped search must not reload model-wide summary/session data.
    const newCalls = apiCalls().slice(callsAfterLoad);
    expect(
      newCalls.filter(
        (url) => url.includes('/summary') || url.includes('/runtime-sessions')
      )
    ).to.have.length(0);

    // The summary the search did not touch is still on screen.
    expect(element.shadowRoot?.textContent).to.contain('Usage summary');
  });
});

/**
 * The detail page reported the window's failure count and nothing else, so a
 * failure acknowledged on the Overview still read as an open problem here, and
 * there was nowhere to acknowledge one while looking at the evidence for it.
 */
describe('AIModelDetailView attention dismissals', () => {
  let fetchStub: sinon.SinonStub;
  let connectStub: sinon.SinonStub;
  let subscribeStub: sinon.SinonStub;
  let dismissalsResponse: any[];
  let dismissalWrites: { url: string; method: string; body: any }[];
  let summaryRequests: string[];
  let lastFailureAt: string;
  /** #848: what the price in force says, which is how this page reads unpriced. */
  let pricingSource: string;
  /** #848: cost recorded in the window, which is 0 until usage is repriced. */
  let summaryCost: number;
  /** #848: a price in force that is zero, which is the other pricing question. */
  let pricedAtZero: boolean;
  /** Off for the pages that are only unpriced, not failing. */
  let failuresEnabled: boolean;
  /** #1956: the window's request and failure counts while failures are on. */
  let totalRequests: number;
  let failedRequests: number;
  let extraAliasFailures: {
    alias: string;
    last_failure_at: string;
    failed_requests: number;
    failed_requests_since: number | null;
  }[];

  const json = (data: unknown) =>
    new Response(JSON.stringify(data), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    dismissalsResponse = [];
    dismissalWrites = [];
    summaryRequests = [];
    lastFailureAt = '2026-09-14T09:00:00Z';
    pricingSource = 'catalog';
    summaryCost = 1.5;
    pricedAtZero = false;
    failuresEnabled = true;
    totalRequests = 20;
    failedRequests = 9;
    extraAliasFailures = [];

    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();

        if (url.startsWith('/api/v1/attention/dismissals')) {
          const method = (init?.method || 'GET').toUpperCase();
          if (method === 'GET') {
            return json({ items: dismissalsResponse });
          }
          if (method === 'DELETE') {
            const itemId = decodeURIComponent(url.split('/').pop()!);
            dismissalWrites.push({ url, method, body: null });
            dismissalsResponse = dismissalsResponse.filter(
              (existing) => existing.item_id !== itemId
            );
            return new Response(null, { status: 204 });
          }
          const body = JSON.parse(String(init!.body));
          dismissalWrites.push({ url, method, body });
          const record = {
            id: 'dismissal-1',
            item_id: decodeURIComponent(url.split('/').pop()!),
            fingerprint: body.fingerprint,
            reason: body.reason,
            snooze_until: null,
            dismissed_by_user_id: 'user-1',
            dismissed_by_username: 'Jane Doe',
            created_at: '2026-09-14T09:30:00Z',
          };
          // Upsert, as the API does: the failure marker and the unpriced
          // marker for one model are two rows.
          dismissalsResponse = [
            ...dismissalsResponse.filter(
              (existing) => existing.item_id !== record.item_id
            ),
            record,
          ];
          return json(record);
        }

        if (url.startsWith('/api/v1/ai-models/model-1/summary')) {
          summaryRequests.push(url);
          return json({
            ai_model_id: 'model-1',
            model_name: 'Reviewer model',
            provider_name: 'example-provider',
            model_identifier: 'example-model-1',
            period_start: '2026-08-15T00:00:00Z',
            period_end: '2026-09-14T23:59:59Z',
            total_requests: totalRequests,
            successful_requests: failuresEnabled
              ? totalRequests - failedRequests
              : totalRequests,
            failed_requests: failuresEnabled ? failedRequests : 0,
            last_failure_at: failuresEnabled ? lastFailureAt : null,
            last_failure_alias: failuresEnabled ? 'example/reviewer' : null,
            failed_requests_since: url.includes('failed_since') ? 2 : null,
            alias_failures: failuresEnabled
              ? [
                  {
                    alias: 'example/reviewer',
                    last_failure_at: lastFailureAt,
                    failed_requests: failedRequests,
                    failed_requests_since: url.includes('failed_since')
                      ? 2
                      : null,
                  },
                  ...extraAliasFailures,
                ]
              : [],
            token_usage: {
              prompt_tokens: 100,
              completion_tokens: 100,
              total_tokens: 200,
            },
            estimated_cost: summaryCost,
            requests_by_day: [],
            usage_by_session: [],
          });
        }

        if (url.startsWith('/api/v1/ai-models/model-1/runtime-sessions')) {
          return json({ total: 0, limit: 10, offset: 0, items: [] });
        }

        if (url.startsWith('/api/v1/ai-models/model-1/interactions')) {
          return json({ total: 0, limit: 10, offset: 0, items: [] });
        }

        if (url.includes('/api/v1/ai-models/model-1/pricing')) {
          return json({
            ai_model_id: 'model-1',
            model_alias: 'example/reviewer',
            provider_name: 'example-provider',
            source: pricingSource,
            price: {
              input_per_1m: pricedAtZero ? 0 : 3,
              output_per_1m: pricedAtZero ? 0 : 15,
              cached_input_per_1m: null,
              blended_per_1m: null,
              request_price: null,
            },
            currency: 'USD',
            override_id: null,
            effective_from: null,
            effective_until: null,
            catalog_key: 'example/reviewer',
            fetch_supported: false,
            fetch_provider_label: 'Example provider',
          });
        }

        if (url.includes('/api/v1/ai-models/model-1')) {
          return json({
            id: 'model-1',
            name: 'Reviewer model',
            provider_name: 'example-provider',
            model_identifier: 'example-model-1',
            has_api_key: true,
            meta_data: {
              gateway: { enabled: true, model_alias: 'example/reviewer' },
            },
            is_default: false,
            created_at: '2026-09-01T10:00:00Z',
            updated_at: '2026-09-14T10:00:00Z',
          });
        }

        if (url.endsWith('/api/v1/features')) {
          return json({ features: {} });
        }

        // Anything the page loads around the summary (policies, agents, the
        // session observer) answers empty: this suite is about the failure
        // line, not about those panels.
        return json({ items: [], total: 0 });
      });

    connectStub = sinon.stub(unifiedWebSocketManager, 'connect').resolves();
    subscribeStub = sinon
      .stub(unifiedWebSocketManager, 'subscribe')
      .callsFake(() => () => undefined);
  });

  afterEach(() => {
    fetchStub.restore();
    connectStub.restore();
    subscribeStub.restore();
    localStorage.clear();
  });

  const mount = async (): Promise<AIModelDetailView> => {
    const element = (await fixture(
      html`<ai-model-detail-view modelId="model-1"></ai-model-detail-view>`
    )) as AIModelDetailView;
    await waitUntil(
      () => !(element as any).loading && !(element as any).summaryLoading,
      'the model and usage summary did not finish loading'
    );
    await element.updateComplete;
    return element;
  };

  const attentionBadge = (element: AIModelDetailView) =>
    element.shadowRoot!.querySelector(
      '[data-testid="model-attention"] sl-badge'
    ) as HTMLElement;

  it('widens an empty model range once, without an empty session observer', async () => {
    totalRequests = 0;
    failuresEnabled = false;
    summaryCost = 0;
    const element = await mount();
    const root = element.shadowRoot!;
    await waitUntil(() => !!root.textContent?.includes('Show all time'));
    expect(root.querySelector('preloop-session-observer')).not.to.exist;
    const before = summaryRequests.length;
    root.querySelector<HTMLElement>('.results sl-button')!.click();
    await waitUntil(
      () =>
        summaryRequests.length > before &&
        !!root.textContent?.includes('recorded for this model')
    );
    expect(root.textContent).not.to.include('Show all time');
    expect(root.querySelector('time-range-select')).to.have.property(
      'value',
      'all'
    );
  });

  it('dismisses this model with the item id and fingerprint the inbox uses', async () => {
    const element = await mount();

    expect(attentionBadge(element).textContent!.trim()).to.equal('Attention');
    const menu = element.shadowRoot!.querySelector(
      '[data-testid="model-attention"] sl-menu'
    )!;
    menu.dispatchEvent(
      new CustomEvent('sl-select', { detail: { item: { value: 'fixed' } } })
    );
    await waitUntil(
      () => dismissalWrites.length > 0,
      'the dismissal was never written'
    );

    expect(dismissalWrites[0].method).to.equal('PUT');
    expect(decodeURIComponent(dismissalWrites[0].url)).to.contain(
      'model:example/reviewer'
    );
    expect(dismissalWrites[0].body).to.deep.equal({
      fingerprint: `last:${lastFailureAt}`,
      reason: 'fixed',
    });

    // 9 of 20 requests failed in the window: acknowledged, not healthy
    // (#1956), the same rule as the Models list.
    await waitUntil(
      () => attentionBadge(element).textContent!.trim() === 'Acknowledged',
      'the page stayed flagged after the failure was marked fixed'
    );
    expect(attentionBadge(element).getAttribute('title')).to.contain(
      'Marked fixed'
    );
    expect(
      element.shadowRoot!.querySelector('[data-testid="dismiss-model"]')
    ).to.equal(null);
  });

  const fixedMarker = () => ({
    id: 'dismissal-1',
    item_id: 'model:example/reviewer',
    fingerprint: `last:${lastFailureAt}`,
    reason: 'fixed',
    snooze_until: null,
    dismissed_by_user_id: 'user-1',
    dismissed_by_username: 'Jane Doe',
    created_at: '2026-09-14T09:30:00Z',
  });

  it('reads Acknowledged, not Healthy, when most requests failed (#1956)', async () => {
    totalRequests = 358;
    failedRequests = 215;
    dismissalsResponse = [fixedMarker()];

    const element = await mount();
    await waitUntil(
      () => attentionBadge(element)?.textContent?.trim() !== 'Attention',
      'the marker never landed'
    );

    const badge = attentionBadge(element);
    expect(badge.textContent!.trim()).to.equal('Acknowledged');
    expect(badge.getAttribute('variant')).to.equal('neutral');
    const title = badge.getAttribute('title')!;
    expect(title).to.contain('215 of 358 requests failed in 7d');
    expect(title).to.contain('Marked fixed');
  });

  it('keeps Healthy for an acknowledged model with a low failure rate (#1956)', async () => {
    totalRequests = 1000;
    failedRequests = 10;
    dismissalsResponse = [fixedMarker()];

    const element = await mount();
    await waitUntil(
      () => attentionBadge(element)?.textContent?.trim() === 'Healthy',
      'a 1% failure rate under a marker did not read Healthy'
    );
    expect(attentionBadge(element).getAttribute('variant')).to.equal('success');
  });

  it('keeps a two-alias page flagged until every alias item is dismissed', async () => {
    extraAliasFailures = [
      {
        alias: 'example/reviewer-old',
        last_failure_at: '2026-09-13T08:00:00Z',
        failed_requests: 4,
        failed_requests_since: null,
      },
    ];
    dismissalsResponse = [
      {
        id: 'dismissal-1',
        item_id: 'model:example/reviewer',
        fingerprint: `last:${lastFailureAt}`,
        reason: 'fixed',
        snooze_until: null,
        dismissed_by_user_id: 'user-1',
        dismissed_by_username: 'Jane Doe',
        created_at: '2026-09-14T09:30:00Z',
      },
    ];

    let element = await mount();
    // mount() clears loading when the model row arrives, before the summary
    // and the dismissals read finish. The next mount asks for the same
    // dismissals URL. If that read is still in flight, fetch coalescing
    // hands it the response built from this one-item list.
    await waitUntil(
      () =>
        attentionBadge(element)?.textContent?.trim() === 'Attention' &&
        (element as unknown as { dismissals: unknown[] }).dismissals.length ===
          1,
      'the first alias dismissal never landed'
    );
    element.remove();

    dismissalsResponse = [
      ...dismissalsResponse,
      {
        id: 'dismissal-2',
        item_id: 'model:example/reviewer-old',
        fingerprint: 'last:2026-09-13T08:00:00Z',
        reason: 'fixed',
        snooze_until: null,
        dismissed_by_user_id: 'user-1',
        dismissed_by_username: 'Jane Doe',
        created_at: '2026-09-14T09:35:00Z',
      },
    ];
    element = await mount();
    // 9 of 20 requests failed in the window: acknowledged, not healthy
    // (#1956), the same rule as the Models list.
    await waitUntil(
      () => attentionBadge(element)?.textContent?.trim() === 'Acknowledged',
      'the page stayed flagged after every alias was dismissed'
    );
  });

  it('counts only the failures newer than an overtaken marker', async () => {
    dismissalsResponse = [
      {
        id: 'dismissal-1',
        item_id: 'model:example/reviewer',
        fingerprint: 'last:2026-09-13T08:00:00Z',
        reason: 'fixed',
        snooze_until: null,
        dismissed_by_user_id: 'user-1',
        dismissed_by_username: 'Jane Doe',
        created_at: '2026-09-13T08:30:00Z',
      },
    ];

    const element = await mount();
    await waitUntil(
      () =>
        Boolean(
          element.shadowRoot!.querySelector('[data-testid="since-marker"]')
        ),
      'the failures-since line never rendered'
    );

    expect(attentionBadge(element).textContent!.trim()).to.equal('Attention');
    const since = element.shadowRoot!.querySelector(
      '[data-testid="since-marker"]'
    )!;
    expect(since.textContent!.replace(/\s+/g, ' ')).to.contain(
      '2 failed since fix'
    );
    const splitRequest = summaryRequests.find((url) =>
      url.includes('failed_since')
    )!;
    expect(decodeURIComponent(splitRequest)).to.contain(
      'failed_since=2026-09-13T08:00:00Z'
    );
  });

  /**
   * #848: the same marker, offered where the price itself is edited, so an
   * operator who decides a model is unpriced on purpose can say so without
   * inventing a price of $0.
   */
  describe('unpriced requests marked expected', () => {
    const unpricedMarker = (overrides: Record<string, unknown> = {}) => ({
      id: 'dismissal-unpriced',
      item_id: 'model-unpriced:example/reviewer',
      fingerprint: 'unpriced:example/reviewer',
      reason: 'expected',
      snooze_until: null,
      dismissed_by_user_id: 'user-1',
      dismissed_by_username: 'Jane Doe',
      created_at: '2026-09-14T09:30:00Z',
      ...overrides,
    });

    const menuValues = (element: AIModelDetailView) =>
      [
        ...element.shadowRoot!.querySelectorAll(
          '[data-testid="model-attention"] sl-menu sl-menu-item'
        ),
      ].map((item) => item.getAttribute('value'));

    beforeEach(() => {
      pricingSource = 'none';
      failuresEnabled = false;
    });

    it('flags an unpriced model and says what clears it', async () => {
      const element = await mount();

      expect(attentionBadge(element).textContent!.trim()).to.equal('Attention');
      const line = element.shadowRoot!.querySelector(
        '[data-testid="unpriced-attention"]'
      )!;
      const text = line.textContent!.replace(/\s+/g, ' ');
      expect(text).to.contain('No price is in force');
      expect(text).to.contain('Set a price on the model');
      expect(text).to.contain('Apply to past usage');
      expect(menuValues(element)).to.eql([
        'unpriced-expected',
        'unpriced-snoozed',
      ]);
    });

    it('writes the item id and fingerprint the Models page and inbox read', async () => {
      const element = await mount();

      element
        .shadowRoot!.querySelector('[data-testid="model-attention"] sl-menu')!
        .dispatchEvent(
          new CustomEvent('sl-select', {
            detail: { item: { value: 'unpriced-expected' } },
          })
        );
      await waitUntil(
        () => dismissalWrites.length > 0,
        'the dismissal was never written'
      );

      expect(dismissalWrites[0].method).to.equal('PUT');
      expect(decodeURIComponent(dismissalWrites[0].url)).to.contain(
        'model-unpriced:example/reviewer'
      );
      expect(dismissalWrites[0].body).to.deep.equal({
        fingerprint: 'unpriced:example/reviewer',
        reason: 'expected',
      });

      await waitUntil(
        () => attentionBadge(element).textContent!.trim() === 'Healthy',
        'the page stayed flagged after the price question was answered'
      );
      expect(attentionBadge(element).getAttribute('title')).to.contain(
        'marked expected'
      );
    });

    // A price set today does not reprice yesterday's requests until somebody
    // runs "Apply to past usage", and until then the Models list and the inbox
    // keep counting them. This page says the same thing rather than falling
    // quiet on them.
    it('still flags a priced model whose window recorded no cost', async () => {
      pricingSource = 'override';
      summaryCost = 0;

      const element = await mount();

      expect(attentionBadge(element).textContent!.trim()).to.equal('Attention');
      expect(
        element
          .shadowRoot!.querySelector('[data-testid="unpriced-attention"]')!
          .textContent!.replace(/\s+/g, ' ')
      ).to.contain('20 requests');
    });

    // A price of zero is an answer, and the inbox asks about it separately.
    it('asks nothing when the price in force is zero', async () => {
      pricingSource = 'override';
      pricedAtZero = true;
      summaryCost = 0;

      const element = await mount();

      // Nothing to say at all: no failures either, so the line is absent.
      expect(
        element.shadowRoot!.querySelector('[data-testid="model-attention"]')
      ).to.equal(null);
      expect(
        element.shadowRoot!.querySelector('[data-testid="unpriced-attention"]')
      ).to.equal(null);
    });

    it('snoozes the price question for seven days', async () => {
      const element = await mount();

      element
        .shadowRoot!.querySelector('[data-testid="model-attention"] sl-menu')!
        .dispatchEvent(
          new CustomEvent('sl-select', {
            detail: { item: { value: 'unpriced-snoozed' } },
          })
        );
      await waitUntil(
        () => dismissalWrites.length > 0,
        'the dismissal was never written'
      );

      expect(dismissalWrites[0].body).to.deep.equal({
        fingerprint: 'unpriced:example/reviewer',
        reason: 'snoozed',
        snooze_days: 7,
      });
    });

    it('reads Healthy under an active marker and offers Restore', async () => {
      dismissalsResponse = [unpricedMarker()];

      const element = await mount();

      expect(attentionBadge(element).textContent!.trim()).to.equal('Healthy');
      const marker = element.shadowRoot!.querySelector(
        '[data-testid="unpriced-marker"]'
      )!;
      expect(marker.textContent!.replace(/\s+/g, ' ')).to.contain(
        'Apply to past usage'
      );
      const restore = element.shadowRoot!.querySelector(
        '[data-testid="restore-unpriced"]'
      ) as HTMLElement;
      expect(restore).to.exist;

      restore.click();
      await waitUntil(
        () => dismissalWrites.length > 0,
        'the restore was never written'
      );
      expect(dismissalWrites[0].method).to.equal('DELETE');
      expect(decodeURIComponent(dismissalWrites[0].url)).to.contain(
        'model-unpriced:example/reviewer'
      );
      await waitUntil(
        () => attentionBadge(element).textContent!.trim() === 'Attention',
        'the page stayed healthy after the marker was restored'
      );
    });

    // The stable fingerprint again: the page is not asked twice.
    it('stays quiet while the model keeps serving unpriced requests', async () => {
      dismissalsResponse = [unpricedMarker()];

      const element = await mount();

      expect(attentionBadge(element).textContent!.trim()).to.equal('Healthy');
      expect(
        element.shadowRoot!.querySelector('[data-testid="dismiss-model"]')
      ).to.equal(null);
    });

    it('needs both markers on a page that is failing and unpriced', async () => {
      failuresEnabled = true;
      dismissalsResponse = [unpricedMarker()];

      const element = await mount();

      expect(attentionBadge(element).textContent!.trim()).to.equal('Attention');
      // Only the open claim is offered.
      expect(menuValues(element)).to.eql(['expected', 'snoozed', 'fixed']);

      element
        .shadowRoot!.querySelector('[data-testid="model-attention"] sl-menu')!
        .dispatchEvent(
          new CustomEvent('sl-select', { detail: { item: { value: 'fixed' } } })
        );
      // 9 of 20 requests failed in the window: acknowledged, not healthy
      // (#1956), the same rule as the Models list.
      await waitUntil(
        () => attentionBadge(element).textContent!.trim() === 'Acknowledged',
        'the page stayed flagged after both markers were taken'
      );
      const title = attentionBadge(element).getAttribute('title')!;
      expect(title).to.contain('Marked fixed');
      expect(title).to.contain('marked expected');
    });

    it('says nothing about price when the model has one', async () => {
      pricingSource = 'catalog';

      const element = await mount();

      expect(
        element.shadowRoot!.querySelector('[data-testid="unpriced-attention"]')
      ).to.equal(null);
      expect(
        element.shadowRoot!.querySelector('[data-testid="model-attention"]')
      ).to.equal(null);
    });
  });
});
