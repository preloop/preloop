import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import './agent-detail-view.ts';
import type { UpstreamConnections } from '../../components/upstream-connections';
import type { AgentDetailView } from './agent-detail-view';
import {
  getUserProfile,
  invalidateApiCaches,
  invalidateUserProfileCache,
} from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import {
  getConsoleSnapshotScope,
  readConsoleSnapshot,
  writeConsoleSnapshot,
} from '../../utils/console-snapshot';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../../utils/console-preferences';
import { historyStateForNavigation } from '../../utils/in-app-history';

describe('AgentDetailView', () => {
  const originalUrl = window.location.href;
  let fetchStub: sinon.SinonStub;
  let defaultFetch: (
    input: RequestInfo | URL,
    init?: RequestInit
  ) => Promise<Response>;

  function getDeepText(el: Element | null | undefined): string {
    if (!el) return '';
    let text = el.textContent || '';
    if (el.shadowRoot) {
      text += ' ' + getDeepText(el.shadowRoot);
    }
    const children = Array.from(el.children);
    for (const child of children) {
      text += ' ' + getDeepText(child);
    }
    if (el.shadowRoot) {
      const shadowChildren = Array.from(el.shadowRoot.children);
      for (const child of shadowChildren) {
        text += ' ' + getDeepText(child);
      }
    }
    return text;
  }

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');

    fetchStub = sinon.stub(window, 'fetch');
    defaultFetch = async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url === '/api/v1/auth/users/me')
        return Response.json({
          id: 'member',
          account_id: 'example',
          permissions: null,
        });

      if (url.endsWith('/credentials')) return new Response('[]');

      if (
        url.startsWith('/api/v1/agents/agent-1') &&
        !url.includes('/governance')
      ) {
        return new Response(
          JSON.stringify({
            agent: {
              id: 'agent-1',
              runtime_session_id: 'runtime-session-2',
              display_name: 'Claude Code Workspace',
              session_source_type: 'claude_code',
              session_source_id: 'claude-code-agent-1',
              session_reference: 'claude-session-2',
              enrolled_via: 'runtime_session_token',
              managed_mcp_servers: ['github', 'jira'],
              lifecycle_state: 'active',
              lifecycle_reason: null,
              lifecycle_updated_at: '2026-03-10T10:00:00Z',
              is_active_now: true,
              activity_status: 'active_now',
              turn_state: 'your_turn',
              last_seen_at: '2026-03-10T10:00:00Z',
              started_at: '2026-03-10T09:00:00Z',
              last_activity_at: '2026-03-10T10:00:00Z',
              ended_at: null,
              total_requests: 1,
              estimated_cost: 0.12,
              configured_model_alias: 'openai/gpt-5',
              configured_model_id: 'configured-model-1',
              latest_model_alias: 'openai/gpt-5',
              latest_provider_name: 'openai',
              last_request_at: '2026-03-10T09:58:00Z',
              mcp_proxy_configured: true,
              model_gateway_configured: true,
              onboarding_state: 'fully_onboarded',
              live_validation_supported: true,
              live_validation_passed: true,
              live_validation_status: 'passed',
              last_validated_at: '2026-03-10T10:01:00Z',
              owner_user_id: null,
              owner_username: null,
              owner_email: null,
            },
            aggregate: {
              session_count: 2,
              total_requests: 4,
              successful_requests: 3,
              failed_requests: 1,
              token_usage: {
                prompt_tokens: 300,
                completion_tokens: 120,
                total_tokens: 420,
              },
              estimated_cost: 0.57,
              latest_model_alias: 'openai/gpt-5',
              latest_provider_name: 'openai',
              last_request_at: '2026-03-10T09:58:00Z',
            },
            usage_by_model: [
              {
                ai_model_id: 'model-1',
                model_alias: 'openai/gpt-5',
                provider_name: 'openai',
                request_count: 4,
                token_usage: {
                  prompt_tokens: 300,
                  completion_tokens: 120,
                  total_tokens: 420,
                },
                estimated_cost: 0.57,
                unpriced_request_count: 0,
              },
            ],
            activity_by_server: [
              {
                server_name: 'github',
                call_count: 2,
                successful_calls: 2,
                failed_calls: 0,
                last_activity_at: '2026-03-10T10:00:00Z',
              },
            ],
            activity_by_tool: [
              {
                server_name: 'github',
                tool_name: 'search_issues',
                call_count: 2,
                successful_calls: 2,
                failed_calls: 0,
                last_activity_at: '2026-03-10T10:00:00Z',
              },
            ],
            sessions: [
              {
                id: 'runtime-session-2',
                session_source_type: 'claude_code',
                session_source_id: 'workspace-2',
                session_reference: null,
                runtime_principal_type: 'claude_code',
                runtime_principal_id: 'claude-code-agent-1',
                runtime_principal_name: 'Claude Code Workspace',
                started_at: '2026-03-10T09:30:00Z',
                last_activity_at: '2026-03-10T09:59:00Z',
                ended_at: null,
                flow_id: null,
                flow_name: null,
                flow_execution_id: null,
                latest_model_alias: 'openai/gpt-5',
                latest_provider_name: 'openai',
                is_active_now: true,
                activity_status: 'active_now',
                total_requests: 1,
                successful_requests: 1,
                failed_requests: 0,
                token_usage: {
                  prompt_tokens: 100,
                  completion_tokens: 20,
                  total_tokens: 120,
                },
                estimated_cost: 0.12,
                last_request_at: '2026-03-10T09:59:00Z',
              },
            ],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }

      if (url === '/api/v1/account/governance-defaults') {
        return new Response(
          JSON.stringify({
            defaults: {
              native_tool_approvals: null,
              approval_workflow_id: null,
            },
            override_agent_ids: [],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }

      if (url === '/api/v1/agents/agent-1/governance') {
        if (init?.method === 'PUT') {
          // Echo the submitted config back, as the real endpoint does.
          const submitted = JSON.parse(String(init.body));
          return new Response(
            JSON.stringify({
              subject_type: 'managed_agents',
              subject_id: 'agent-1',
              config: {
                allowed_models: [],
                model_budgets: {},
                tool_rules: {},
                ...submitted,
              },
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        return new Response(
          JSON.stringify({
            subject_type: 'managed_agents',
            subject_id: 'agent-1',
            config: {
              allowed_models: ['openai/gpt-5'],
              model_budgets: {
                'openai/gpt-5': { monthly_usd_limit: 25 },
              },
              tool_rules: {
                search_issues: [{ action: 'allow', condition_type: 'simple' }],
              },
            },
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }

      if (url === '/api/v1/runtime-sessions/runtime-session-2') {
        return new Response(
          JSON.stringify({
            period_start: '2026-03-01T00:00:00Z',
            period_end: '2026-03-10T23:59:59Z',
            session: {
              id: 'runtime-session-2',
              session_source_type: 'claude_code',
              session_source_id: 'workspace-2',
              session_reference: null,
              runtime_principal_type: 'claude_code',
              runtime_principal_id: 'claude-code-agent-1',
              runtime_principal_name: 'Claude Code Workspace',
              started_at: '2026-03-10T09:30:00Z',
              last_activity_at: '2026-03-10T09:59:00Z',
              ended_at: null,
              flow_id: null,
              flow_name: null,
              flow_execution_id: null,
              latest_model_alias: 'openai/gpt-5',
              latest_provider_name: 'openai',
              is_active_now: true,
              activity_status: 'active_now',
              total_requests: 1,
              successful_requests: 1,
              failed_requests: 0,
              token_usage: {
                prompt_tokens: 100,
                completion_tokens: 20,
                total_tokens: 120,
              },
              estimated_cost: 0.12,
              last_request_at: '2026-03-10T09:59:00Z',
            },
            usage_by_model: [],
            interactions: {
              period_start: '2026-03-01T00:00:00Z',
              period_end: '2026-03-10T23:59:59Z',
              query: null,
              total: 0,
              limit: 10,
              offset: 0,
              items: [],
            },
            activity_timeline: [
              {
                activity_type: 'tool_call',
                timestamp: '2026-03-10T09:59:00Z',
                title: 'github / search_issues',
                summary: 'Completed successfully',
                status: 'success',
                api_usage_id: null,
                tool_name: 'search_issues',
                server_name: 'github',
                auth_subject_type: null,
                api_key_id: null,
                api_key_name: null,
                estimated_cost: null,
                total_tokens: null,
              },
            ],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }

      if (url === '/api/v1/users') {
        return new Response(JSON.stringify({ users: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }

      if (url === '/api/v1/tools') {
        return new Response(
          JSON.stringify([
            {
              name: 'search_issues',
              description: 'Search GitHub issues',
              schema: {
                properties: {
                  query: { type: 'string' },
                },
              },
            },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }

      if (url === '/api/v1/approval-routes?include_generated=false') {
        return new Response(
          JSON.stringify([
            {
              id: 'wf-1',
              name: 'Default Approval',
              approval_type: 'standard',
            },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }

      if (url === '/api/v1/features') {
        return new Response(JSON.stringify({ features: {} }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }

      if (url === '/api/v1/mcp-servers') {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }

      if (url === '/api/v1/flows') {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }

      if (
        url.includes(
          '/api/v1/runtime-sessions/runtime-session-2/gateway-events'
        )
      ) {
        return new Response(
          JSON.stringify({
            logs: [
              {
                id: 'event-1',
                timestamp: '2026-03-10T09:58:00Z',
                type: 'model_gateway_call',
                payload: {
                  api_usage_id: 'usage-1',
                  model_alias: 'openai/gpt-5',
                  provider_name: 'openai',
                  outcome: 'success',
                  estimated_cost: 0.12,
                  total_tokens: 120,
                  prompt_tokens: 100,
                  completion_tokens: 20,
                  status_code: 200,
                  method: 'POST',
                  endpoint: '/openai/v1/responses',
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

      if (url.includes('/api/v1/runtime-sessions/runtime-session-2/activity')) {
        return new Response(
          JSON.stringify({
            items: [
              {
                activity_type: 'tool_call',
                timestamp: '2026-03-10T09:59:00Z',
                title: 'github / search_issues',
                summary: 'Completed successfully',
                status: 'success',
                api_usage_id: null,
                tool_name: 'search_issues',
                server_name: 'github',
                auth_subject_type: null,
                api_key_id: null,
                api_key_name: null,
                estimated_cost: null,
                total_tokens: null,
              },
            ],
          }),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }
        );
      }

      if (url === '/api/v1/ai-models') {
        return new Response(
          JSON.stringify([
            {
              id: 'model-openai-gpt-5',
              name: 'openai/gpt-5',
              provider_name: 'openai',
              model_identifier: 'gpt-5',
            },
            {
              id: 'model-anthropic-claude',
              name: 'anthropic/claude-sonnet-4',
              provider_name: 'anthropic',
              model_identifier: 'claude-sonnet-4',
            },
          ]),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }
        );
      }

      return new Response(
        JSON.stringify({ detail: `Unhandled request: ${url}` }),
        { status: 500, headers: { 'Content-Type': 'application/json' } }
      );
    };
    fetchStub.callsFake(defaultFetch);
  });

  afterEach(() => {
    window.history.replaceState(null, '', originalUrl);
    fetchStub.restore();
    localStorage.clear();
  });

  async function showTab(element: AgentDetailView, tab: string): Promise<void> {
    const button = element.shadowRoot!.querySelector<HTMLElement>(
      `sl-tab[panel="${tab}"]`
    )!;
    expect(button, `${tab} tab`).to.exist;
    button.click();
    await element.updateComplete;
    expect(new URL(window.location.href).searchParams.get('tab')).to.equal(tab);
  }

  for (const admin of [true, false]) {
    it(`opens the key's agent access link and gates the preview (admin ${admin})`, async () => {
      setNewConsoleForTest(true);
      setConsoleSession({
        enabled: true,
        permissions: admin ? ['manage_account'] : ['view_agents'],
        cache: new ConsoleReadCache({
          account: 'one',
          scope: 'own',
          person: 'one',
          effectivePerson: 'one',
          accessRevision: '1',
        }),
      });
      try {
        const element = document.createElement(
          'agent-detail-view'
        ) as AgentDetailView;
        element.onBeforeEnter({
          params: { agentId: 'agent-1' },
          search: '?tab=access',
        });
        await fixture(element);
        // The key's link opens Access: What this allows, then connections.
        await waitUntil(
          () => element.shadowRoot!.querySelector('[data-credentials-tab]'),
          'Access tab',
          { timeout: 4000 }
        );
        expect(
          element
            .shadowRoot!.querySelector('[role="tab"][aria-selected="true"]')
            ?.textContent?.trim()
        ).to.equal('Access');
        const block = element.shadowRoot!.querySelector(
          'effective-access-preview'
        );
        expect(!!block).to.equal(admin);
        if (admin) {
          expect(block!.subject).to.deep.equal({
            kind: 'agent',
            id: 'agent-1',
          });
          expect(block!.collapsed).to.equal(true);
        }
      } finally {
        setConsoleSession(null);
        resetConsolePreferencesForTest();
      }
    });
  }

  it('honors a pinned session deep link and clears it when the next agent has no session parameter', async () => {
    window.history.replaceState(
      null,
      '',
      '/console/agents/old-agent?session=old-session'
    );
    const element = document.createElement(
      'agent-detail-view'
    ) as AgentDetailView;
    element.onBeforeEnter({
      params: { agentId: 'agent-1' },
      search: '?session=runtime-session-1',
    });
    await fixture(element);
    await waitUntil(
      () => !!element.shadowRoot?.querySelector('preloop-session-observer')
    );
    const observer = element.shadowRoot!.querySelector(
      'preloop-session-observer'
    ) as any;
    expect(observer.selectedSessionId).to.equal('runtime-session-1');
    // The session pane sits in the tab, not in a card inside the tab panel.
    const card = observer.closest('sl-card') as HTMLElement;
    expect(card.classList.contains('flat')).to.be.true;
    await (card as any).updateComplete;
    const base = card.shadowRoot!.querySelector(
      '[part~="base"]'
    ) as HTMLElement;
    expect(getComputedStyle(base).borderTopWidth).to.equal('0px');
    observer.dispatchEvent(
      new CustomEvent('session-selected', {
        detail: { sessionId: 'runtime-session-2' },
      })
    );
    expect(new URLSearchParams(location.search).get('session')).to.equal(
      'runtime-session-2'
    );
    window.history.replaceState(null, '', '/console/agents/agent-2');
    element.onBeforeEnter({ params: { agentId: 'agent-2' } });
    expect((element as any).selectedSessionId).to.equal(null);
  });

  describe('manual setup', () => {
    const manualSetup = (pending: boolean) => ({
      agent_id: 'agent-1',
      agent_kind: 'claude_code',
      display_name: 'Claude Code Workspace',
      pending: pending
        ? {
            enrollment_id: 'enrollment-1',
            status: 'pending_local_config',
            created_at: '2026-03-10T10:00:00Z',
            expires_at: '2026-03-17T10:00:00Z',
          }
        : null,
      instructions: {
        files: [
          {
            path: '~/.claude/settings.json',
            format: 'json',
            exists: false,
            merge: { env: { ANTHROPIC_API_KEY: '<AGENT_KEY>' } },
            remove: [],
            host_source: null,
          },
        ],
        env: {},
        settings_flag: null,
        limitations: [],
      },
      resume_command: 'preloop agents onboard --resume "Claude Code Workspace"',
    });

    /** Serve agent-1 in the given onboarding state, plus its manual setup. */
    function serveAgent(state: { onboarding: string; pending: boolean }) {
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = typeof input === 'string' ? input : input.toString();
          if (url.endsWith('/api/v1/agents/agent-1/manual-setup')) {
            return new Response(JSON.stringify(manualSetup(state.pending)), {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            });
          }
          if (url.endsWith('/enrollments/enrollment-1/cancel')) {
            state.onboarding = 'incomplete';
            state.pending = false;
            return new Response(
              JSON.stringify({
                enrollment: { id: 'enrollment-1', status: 'cancelled' },
                removed: { credentials: 1, ai_models: 0, agent: 'kept' },
              }),
              { status: 200, headers: { 'Content-Type': 'application/json' } }
            );
          }
          const response = await defaultFetch(input, init);
          if (
            url.startsWith('/api/v1/agents/agent-1') &&
            !url.includes('/governance')
          ) {
            const body = await response.json();
            body.agent.onboarding_state = state.onboarding;
            return new Response(JSON.stringify(body), {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            });
          }
          return response;
        }
      );
    }

    it('links the waiting status to setup in Credentials and preserves the cancel report', async () => {
      const state = { onboarding: 'waiting_for_local_config', pending: true };
      serveAgent(state);
      const el = await fixture<AgentDetailView>(
        html`<agent-detail-view .agentId=${'agent-1'}></agent-detail-view>`
      );
      await waitUntil(() => !(el as any).loading && !!(el as any).agent);
      await el.updateComplete;

      expect(el.shadowRoot!.querySelector('agent-manual-setup')).to.not.exist;
      const link = el.shadowRoot!.querySelector<HTMLAnchorElement>(
        '[data-manual-setup-link]'
      )!;
      expect(link.getAttribute('href')).to.equal(
        '/console/agents/agent-1?tab=credentials'
      );
      link.click();
      await el.updateComplete;
      expect(new URL(window.location.href).searchParams.get('tab')).to.equal(
        'credentials'
      );
      const credentials = el.shadowRoot!.querySelector(
        '[data-credentials-tab]'
      )!;
      expect(credentials.hasAttribute('hidden')).to.equal(false);
      const panel = credentials.querySelector('agent-manual-setup')!;
      await waitUntil(
        () => panel.shadowRoot?.querySelector('[data-manual-setup-pending]'),
        'pending notice'
      );
      expect(getDeepText(panel)).to.include('Waiting for local configuration');
      expect(
        el.shadowRoot!.querySelector('.status-chip')!.textContent!.trim()
      ).to.equal('Waiting for local configuration');
      expect(el.shadowRoot!.querySelector('[data-manual-setup-banner]')).to.not
        .exist;

      // Cancelling reloads the agent and keeps the panel's report on screen.
      (
        panel.shadowRoot!.querySelector(
          '[data-manual-setup-cancel]'
        ) as HTMLElement
      ).click();
      await panel.updateComplete;
      (
        panel.shadowRoot!.querySelector(
          '[data-manual-setup-cancel-confirm]'
        ) as HTMLElement
      ).click();
      await waitUntil(
        () => (el as any).agent?.onboarding_state === 'incomplete',
        'agent reloaded after cancel'
      );
      await el.updateComplete;
      const report = el
        .shadowRoot!.querySelector('[data-credentials-tab] agent-manual-setup')!
        .shadowRoot!.querySelector('[data-manual-setup-cancelled]');
      expect(report, 'cancel report').to.exist;
      expect(report!.textContent).to.include('The agent was kept.');
    });

    it('resumes unverified applications without recovering or minting a key', async () => {
      const el = await fixture<AgentDetailView>(
        html`<agent-detail-view .agentId=${'agent-1'}></agent-detail-view>`
      );
      const view = el as any;
      await waitUntil(
        () => !view.loading && !!view.agent && !view.spendLoading
      );
      view.agent = {
        ...view.agent,
        enrolled_via: 'operator_registration',
        onboarding_state: 'incomplete',
        total_requests: 0,
        last_request_at: null,
      };
      view.aggregate = null;
      view.canManageAgents = true;
      await el.updateComplete;
      const link = el.shadowRoot!.querySelector<HTMLAnchorElement>(
        '[data-manual-setup-link]'
      )!;
      expect(link.textContent).to.contain('Resume setup');
      link.click();
      await el.updateComplete;
      const setup = el.shadowRoot!.querySelector('[data-sdk-setup]')!;
      expect(setup.textContent).to.contain('PRELOOP_GATEWAY_KEY');
      expect(setup.textContent).to.contain('openai/gpt-5');
      expect(
        fetchStub
          .getCalls()
          .some(
            (c) =>
              String(c.args[0]).endsWith('/credentials') &&
              c.args[1]?.method === 'POST'
          )
      ).to.equal(false);
      view.aggregate = { total_requests: 1 };
      await el.updateComplete;
      expect(el.shadowRoot!.querySelector('[data-manual-setup-link]')).not.to
        .exist;
    });

    it('loads credentials and open manual setup only inside Credentials, retaining them between tabs', async () => {
      const state = { onboarding: 'fully_onboarded', pending: false };
      serveAgent(state);
      const el = await fixture<AgentDetailView>(
        html`<agent-detail-view .agentId=${'agent-1'}></agent-detail-view>`
      );
      await waitUntil(() => !(el as any).loading && !!(el as any).agent);
      await el.updateComplete;

      expect(el.shadowRoot!.querySelector('[data-manual-setup-banner]')).to.not
        .exist;
      const lookups = () =>
        fetchStub
          .getCalls()
          .filter((call) => String(call.args[0]).includes('/manual-setup'));
      expect(el.shadowRoot!.querySelector('agent-manual-setup')).to.not.exist;
      expect(el.shadowRoot!.querySelector('agent-credentials-card')).to.not
        .exist;
      expect(lookups()).to.have.length(0);

      await showTab(el, 'credentials');
      const entry = el.shadowRoot!.querySelector('[data-manual-setup-entry]')!;
      expect(entry.tagName).to.equal('SECTION');
      expect(entry.querySelector('h3')!.textContent!.trim()).to.equal(
        'Set up manually'
      );
      const card = el.shadowRoot!.querySelector('agent-credentials-card')!;
      expect(
        card.compareDocumentPosition(entry) & Node.DOCUMENT_POSITION_FOLLOWING
      ).to.be.greaterThan(0);
      await waitUntil(
        () => entry.querySelector('agent-manual-setup'),
        'panel after opening'
      );
      await waitUntil(() => lookups().length === 1, 'manual setup lookup');
      const panel = entry.querySelector('agent-manual-setup');
      await showTab(el, 'sessions');
      expect(
        el
          .shadowRoot!.querySelector('[data-credentials-tab]')!
          .hasAttribute('hidden')
      ).to.equal(true);
      await showTab(el, 'credentials');
      expect(el.shadowRoot!.querySelector('agent-credentials-card')).to.equal(
        card
      );
      expect(entry.querySelector('agent-manual-setup')).to.equal(panel);
      expect(lookups()).to.have.length(1);
    });
  });

  describe('Credentials and Extensions tabs', () => {
    beforeEach(() => {
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = String(input);
          if (url === '/api/v1/auth/users/me') {
            return new Response(
              JSON.stringify({ id: 'user-1', permissions: ['view_agents'] })
            );
          }
          if (url.includes('/discovery-extensions?')) {
            return new Response(
              JSON.stringify({
                items: [],
                next_cursor: null,
                completeness: 'complete',
              })
            );
          }
          if (url.includes('/extension-approvals?')) {
            return new Response(
              JSON.stringify({ items: [], next_cursor: null })
            );
          }
          if (url.startsWith('/api/v1/agents/agent-2?')) {
            const body = await (
              await defaultFetch(url.replace('agent-2', 'agent-1'), init)
            ).json();
            body.agent = { ...body.agent, id: 'agent-2', agent_kind: 'codex' };
            return new Response(JSON.stringify(body));
          }
          return defaultFetch(input, init);
        }
      );
    });

    const extensionReads = () =>
      fetchStub
        .getCalls()
        .filter((call) =>
          String(call.args[0]).includes('/discovery-extensions?')
        );

    for (const frame of [null, false, true]) {
      for (const tab of ['tools', 'credentials']) {
        it(`opens the assigned connection from ${tab} (frame=${frame})`, async () => {
          if (frame !== null) setNewConsoleForTest(frame);
          try {
            const search = `?tab=${tab}&assign=records`;
            history.replaceState(null, '', search);
            const element = document.createElement(
              'agent-detail-view'
            ) as AgentDetailView;
            element.onBeforeEnter({ params: { agentId: 'agent-1' }, search });
            await fixture(element);
            // Tools mounts assignments after the editor load settles, even
            // when governance is refused. Credentials only needs identity.
            await waitUntil(
              () =>
                !element['loading'] &&
                (tab !== 'tools' ||
                  element['editorContextReady'] ||
                  !!element['editorContextError']),
              `agent and ${tab} to finish loading`
            );
            await element.updateComplete;
            const root = element.shadowRoot!;
            if (frame) {
              const active = root.querySelector(
                '[role="tab"][aria-selected="true"]'
              );
              expect(active?.getAttribute('data-tab')).to.equal(
                tab === 'tools' ? 'rules' : 'access'
              );
            } else {
              const selected = root.querySelector(`sl-tab[panel="${tab}"]`);
              expect(selected?.hasAttribute('active')).to.equal(true);
            }
            const connections = root.querySelectorAll<UpstreamConnections>(
              'upstream-connections'
            );
            expect(connections.length).to.equal(1);
            expect(connections[0].principalId).to.equal('agent-1');
            expect(connections[0].focusServer).to.equal('records');
            expect(!!connections[0].closest('[data-credentials-tab]')).to.equal(
              tab === 'credentials'
            );
            expect(new URLSearchParams(location.search).get('assign')).to.equal(
              'records'
            );
            expect(
              fetchStub
                .getCalls()
                .some((c) => (c.args[1]?.method ?? 'GET') !== 'GET')
            ).to.be.false;
          } finally {
            resetConsolePreferencesForTest();
          }
        });
      }
    }

    it('keeps the plain Tools bookmark on Tools', async () => {
      const element = document.createElement(
        'agent-detail-view'
      ) as AgentDetailView;
      element.onBeforeEnter({
        params: { agentId: 'agent-1' },
        search: '?tab=tools',
      });
      await fixture(element);
      await waitUntil(() => !(element as any).loading);
      await element.updateComplete;
      expect(
        element
          .shadowRoot!.querySelector('sl-tab[panel="tools"]')
          ?.hasAttribute('active')
      ).to.equal(true);
      expect(
        !!element.shadowRoot!.querySelector('[data-credentials-tab]')
      ).to.equal(false);
    });

    for (const tab of ['credentials', 'extensions'] as const) {
      it(`opens a ${tab} deep link and selects its navigation tab`, async () => {
        const element = document.createElement(
          'agent-detail-view'
        ) as AgentDetailView;
        element.onBeforeEnter({
          params: { agentId: 'agent-1' },
          search: `?tab=${tab}`,
        });
        await fixture(element);
        await waitUntil(() => !(element as any).loading);
        await element.updateComplete;
        const selected = element.shadowRoot!.querySelector(
          `sl-tab[panel="${tab}"]`
        ) as any;
        expect(selected.active).to.equal(true);
        const content = element.shadowRoot!.querySelector(
          tab === 'credentials'
            ? '[data-credentials-tab]'
            : '[data-testid="agent-extensions"]'
        )!;
        expect(content, 'tab content').to.exist;
        expect(content.hasAttribute('hidden')).to.equal(false);
        if (tab === 'credentials') {
          expect(content.querySelector('agent-credentials-card')).to.exist;
          expect(content.querySelector('agent-manual-setup')).to.exist;
          expect(extensionReads()).to.have.length(0);
        } else {
          await waitUntil(() => extensionReads().length === 1);
          expect(String(extensionReads()[0].args[0])).to.include(
            'agent_kind=claude_code'
          );
        }
      });
    }

    it('loads the kind inventory only on first show, retains it and shows known counts', async () => {
      const element = await fixture<AgentDetailView>(
        html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
      );
      await waitUntil(() => !(element as any).loading);
      await element.updateComplete;
      const tab = element.shadowRoot!.querySelector(
        'sl-tab[panel="extensions"]'
      )!;
      expect(tab.textContent!.trim()).to.equal('Extensions');
      expect(element.shadowRoot!.querySelector('extension-inventory')).to.not
        .exist;
      expect(extensionReads()).to.have.length(0);
      const tabs = [...element.shadowRoot!.querySelectorAll('sl-tab')];
      expect(
        tabs.slice(-2).map((item) => item.getAttribute('panel'))
      ).to.deep.equal(['extensions', 'credentials']);
      await showTab(element, 'extensions');
      const section = element.shadowRoot!.querySelector(
        '[data-testid="agent-extensions"]'
      )!;
      expect(section.tagName).to.equal('SECTION');
      expect(section.textContent).to.include(
        'Extensions reported for claude_code agents in this account'
      );
      expect(section.querySelector('a')!.getAttribute('href')).to.equal(
        '/console/agents?section=extensions'
      );
      const inventory = section.querySelector('extension-inventory') as any;
      expect(inventory.agentKind).to.equal('claude_code');
      await waitUntil(() => tab.textContent!.includes('Extensions (0)'));
      expect(extensionReads()).to.have.length(1);
      for (const [count, more, label] of [
        [63, false, 'Extensions (63)'],
        [200, true, 'Extensions (200+)'],
      ] as const) {
        inventory.dispatchEvent(
          new CustomEvent('extensions-loaded', { detail: { count, more } })
        );
        await element.updateComplete;
        expect(tab.textContent!.trim()).to.equal(label);
      }
      await showTab(element, 'sessions');
      expect(section.hasAttribute('hidden')).to.equal(true);
      await showTab(element, 'extensions');
      expect(section.hasAttribute('hidden')).to.equal(false);
      expect(section.querySelector('extension-inventory')).to.equal(inventory);
      expect(extensionReads()).to.have.length(1);

      element.onBeforeEnter({
        params: { agentId: 'agent-2' },
        search: '?tab=sessions',
      });
      await waitUntil(
        () =>
          !(element as any).loading && (element as any).agent?.id === 'agent-2'
      );
      await element.updateComplete;
      expect(element.shadowRoot!.querySelector('extension-inventory')).to.not
        .exist;
      expect(
        element
          .shadowRoot!.querySelector('sl-tab[panel="extensions"]')!
          .textContent!.trim()
      ).to.equal('Extensions');
      await showTab(element, 'extensions');
      await waitUntil(() => extensionReads().length === 2);
      expect(String(extensionReads()[1].args[0])).to.include(
        'agent_kind=codex'
      );
    });
  });

  it('distinguishes never-run, failed and unsupported checks without claiming they are disabled', async () => {
    const element = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    await waitUntil(
      () => !!(element as any).agent && !(element as any).loading
    );
    for (const [status, supported, label] of [
      ['not_run', true, 'Not checked'],
      ['failed', true, 'Last check failed'],
      ['not_run', false, 'No live check'],
    ] as const) {
      (element as any).agent = {
        ...(element as any).agent,
        live_validation_status: status,
        live_validation_supported: supported,
      };
      await element.updateComplete;
      expect(
        element.shadowRoot?.querySelector('.agent-settings')?.textContent
      ).to.contain(label);
      expect(
        element.shadowRoot?.querySelector('.badge-row')?.textContent
      ).not.to.contain('Live check: off');
    }
    (element as any).agent = { ...(element as any).agent, is_shared: true };
    await element.updateComplete;
    expect(
      element.shadowRoot?.querySelector('.agent-settings summary')?.textContent
    ).not.to.contain('Session permissions:');
  });

  describe('live desktop (#870)', () => {
    const endpoint = {
      id: '00000000-0000-4000-8000-000000000001',
      endpoint_id: 'host-endpoint-1',
      hostname: 'agent-vm.example.com',
      display: ':99',
      managed_agent_id: 'agent-1',
      runner_id: null,
      state: 'online',
      last_seen_at: '2026-10-11T18:00:00Z',
      active_view: null,
    };

    function withEndpoints(respond: () => Response) {
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = input.toString();
          if (url.startsWith('/api/v1/desktop/endpoints?')) return respond();
          return defaultFetch(input, init);
        }
      );
    }

    const desktopTab = (el: AgentDetailView) =>
      el.shadowRoot!.querySelector('sl-tab[panel="desktop"]');

    describe('Enable desktop (#1566)', () => {
      const disclosure = (el: AgentDetailView) =>
        el.shadowRoot!.querySelector('[data-testid="desktop-enable"]');

      function withDesktopEnable({
        shared = false,
        lifecycle = 'active',
        enabled = true,
        permissions = ['manage_agents'],
        endpoints = () => [] as (typeof endpoint)[],
      } = {}) {
        const json = (body: unknown) =>
          new Response(JSON.stringify(body), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        fetchStub.callsFake(
          async (input: RequestInfo | URL, init?: RequestInit) => {
            const url = input.toString();
            if (url === '/api/v1/features') {
              return json({ features: { desktop_views: enabled } });
            }
            if (url === '/api/v1/auth/users/me') {
              return json({ id: 'user-1', permissions });
            }
            if (url.startsWith('/api/v1/desktop/endpoints?')) {
              return json({ endpoints: endpoints() });
            }
            const response = await defaultFetch(input, init);
            if (
              url.startsWith('/api/v1/agents/agent-1') &&
              !url.includes('/governance')
            ) {
              const body = await response.json();
              body.agent.is_shared = shared;
              body.agent.lifecycle_state = lifecycle;
              return json(body);
            }
            return response;
          }
        );
      }

      async function loadedView(): Promise<AgentDetailView> {
        const el = await fixture<AgentDetailView>(
          html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
        );
        await waitUntil(
          () => !(el as any).loading && (el as any).currentUserId === 'user-1',
          'agent, feature flags and desktop permissions loaded'
        );
        await el.updateComplete;
        return el;
      }

      for (const allowed of [false, true]) {
        it(`renders approval readiness only with policy permission (${allowed})`, async () => {
          withDesktopEnable({
            permissions: allowed ? ['view_policies'] : ['view_agents'],
          });
          const el = await loadedView();
          for (const tab of ['sessions', 'tools']) {
            (el as any).activeTab = tab;
            if (tab === 'tools')
              await waitUntil(() => (el as any).editorContextReady);
            await el.updateComplete;
            expect(
              !!el.shadowRoot!.querySelector('approval-readiness')
            ).to.equal(allowed, tab);
          }
        });
      }

      for (const { name, config, visible } of [
        {
          name: 'active non-shared agent with permission and no endpoint',
          config: {},
          visible: true,
        },
        { name: 'shared agent', config: { shared: true }, visible: false },
        {
          name: 'inactive agent',
          config: { lifecycle: 'inactive' },
          visible: false,
        },
        {
          name: 'desktop feature disabled',
          config: { enabled: false },
          visible: false,
        },
        {
          name: 'manage_agents permission missing',
          config: { permissions: [] },
          visible: false,
        },
        {
          name: 'online endpoint already registered',
          config: { endpoints: () => [endpoint] },
          visible: false,
        },
      ]) {
        it(`${visible ? 'shows' : 'hides'} the disclosure for an ${name}`, async () => {
          withDesktopEnable(config);
          const el = await loadedView();
          expect(disclosure(el) !== null).to.equal(visible);
          if (visible) {
            const installer = disclosure(el)!.querySelector(
              'desktop-enable'
            ) as any;
            expect(installer).to.exist;
            expect(installer.agentId).to.equal('agent-1');
          }
        });
      }

      it('retries endpoint discovery after desktop-installed until the Desktop tab appears', async () => {
        let online = false;
        const endpoints = sinon.spy(() => (online ? [endpoint] : []));
        withDesktopEnable({ endpoints });
        const el = await loadedView();
        expect(endpoints.callCount).to.equal(1);
        expect(desktopTab(el)).to.be.null;
        const loadEndpoints = sinon.spy(el as any, 'loadDesktopEndpoints');
        const clock = sinon.useFakeTimers({
          toFake: ['setTimeout', 'clearTimeout'],
        });
        try {
          disclosure(el)!
            .querySelector('desktop-enable')!
            .dispatchEvent(
              new CustomEvent('desktop-installed', {
                bubbles: true,
                composed: true,
              })
            );
          // Response body reads are asynchronous even with a fake clock.
          // Wait for discovery to finish before advancing the retry timer.
          await loadEndpoints.firstCall.returnValue;
          expect(endpoints.callCount).to.equal(2);
          expect(disclosure(el)).to.exist;
          online = true;
          await clock.tickAsync(3000);
          await loadEndpoints.secondCall.returnValue;
          await el.updateComplete;
          expect(endpoints.callCount).to.equal(3);
          expect(desktopTab(el)).to.exist;
          expect(disclosure(el)).to.be.null;
          await clock.tickAsync(10000);
          expect(endpoints.callCount).to.equal(3);
        } finally {
          el.remove();
          loadEndpoints.restore();
          clock.restore();
        }
      });
    });

    it('shows a Desktop tab with the viewer when an online endpoint is linked', async () => {
      withEndpoints(
        () =>
          new Response(JSON.stringify({ endpoints: [endpoint] }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          })
      );
      const el = await fixture<AgentDetailView>(
        html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
      );
      await waitUntil(() => desktopTab(el), 'Desktop tab', { timeout: 5000 });
      const lookup = fetchStub
        .getCalls()
        .map((call) => call.args[0].toString())
        .find((url) => url.startsWith('/api/v1/desktop/endpoints?'))!;
      expect(lookup).to.contain('managed_agent_id=agent-1');
      expect(lookup).to.contain('state=online');
      expect(desktopTab(el)!.textContent).to.contain('Desktop');

      (el as any).activeTab = 'desktop';
      await el.updateComplete;
      const card = el.shadowRoot!.querySelector('.desktop-tab')!;
      expect(card.textContent).to.contain('agent-vm.example.com');
      const viewer = card.querySelector('desktop-view') as any;
      expect(viewer).to.exist;
      expect(viewer.endpointId).to.equal(endpoint.id);
      await viewer.updateComplete;
      // Nothing opens until the operator asks.
      expect(viewer.viewerState).to.equal('idle');
      expect(
        viewer.shadowRoot.querySelector('sl-button.open').textContent
      ).to.contain('Open live view');
    });

    it('has no Desktop tab when the server has desktop views off (404)', async () => {
      withEndpoints(
        () =>
          new Response(
            JSON.stringify({
              detail: { code: 'desktop_views_disabled', message: 'off' },
            }),
            { status: 404, headers: { 'Content-Type': 'application/json' } }
          )
      );
      const el = await fixture<AgentDetailView>(
        html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
      );
      await waitUntil(() => !(el as any).loading);
      await waitUntil(() =>
        fetchStub
          .getCalls()
          .some((call) =>
            call.args[0].toString().startsWith('/api/v1/desktop/endpoints?')
          )
      );
      await new Promise((resolve) => setTimeout(resolve, 50));
      await el.updateComplete;
      expect(desktopTab(el)).to.be.null;
    });

    it('has no Desktop tab when no linked endpoint is online', async () => {
      withEndpoints(
        () =>
          new Response(
            JSON.stringify({ endpoints: [{ ...endpoint, state: 'offline' }] }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          )
      );
      const el = await fixture<AgentDetailView>(
        html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
      );
      await waitUntil(() => !(el as any).loading);
      await new Promise((resolve) => setTimeout(resolve, 100));
      await el.updateComplete;
      expect(desktopTab(el)).to.be.null;
    });
  });

  // D-05: the strip states the without-subscriptions estimate beside spend.
  it('states what the spend would have been without subscriptions', async () => {
    const el = await fixture<any>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    await waitUntil(
      () =>
        el.aggregate && !el.spendLoading && el.classicPermission('view_cost'),
      'authorized spend loaded'
    );
    el.aggregate = {
      ...el.aggregate,
      estimated_cost: 0.16,
      unpriced_requests: 0,
      subscription_usage: {
        request_count: 3,
        prompt_tokens: 3000,
        completion_tokens: 300,
        total_tokens: 3300,
        api_equivalent_cost: 1.75,
        api_equivalent_cost_is_estimate: true,
        covered_requests: 3,
        coverage: 1,
        billed: null,
        billed_available: false,
      },
    };
    el.requestUpdate();
    await el.updateComplete;
    const line = el.shadowRoot.querySelector(
      '[data-testid="agent-without-subscriptions"]'
    );
    expect(line.textContent.replace(/\s+/g, ' ').trim()).to.equal(
      'plus subscription, about $1.75 at list price'
    );
    expect(line.getAttribute('title')).to.contain('an estimate, not a bill');
    // A missing price makes the billed part a lower bound, nothing more.
    for (const unpriced_requests of [1, null]) {
      el.aggregate = { ...el.aggregate, unpriced_requests };
      await el.updateComplete;
      expect(
        el.shadowRoot
          .querySelector('[data-testid="agent-spend"]')
          .textContent.trim()
      ).to.equal('≥ $0.16 est.');
    }
  });

  it('says unpriced or a lower bound instead of a false zero', async () => {
    const el = await fixture<any>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    await waitUntil(() => el.agent, 'agent loaded');
    const strip = async (patch: Record<string, unknown>) => {
      el.aggregate = { ...el.aggregate, ...patch };
      el.requestUpdate();
      await el.updateComplete;
      return el.shadowRoot.querySelector('[data-testid="agent-spend"]');
    };
    let spend = await strip({ estimated_cost: 0, unpriced_requests: 2 });
    expect(spend.textContent.trim()).to.equal('Unpriced');
    expect(spend.getAttribute('title')).to.equal('2 requests without a price.');
    spend = await strip({ estimated_cost: 0.16, unpriced_requests: 1 });
    expect(spend.textContent.trim()).to.equal('≥ $0.16 est.');
    expect(spend.getAttribute('title')).to.contain(
      '1 request that has no price'
    );
    spend = await strip({ estimated_cost: 0, unpriced_requests: 0 });
    expect(spend.textContent.trim()).to.equal('$0.00 est.');
    // A live call without a price is counted, not added as zero.
    el.aggregate = { ...el.aggregate, estimated_cost: 0, unpriced_requests: 0 };
    el.handleGatewayActivity({
      type: 'model_gateway_call',
      payload: {
        managed_agent_id: el.agent.id,
        estimated_cost: null,
        total_tokens: 30,
      },
    });
    // A payload masked for a reader without view_cost is not a missing price.
    el.handleGatewayActivity({
      type: 'model_gateway_call',
      payload: { managed_agent_id: el.agent.id, total_tokens: 30 },
    });
    await el.updateComplete;
    expect(el.aggregate.unpriced_requests).to.equal(1);
    expect(
      el.shadowRoot
        .querySelector('[data-testid="agent-spend"]')
        .textContent.trim()
    ).to.equal('Unpriced');
  });

  it('defers all editor catalogs on the sessions tab and shares a single load across editors', async () => {
    const el = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    await waitUntil(() => !(el as any).loading);
    await (el as any).loadInFlight;
    const catalogs = [
      '/api/v1/tools',
      '/api/v1/mcp-servers',
      '/api/v1/approval-routes',
      '/api/v1/agents/agent-1/governance',
      '/api/v1/ai-models',
    ];
    const calls = () =>
      fetchStub
        .getCalls()
        .filter((call) =>
          catalogs.includes(call.args[0].toString().split('?')[0])
        );
    expect(calls()).to.have.length(0);
    (el as any).activeTab = 'tools';
    await waitUntil(() => (el as any).editorContextReady);
    await el.updateComplete;
    expect(
      el
        .shadowRoot!.querySelector('.tools-card .hero .meta-line')!
        .textContent!.replace(/\s+/g, ' ')
        .trim()
    ).to.equal(
      "What you set here applies to this agent only and replaces the account's defaults."
    );
    expect(calls()).to.have.length(5);
    expect(
      el.shadowRoot!.querySelector('upstream-connections')
    ).to.have.property('principalId', 'agent-1');
    (el as any).activeTab = 'models';
    await el.updateComplete;
    expect(calls()).to.have.length(5);
  });

  it('ignores an old primary response after changing the agent route', async () => {
    let release!: () => void;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = input.toString();
        if (/\/agents\/agent-1(?:\?|$)/.test(url)) await held;
        if (/\/agents\/agent-2(?:\?|$)/.test(url)) {
          const response = await defaultFetch(
            url.replace('agent-2', 'agent-1'),
            init
          );
          const body = await response.json();
          body.agent.id = 'agent-2';
          body.agent.display_name = 'New agent';
          return new Response(JSON.stringify(body), {
            headers: { 'Content-Type': 'application/json' },
          });
        }
        return defaultFetch(input, init);
      }
    );
    const el = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    try {
      window.history.replaceState(
        null,
        '',
        '/console/agents/agent-2?tab=tools'
      );
      (el as any).onBeforeEnter({ params: { agentId: 'agent-2' } });
      expect((el as any).agent).to.equal(null);
    } finally {
      release();
    }
    await waitUntil(() => (el as any).agent?.id === 'agent-2');
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelector('view-header')?.getAttribute('headerText')
    ).to.equal('New agent');
  });

  it('blocks governance writes immediately when a route changes during supplemental loading', async () => {
    let releaseUsers!: () => void;
    let releaseGovernance!: () => void;
    const users = new Promise<void>((resolve) => {
      releaseUsers = resolve;
    });
    const governance = new Promise<void>((resolve) => {
      releaseGovernance = resolve;
    });
    let releaseNextGovernance!: () => void;
    const nextGovernance = new Promise<void>((resolve) => {
      releaseNextGovernance = resolve;
    });
    let holdGovernance = false;
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        let url = input.toString();
        if (url === '/api/v1/users') await users;
        if (url.includes('agent-1/governance') && holdGovernance)
          await governance;
        if (url.includes('agent-2/governance')) await nextGovernance;
        const isNext = url.includes('agent-2');
        if (isNext) url = url.replace('agent-2', 'agent-1');
        const response = await defaultFetch(url, init);
        if (isNext && /\/agents\/agent-1(?:\?|$)/.test(url)) {
          const body = await response.json();
          body.agent.id = 'agent-2';
          return new Response(JSON.stringify(body), {
            headers: { 'Content-Type': 'application/json' },
          });
        }
        return response;
      }
    );
    const el = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    await waitUntil(() => !(el as any).loading);
    (el as any).activeTab = 'tools';
    await waitUntil(() => (el as any).editorContextReady);
    holdGovernance = true;
    const staleContext = (el as any).ensureEditorContext(true);
    try {
      (el as any).onBeforeEnter({
        params: { agentId: 'agent-2' },
        search: '?tab=tools',
      });
      expect((el as any).editorContextReady).to.equal(false);
      await (el as any).saveGovernance();
      await (el as any).saveAllowedModels(['old-model']);
      expect(
        fetchStub.getCalls().filter((call) => call.args[1]?.method === 'PUT')
      ).to.have.length(0);
      releaseGovernance();
      await staleContext;
      expect((el as any).editorContextReady).to.equal(false);
    } finally {
      releaseUsers();
      releaseGovernance();
      releaseNextGovernance();
    }
    await waitUntil(() => (el as any).agent?.id === 'agent-2');
    await waitUntil(() => (el as any).editorContextReady);
    await (el as any).saveGovernance();
    expect(
      fetchStub
        .getCalls()
        .some(
          (call) =>
            call.args[0].toString().includes('agent-2/governance') &&
            call.args[1]?.method === 'PUT'
        )
    ).to.equal(true);
  });

  it('renders agent identity while governance is pending and keeps its editor closed', async () => {
    let release!: () => void;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        if (input.toString().includes('/governance')) await pending;
        return defaultFetch(input, init);
      }
    );
    const el = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    try {
      await waitUntil(() => !(el as any).loading && !!(el as any).agent);
      await el.updateComplete;
      expect(
        el.shadowRoot!.querySelector('view-header')?.getAttribute('headerText')
      ).to.equal('Claude Code Workspace');
      (el as any).activeTab = 'tools';
      await el.updateComplete;
      expect(el.shadowRoot!.querySelector('tools-editor-component')).not.to
        .exist;
      expect(el.shadowRoot!.textContent).to.include('Loading governance');
    } finally {
      release();
    }
    await waitUntil(() => (el as any).editorContextReady);
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('tools-editor-component')).to.exist;
  });

  it('lets only the agent owner change who may start sessions', async () => {
    let patched: unknown = null;
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        if (init?.method === 'PATCH' && input.toString().endsWith('/agent-1')) {
          patched = JSON.parse(String(init.body));
        }
        return defaultFetch(input, init);
      }
    );
    const el = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    await waitUntil(() => !(el as any).loading && !!(el as any).agent);
    const control = () =>
      el.shadowRoot!.querySelector('owner-consent-control')!;
    (el as any).currentUserId = 'someone-else';
    (el as any).agent = { ...(el as any).agent, owner_user_id: 'owner-1' };
    await el.updateComplete;
    expect(control().editable).to.equal(false);
    expect(control().ownerOnly).to.contain('agent owner');

    (el as any).currentUserId = 'owner-1';
    await el.updateComplete;
    expect(control().editable).to.equal(true);
    control().dispatchEvent(
      new CustomEvent('consent-change', { detail: { value: 'deny' } })
    );
    await waitUntil(() => patched !== null);
    expect(patched).to.deep.equal({ others_may_start_sessions: 'deny' });
  });

  it('names every device the agent runs on, linked to its device page', async () => {
    const devices = [
      {
        device_key: 'fp:' + 'a'.repeat(64),
        hostname: 'example-workstation',
        os: 'darwin',
        runner_state: 'online',
        last_seen_at: '2026-10-17T12:00:00Z',
      },
      {
        device_key: 'runner:00000000-0000-4000-8000-000000000001',
        hostname: null,
        os: null,
        runner_state: 'offline',
        last_seen_at: null,
      },
    ];
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const response = await defaultFetch(input, init);
        const url = input.toString();
        if (
          !url.startsWith('/api/v1/agents/agent-1?') &&
          url !== '/api/v1/agents/agent-1'
        )
          return response;
        const body = await response.json();
        return new Response(JSON.stringify({ ...body, devices }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
    );
    const el = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    await waitUntil(() => !!(el as any).agent && (el as any).devices.length);
    await el.updateComplete;
    const strip = el.shadowRoot!.querySelector(
      '[data-testid="agent-devices"]'
    )!;
    const text = strip.textContent!.replace(/\s+/g, ' ');
    expect(text).to.include('Devices');
    expect(text).to.include('macOS');
    expect(text).to.include('Runner online');
    expect(text).to.include('Runner offline');
    expect(text).to.include('Runner 00000000');
    const links = [...strip.querySelectorAll('a')].map((a) =>
      a.getAttribute('href')
    );
    expect(links).to.eql([
      '/console/settings/device-fleet?device=' +
        encodeURIComponent(devices[0].device_key),
      '/console/settings/device-fleet?device=' +
        encodeURIComponent(devices[1].device_key),
    ]);
  });

  it('names the owner in the summary strip, linked to their page', async () => {
    const el = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    await waitUntil(() => !(el as any).loading && !!(el as any).agent);
    expect(el.shadowRoot!.querySelector('[data-testid="agent-owner"]')).to.not
      .exist;
    (el as any).agent = {
      ...(el as any).agent,
      owner_user_id: 'user-7',
      owner_username: 'jane',
      owner_email: 'jane@example.com',
    };
    await el.updateComplete;
    const owner = el.shadowRoot!.querySelector('[data-testid="agent-owner"]')!;
    expect(owner.textContent!.replace(/\s+/g, ' ')).to.include('Owner');
    const link = owner.querySelector('a')!;
    expect(link.getAttribute('href')).to.equal(
      '/console/settings/users/user-7'
    );
    expect(link.textContent!.trim()).to.equal('jane');
    expect(owner.querySelector('[data-claimed]')).to.not.exist;
    // An owner from a Claude seat's unverified email claim carries the badge.
    (el as any).agent = { ...(el as any).agent, owner_claimed: true };
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelector('[data-testid="agent-owner"] [data-claimed]')
    ).to.exist;
  });

  it('shows no device when none is known', async () => {
    const el = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    await waitUntil(() => !(el as any).loading && !!(el as any).agent);
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('[data-testid="agent-devices"]')).to.not
      .exist;
  });

  it('keeps agent identity when the governance request fails', async () => {
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        if (input.toString().includes('/governance'))
          return new Response('{}', { status: 500 });
        return defaultFetch(input, init);
      }
    );
    const el = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    await waitUntil(() => !(el as any).loading);
    (el as any).activeTab = 'tools';
    await waitUntil(() => !!(el as any).editorContextError);
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelector('view-header')?.getAttribute('headerText')
    ).to.equal('Claude Code Workspace');
    expect((el as any).error).to.equal(null);
  });

  it('offers a Cursor runner flow without requiring the Agent Control tab', async () => {
    const el = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    await waitUntil(() => !(el as any).loading && !!(el as any).agent);
    (el as any).agent = {
      ...(el as any).agent,
      agent_kind: 'cursor',
      control_enabled: false,
    };
    await el.updateComplete;
    const route = el.shadowRoot!.querySelector('[data-cursor-runner-route]');
    expect(
      route?.querySelector('a[href="/console/flows/new?agent_type=cursor"]')
    ).to.exist;
    expect(route?.textContent).to.include('not gateway metered');
    expect(route?.textContent).to.include('consent');
  });

  it('loads associated flows only when that tab is opened', async () => {
    const el = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    await waitUntil(() => !(el as any).loading);
    const flowCalls = () =>
      fetchStub
        .getCalls()
        .filter((call) =>
          /^\/api\/v1\/flows(?:\?|$)/.test(call.args[0].toString())
        );
    expect(flowCalls()).to.have.length(0);
    el.shadowRoot!.querySelector('sl-tab-group')!.dispatchEvent(
      new CustomEvent('sl-tab-show', {
        detail: { name: 'associated-flows' },
        bubbles: true,
      })
    );
    await waitUntil(() => (el as any).associatedFlowsLoaded);
    expect(flowCalls()).to.have.length(1);
    el.shadowRoot!.querySelector('sl-tab-group')!.dispatchEvent(
      new CustomEvent('sl-tab-show', {
        detail: { name: 'associated-flows' },
        bubbles: true,
      })
    );
    expect(flowCalls()).to.have.length(1);
  });

  it('paints its cards from the theme surface, never a fixed white', async () => {
    // Inline white backgrounds under theme-coloured text read at 1.5:1 in
    // the dark theme: two whole cards became bright slabs with pale text.
    const el = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    await waitUntil(() => !(el as any).loading);
    el.shadowRoot!.querySelector('sl-tab-group')!.dispatchEvent(
      new CustomEvent('sl-tab-show', {
        detail: { name: 'associated-flows' },
        bubbles: true,
      })
    );
    await waitUntil(() => (el as any).associatedFlowsLoaded);
    await el.updateComplete;
    const whiteCards = Array.from(
      el.shadowRoot!.querySelectorAll<HTMLElement>('[style]')
    ).filter((node) =>
      /background:\s*#fff(?:fff)?\b/i.test(node.getAttribute('style') ?? '')
    );
    expect(whiteCards).to.have.length(0);
  });

  it('allows the new agent associated-flows request while an old failure is pending', async () => {
    let releaseOld!: () => void;
    let releaseNew!: () => void;
    const oldRead = new Promise<void>((resolve) => {
      releaseOld = resolve;
    });
    const newRead = new Promise<void>((resolve) => {
      releaseNew = resolve;
    });
    let flowCalls = 0;
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = input.toString();
        if (url === '/api/v1/flows') {
          const request = ++flowCalls;
          if (request === 1) {
            await oldRead;
            return new Response('{}', { status: 500 });
          }
          await newRead;
          return new Response(
            JSON.stringify([
              {
                id: 'flow-B',
                name: 'B flow',
                agent_config: {
                  execution_path: 'persistent',
                  target_agent_id: 'agent-2',
                },
              },
            ]),
            { headers: { 'Content-Type': 'application/json' } }
          );
        }
        if (/\/agents\/agent-2(?:\?|$)/.test(url)) {
          const response = await defaultFetch(
            url.replace('agent-2', 'agent-1'),
            init
          );
          const body = await response.json();
          body.agent.id = 'agent-2';
          return new Response(JSON.stringify(body), {
            headers: { 'Content-Type': 'application/json' },
          });
        }
        return defaultFetch(input, init);
      }
    );
    const el = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    await (el as any).loadInFlight;
    (el as any).activeTab = 'associated-flows';
    const stale = (el as any).loadAssociatedFlows();
    await waitUntil(() => flowCalls === 1);
    try {
      invalidateApiCaches();
      history.replaceState(history.state, '', '?tab=sessions');
      (el as any).onBeforeEnter({
        params: { agentId: 'agent-2' },
        search: '?tab=associated-flows',
      });
      await (el as any).loadInFlight;
      expect(el.agentId).to.equal('agent-2');
      expect((el as any).activeTab).to.equal('associated-flows');
      await waitUntil(() => flowCalls === 2);
      releaseOld();
      await stale;
      expect((el as any).associatedFlowsLoading).to.equal(true);
      expect((el as any).associatedFlowsError).to.equal(null);
      releaseNew();
      await waitUntil(() => (el as any).associatedFlowsLoaded);
      expect(
        (el as any).associatedFlows.map((flow: any) => flow.id)
      ).to.deep.equal(['flow-B']);
      expect((el as any).associatedFlowsLoading).to.equal(false);
    } finally {
      releaseOld();
      releaseNew();
    }
  });

  it('does not reload static editor catalogs during a realtime refresh', async () => {
    const el = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    await waitUntil(() => !(el as any).loading);
    (el as any).activeTab = 'tools';
    await waitUntil(() => (el as any).editorContextReady);
    await (el as any).loadInFlight;
    fetchStub.resetHistory();
    await (el as any).loadData(true);
    expect(
      fetchStub
        .getCalls()
        .filter((call) =>
          [
            '/api/v1/tools',
            '/api/v1/mcp-servers',
            '/api/v1/approval-routes?include_generated=false',
            '/api/v1/users',
          ].includes(call.args[0].toString())
        )
    ).to.have.length(0);
  });

  it('coalesces live refreshes while agent data is still loading', async () => {
    const element = document.createElement(
      'agent-detail-view'
    ) as AgentDetailView;
    let release!: () => void;
    const read = sinon.stub(element as any, 'performLoadData').callsFake(
      () =>
        new Promise<void>((resolve) => {
          release = resolve;
        })
    );
    const initial = element['loadData']();
    const live = element['loadData'](true);
    const anotherLive = element['loadData'](true);
    expect(read.calledOnce).to.equal(true);
    release();
    await Promise.all([initial, live, anotherLive]);
    const next = element['loadData'](true);
    expect(read.calledTwice).to.equal(true);
    release();
    await next;
    read.restore();
  });

  it('delivers one trailing live refresh after a slow read completes', async () => {
    const element = document.createElement(
      'agent-detail-view'
    ) as AgentDetailView;
    const connected = sinon.stub(element, 'isConnected').get(() => true);
    let release!: () => void;
    const read = sinon.stub(element as any, 'performLoadData').callsFake(
      () =>
        new Promise<void>((resolve) => {
          release = resolve;
        })
    );
    const initial = element['loadData']();
    const refreshes = [element['loadData'](true), element['loadData'](true)];
    expect(read.calledOnce).to.equal(true);
    release();
    await Promise.all([initial, ...refreshes]);
    expect(read.calledTwice).to.equal(true);
    release();
    await element['loadInFlight'];
    expect(read.calledTwice).to.equal(true);
    connected.restore();
    read.restore();
  });

  it('prioritizes an explicit reload over queued live updates', async () => {
    const element = document.createElement(
      'agent-detail-view'
    ) as AgentDetailView;
    const connected = sinon.stub(element, 'isConnected').get(() => true);
    let release!: () => void;
    const read = sinon.stub(element as any, 'performLoadData').callsFake(
      () =>
        new Promise<void>((resolve) => {
          release = resolve;
        })
    );
    const initial = element['loadData']();
    const live = element['loadData'](true);
    const explicit = element['loadData']();
    release();
    await Promise.all([initial, live]);
    expect(read.calledTwice).to.equal(true);
    expect(read.secondCall.args).to.deep.equal([false]);
    release();
    await explicit;
    expect(read.calledTwice).to.equal(true);
    connected.restore();
    read.restore();
  });

  it('renders without fetching unused runtime session detail', async () => {
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (/\/api\/v1\/runtime-sessions\/[^/?]+$/.test(url)) {
          return new Response(JSON.stringify({ detail: 'Unavailable' }), {
            status: 503,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        return defaultFetch(input, init);
      }
    );
    const element = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    await waitUntil(() => !(element as any).loading);
    expect(element.shadowRoot?.querySelector('view-header')).to.exist;
    expect((element as any).error).to.equal(null);
    const detailRequests = fetchStub
      .getCalls()
      .filter((call) =>
        /\/api\/v1\/runtime-sessions\/[^/?]+$/.test(String(call.args[0]))
      );
    expect(detailRequests).to.have.length(0);
  });

  it('renders live validation and scoped governance', async () => {
    const element = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );

    await waitUntil(() => {
      const obs = element.shadowRoot?.querySelector(
        'preloop-session-observer'
      ) as any;
      return (
        !(element as any).loading &&
        (element as any).agent !== null &&
        obs &&
        !obs.loading &&
        obs.activeSessionId === 'runtime-session-2' &&
        !obs.loadingSessionId
      );
    }, 'Agent detail view did not finish loading');
    await element.updateComplete;

    const viewHeader = element.shadowRoot?.querySelector('view-header');
    expect(viewHeader?.getAttribute('headertext')).to.equal(
      'Claude Code Workspace'
    );

    const content = getDeepText(element).replace(/\s+/g, ' ');
    expect(content).to.contain('openai/gpt-5');

    // A fully onboarded agent whose live check passed has nothing to warn
    // about, so the header carries the status chip and nothing else.
    const chips = Array.from(
      element.shadowRoot?.querySelectorAll('.badge-row sl-badge') || []
    ).map((chip) => chip.textContent?.replace(/\s+/g, ' ').trim());
    expect(chips).to.deep.equal(['Your turn']);
    expect(content).to.not.contain('Live check: off');
    expect(
      element.shadowRoot?.querySelector('.agent-settings')?.textContent
    ).to.contain('Live validated');
    // Enrolment method is plumbing, not a feature: no blue chip for it.
    expect(content).to.not.contain('runtime_session_token');

    (element as any).activeTab = 'models';
    await waitUntil(() => (element as any).editorContextReady);
    await element.updateComplete;

    const modelLink = element.shadowRoot?.querySelector(
      'a.session-link[href="/console/ai-models/configured-model-1"]'
    );
    expect(modelLink).to.exist;
    const wrongModelLink = element.shadowRoot?.querySelector(
      'a.session-link[href="/console/ai-models/model-1"]'
    );
    expect(wrongModelLink).to.not.exist;
  });

  it('labels a throttled live check as unverified instead of pending', async () => {
    const element = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );

    await waitUntil(
      () => !(element as any).loading && (element as any).agent !== null,
      'Agent detail view did not finish loading'
    );

    (element as any).agent = {
      ...(element as any).agent,
      live_validation_passed: false,
      live_validation_status: 'throttled',
    };
    await element.updateComplete;

    expect(
      element.shadowRoot?.querySelector('.badge-row')?.textContent
    ).not.to.contain('Live check: off');
    expect(
      element.shadowRoot?.querySelector('.agent-settings')?.textContent
    ).to.contain('Live check throttled, unverified');
    expect(getDeepText(element)).to.not.contain('Live check pending');

    (element as any).agent = {
      ...(element as any).agent,
      live_validation_status: 'upstream_unavailable',
    };
    await element.updateComplete;
    expect(
      element.shadowRoot?.querySelector('.agent-settings')?.textContent
    ).to.contain('Upstream refused, unverified');
  });

  it('renders a timed out live check as unverified in agent settings', async () => {
    const element = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    await waitUntil(
      () => !(element as any).loading && (element as any).agent !== null,
      'Agent detail view did not finish loading'
    );
    (element as any).agent = {
      ...(element as any).agent,
      live_validation_passed: false,
      live_validation_status: 'timeout',
    };
    await element.updateComplete;
    expect(
      element.shadowRoot?.querySelector('.agent-settings')?.textContent
    ).to.contain('Live check timed out, unverified');
  });

  describe('progressive load', () => {
    function agentCalls(): URL[] {
      return fetchStub
        .getCalls()
        .map((call) => String(call.args[0]))
        .filter(
          (url) =>
            url.startsWith('/api/v1/agents/agent-1') &&
            !url.includes('/governance') &&
            !url.includes('/model-bindings')
        )
        .map((url) => new URL(url, window.location.origin));
    }

    async function mount(): Promise<AgentDetailView> {
      const element = await fixture<AgentDetailView>(
        html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
      );
      await waitUntil(
        () => !(element as any).loading && (element as any).agent !== null,
        'header did not load'
      );
      return element;
    }

    function gatewayCall(
      element: AgentDetailView,
      price: unknown,
      withheld?: boolean
    ): void {
      element['handleGatewayActivity']({
        type: 'model_gateway_call',
        payload: {
          managed_agent_id: 'agent-1',
          estimated_cost: price,
          total_tokens: 4,
          ...(withheld === undefined ? {} : { cost_withheld: withheld }),
        },
      });
    }

    it('refreshes only cost access without losing the open agent session or draft', async () => {
      const publish = async (grant: boolean): Promise<void> => {
        const permissions = ['view_agents', 'view_runtime_sessions'];
        if (grant) permissions.push('view_cost');
        fetchStub
          .withArgs('/api/v1/auth/users/me')
          .callsFake(async () =>
            Response.json({ id: 'member', account_id: 'example', permissions })
          );
        invalidateUserProfileCache();
        await getUserProfile();
        setConsoleSession({
          enabled: false,
          permissions,
          cache: new ConsoleReadCache({
            account: 'example',
            person: 'member',
            effectivePerson: 'member',
            scope: 'example',
            accessRevision: permissions.join(','),
          }),
        });
      };
      await publish(false);
      const element = await mount();
      try {
        await waitUntil(() => element['sessions'].length === 1);
        const observer = element.shadowRoot!.querySelector(
          'preloop-session-observer'
        )!;
        observer.dispatchEvent(
          new CustomEvent('session-selected', {
            detail: { sessionId: 'runtime-session-2' },
          })
        );
        const draft = document.createElement('input');
        draft.value = 'pending';
        observer.append(draft);
        await publish(true);
        await waitUntil(() =>
          element.shadowRoot!.textContent!.includes('$0.57')
        );
        expect(draft.isConnected && draft.value).to.equal('pending');
        expect(element['selectedSessionId']).to.equal('runtime-session-2');
        await publish(false);
        await waitUntil(
          () => element['spendWithheld'] && !element['spendLoading']
        );
        await element.updateComplete;
        expect(
          element.shadowRoot!.querySelector('.strip-value')!.textContent
        ).to.contain('—');
        expect(element['aggregate']).to.equal(null);
        expect((observer as HTMLElement & { hideCost: boolean }).hideCost).to.be
          .true;
        expect(element.shadowRoot!.textContent).not.to.contain('$0.57');
        expect(element['selectedSessionId']).to.equal('runtime-session-2');
        expect(draft.isConnected).to.be.true;
      } finally {
        element.remove();
        setConsoleSession(null);
      }
    });

    it('keeps money out of a cold detail on a failed profile read', async () => {
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) =>
          String(input) === '/api/v1/auth/users/me'
            ? new Response('{}', { status: 503 })
            : defaultFetch(input, init)
      );
      const element = await mount();
      await waitUntil(() => !element['spendLoading']);
      await element['loadUsageByModel'](true);
      gatewayCall(element, 7);
      await element.updateComplete;
      expect(element['agent']?.estimated_cost).to.equal(null);
      expect(element['aggregate']).to.equal(null);
      expect(element['usageByModel']).to.be.empty;
      expect(
        element.shadowRoot!.querySelector('.strip-value')!.textContent
      ).not.to.contain('$');
    });

    it('removes old agent money from detail without a frame on profile revocation', async () => {
      const element = await mount();
      await waitUntil(() => !element['spendLoading']);
      expect(element.shadowRoot!.textContent).to.contain('$0.57');
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) =>
          String(input) === '/api/v1/auth/users/me'
            ? Response.json({
                id: 'member',
                account_id: 'example',
                permissions: ['view_agents'],
              })
            : defaultFetch(input, init)
      );
      invalidateApiCaches('refresh');
      await element.updateComplete;
      expect(element.shadowRoot!.textContent).not.to.contain('$0.57');
      await element['loadSpend']();
      await element['loadUsageByModel'](true);
      gatewayCall(element, 7);
      await element.updateComplete;
      expect(element['spendWithheld']).to.equal(true);
      expect(element['aggregate']).to.equal(null);
      expect(element['usageByModel']).to.be.empty;
      expect(element['agent']?.estimated_cost).to.equal(null);
    });

    it('keeps unknown history out of live spend and subscription estimates', async () => {
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) => {
          const response = await defaultFetch(input, init);
          if (!String(input).includes('include=aggregate')) return response;
          const data = await response.json();
          Object.assign(data.aggregate, {
            estimated_cost: null,
            unpriced_requests: 0,
            subscription_usage: {
              request_count: 1,
              covered_requests: 1,
              api_equivalent_cost: 2,
            },
          });
          return Response.json(data);
        }
      );
      const element = await mount();
      await waitUntil(() => !!element['aggregate']);
      const original = element['aggregate']!;
      const root = element.shadowRoot!;
      const value = (): string =>
        root.querySelector('.strip-value')!.textContent!.trim();
      expect(value()).to.equal('—');
      for (const price of [1.25, 0]) {
        gatewayCall(element, price, false);
        await element.updateComplete;
        expect(element['aggregate']!.estimated_cost).to.equal(null);
        expect(value()).to.equal('—');
        expect(root.querySelector('.strip-estimate')).to.equal(null);
      }
      expect(element['aggregate']!.total_requests).to.equal(
        original.total_requests + 2
      );
      expect(element['aggregate']!.token_usage.total_tokens).to.equal(428);
      expect(
        fetchStub
          .getCalls()
          .some((call) => String(call.args[0]).includes('/console/me'))
      ).to.be.false;

      for (const [amount, coverage, price, expected, estimate] of [
        [null, 1, 1, 'Unpriced', 'plus subscription'],
        [null, null, 0, 'Unpriced', 'plus subscription'],
        [0, null, 0, 'Unpriced', 'plus subscription'],
        [0.25, null, 1, '≥ $1.25 est.', 'plus subscription'],
        [0.25, 1, 1, '≥ $1.25 est.', 'plus subscription'],
        [0, 0, 0, 'Covered by subscription', 'about $2.00'],
        [0, undefined, 1, '$1.00 est.', 'about $2.00'],
      ] as const) {
        element['aggregate'] = {
          ...original,
          estimated_cost: amount,
          unpriced_requests: coverage,
        };
        gatewayCall(element, price);
        await element.updateComplete;
        expect(element['aggregate']!.unpriced_requests).to.equal(coverage);
        expect(value()).to.equal(expected);
        const line = root.querySelector('.strip-estimate');
        if (estimate) expect(line?.textContent).to.contain(estimate);
        else expect(line).to.equal(null);
      }
    });

    it('does not coerce missing or invalid live prices into a complete total', async () => {
      const element = await mount();
      await waitUntil(() => !!element['aggregate']);
      const original = element['aggregate']!;
      for (const price of [null, undefined, '1.25', false, Infinity, NaN]) {
        element['aggregate'] = original;
        gatewayCall(element, price);
        await element.updateComplete;
        expect(element['aggregate']!.estimated_cost).to.equal(0.57);
        expect(
          element.shadowRoot!.querySelector('.strip-value')!.textContent
        ).to.contain('≥ $0.57');
      }
    });

    it('never infers free model use from a missing row or incomplete coverage', async () => {
      const element = await mount();
      element['activeTab'] = 'models';
      await element['loadActiveTabData']();
      await waitUntil(() => element['editorContextReady']);
      const original = element['usageByModel'][0];
      const text = () =>
        element.shadowRoot!.querySelector('.stat-card')!.textContent!;
      for (const [properties, expected] of [
        [
          {
            estimated_cost: 0,
            unpriced_request_count: 0,
            subscription_request_count: 0,
          },
          '$0.00',
        ],
        [
          {
            estimated_cost: 0,
            unpriced_request_count: 1,
            subscription_request_count: 0,
          },
          'Unpriced',
        ],
        [
          { estimated_cost: 0, subscription_request_count: null },
          'Spend unknown',
        ],
        [
          {
            estimated_cost: 0.25,
            unpriced_request_count: 1,
            subscription_request_count: 0,
          },
          '≥ $0.25',
        ],
        [{ estimated_cost: null, unpriced_request_count: 0 }, 'Spend unknown'],
        [{ estimated_cost: null, unpriced_request_count: 1 }, 'Unpriced'],
        [
          { estimated_cost: 0, unpriced_request_count: undefined },
          'Spend unknown',
        ],
        [{ estimated_cost: 0, unpriced_request_count: 0 }, '$0.00'],
        [{ estimated_cost: 0, unpriced_request_count: 1 }, 'Unpriced'],
        [{ estimated_cost: 0, unpriced_request_count: null }, 'Spend unknown'],
        [
          { estimated_cost: 0, subscription_request_count: null },
          'Spend unknown',
        ],
        [{ estimated_cost: 0.25, unpriced_request_count: null }, '≥ $0.25'],
        [{ estimated_cost: 0.25, unpriced_request_count: 1 }, '≥ $0.25'],
      ] as const) {
        element['usageByModel'] = [{ ...original, ...properties }];
        await element.updateComplete;
        expect(text()).to.contain(expected);
        if (!expected.includes('$')) {
          expect(text()).not.to.contain('$0.00');
          expect(text()).not.to.contain('spent');
        }
      }
      element['usageByModel'] = [];
      await element.updateComplete;
      expect(text()).not.to.contain('$0.00');
    });

    it('removes a previous amount on a refused range read', async () => {
      const element = await mount();
      await waitUntil(() => !(element as any).spendLoading);
      const strip = () =>
        element.shadowRoot!.querySelector('.strip-spend')!.textContent!;
      expect(strip()).to.contain('$0.57');
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) =>
          String(input).includes('include=aggregate')
            ? new Response('{}', { status: 403 })
            : defaultFetch(input, init)
      );
      await (element as any).loadSpend();
      await element.updateComplete;
      expect(strip()).not.to.contain('$');
      expect(strip()).to.contain('Spend unavailable');
    });

    it('uses the permitted window independently and never replaces a refusal', async () => {
      let amount = 0.57;
      let missing: number | null = 0;
      let withheld = false;
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) => {
          const response = await defaultFetch(input, init);
          if (!String(input).includes('include=aggregate')) return response;
          const data = await response.json();
          Object.assign(data.agent, {
            usage_computed: false,
            estimated_cost: null,
            cost_withheld: withheld,
          });
          Object.assign(data.aggregate, {
            estimated_cost: amount,
            unpriced_requests: missing,
          });
          return Response.json(data);
        }
      );
      const element = await mount();
      const value = () =>
        element.shadowRoot!.querySelector('.strip-value')!.textContent!.trim();
      await waitUntil(() => !(element as any).spendLoading);
      expect(value()).to.equal('$0.57 est.');
      const cases: [number, number | null, boolean, string][] = [
        [0, 0, false, '$0.00 est.'],
        [0.25, 1, false, '≥ $0.25 est.'],
        [0, 2, false, 'Unpriced'],
        [0, null, false, 'Unpriced'],
        [7, 0, true, '—'],
      ];
      for (const [cost, count, denied, expected] of cases) {
        amount = cost;
        missing = count;
        withheld = denied;
        await (element as any).loadSpend();
        await element.updateComplete;
        expect(value()).to.equal(expected);
      }
    });

    it('starts sessions and identity before spend and keeps closed tabs lazy', async () => {
      const element = await mount();
      await waitUntil(() => (element as any).loadedSections.has('sessions'));
      const calls = agentCalls();
      expect(calls.map((url) => url.searchParams.get('include'))).to.deep.equal(
        ['sessions', '', 'aggregate']
      );
      expect(
        calls.every((url) => url.searchParams.get('lightweight') === 'true')
      ).to.equal(true);
      expect(
        calls
          .find((url) => url.searchParams.get('include') === 'sessions')!
          .searchParams.has('start_date')
      ).to.equal(false);

      (element as any).activeTab = 'models';
      await (element as any).loadActiveTabData();
      const models = agentCalls().at(-1)!;
      expect(models.searchParams.get('include')).to.equal('usage_by_model');
      expect(models.searchParams.has('start_date')).to.equal(true);
      // Opening it again does not read it again.
      await (element as any).loadActiveTabData();
      expect(agentCalls()).to.have.length(4);
    });

    it('keeps identity and the selected transcript mounted during a slow range read', async () => {
      const element = await mount();
      await waitUntil(
        () =>
          (element as any).loadedSections.has('sessions') &&
          !(element as any).spendLoading
      );
      await element.updateComplete;
      const heading = element.shadowRoot!.querySelector('view-header');
      expect(heading).to.exist;
      const observer = element.shadowRoot!.querySelector(
        'preloop-session-observer'
      );
      expect(observer).to.exist;
      const previous = (element as any).aggregate;
      let release!: () => void;
      const gate = new Promise<void>((resolve) => {
        release = resolve;
      });
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) => {
          if (String(input).includes('include=aggregate')) await gate;
          return defaultFetch(input, init);
        }
      );
      const before = agentCalls().length;
      (element as any).budgetTimeRange = 'week';
      (element as any).refreshSpendRange();
      await element.updateComplete;
      expect(element.shadowRoot!.querySelector('view-header')).to.equal(
        heading
      );
      expect(
        element.shadowRoot!.querySelector('preloop-session-observer')
      ).to.equal(observer);
      expect((element as any).aggregate).to.equal(previous);
      expect((element as any).loading).to.equal(false);
      expect(
        element
          .shadowRoot!.querySelector('.strip-spend')!
          .getAttribute('aria-busy')
      ).to.equal('true');
      expect(element.shadowRoot!.textContent).to.contain('Updating spend');
      expect(
        agentCalls()
          .slice(before)
          .map((url) => url.searchParams.get('include'))
      ).to.deep.equal(['aggregate']);
      release();
      await waitUntil(() => !(element as any).spendLoading);
    });

    it('ignores unrelated realtime bursts and refreshes only matching sessions', async () => {
      const element = await mount();
      await waitUntil(() => (element as any).loadedSections.has('sessions'));
      const clock = sinon.useFakeTimers({
        now: Date.now(),
        toFake: ['setTimeout', 'clearTimeout', 'Date'],
      });
      const full = sinon.stub(element as any, 'loadData').resolves();
      const sessions = sinon.stub(element as any, 'loadSessions').resolves();
      const spend = sinon.stub(element as any, 'loadSpend').resolves();
      try {
        for (let i = 0; i < 100; i++)
          (element as any).handleResourceEvent(
            {
              payload: {
                managed_agent_id: 'another-agent',
                runtime_session_id: 'another-session',
              },
            },
            true
          );
        await clock.tickAsync(1000);
        expect(full.callCount + sessions.callCount + spend.callCount).to.equal(
          0
        );
        for (let i = 0; i < 100; i++)
          (element as any).handleResourceEvent(
            { payload: { managed_agent_id: 'agent-1' } },
            true
          );
        await clock.tickAsync(300);
        expect(sessions.callCount).to.equal(1);
        expect(full.callCount + spend.callCount).to.equal(0);
      } finally {
        clock.restore();
      }
    });

    it('matches agent summaries and merges without a bound session, and top-level session ids', async () => {
      const element = await mount();
      await waitUntil(() => (element as any).loadedSections.has('sessions'));
      (element as any).agent = {
        ...(element as any).agent,
        runtime_session_id: null,
      };
      const refresh = sinon.stub(element as any, 'scheduleRefresh');
      for (const message of [
        {
          topic: 'managed_agents',
          type: 'managed_agent_updated',
          payload: { id: 'agent-1', runtime_session_id: null },
        },
        {
          topic: 'managed_agents',
          type: 'managed_agent_merged',
          payload: { survivor_id: 'other', duplicate_id: 'agent-1' },
        },
        {
          topic: 'managed_agents',
          type: 'managed_agent_merged',
          payload: { survivor_id: 'agent-1', duplicate_id: 'other' },
        },
        { runtime_session_id: (element as any).sessions[0].id, payload: {} },
      ])
        (element as any).handleResourceEvent(message, false);
      expect(refresh.callCount).to.equal(4);
      (element as any).handleResourceEvent(
        { type: 'managed_agent_updated', payload: { id: 'other' } },
        false
      );
      (element as any).handleResourceEvent(
        { type: 'unrelated', payload: { id: 'agent-1' } },
        false
      );
      expect(refresh.callCount).to.equal(4);
    });

    it('shows unavailable figures instead of zero while initial spend is pending or fails', async () => {
      let release!: () => void;
      const gate = new Promise<void>((resolve) => {
        release = resolve;
      });
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) => {
          if (String(input).includes('include=aggregate')) {
            await gate;
            return new Response('{}', { status: 500 });
          }
          return defaultFetch(input, init);
        }
      );
      const element = await mount();
      const assertUnavailable = () => {
        expect(
          element.shadowRoot!.querySelector('.strip-value')?.textContent?.trim()
        ).to.equal('—');
        expect(
          element.shadowRoot!.querySelector('.strip-requests')?.textContent
        ).to.not.contain('0 requests');
        expect(element.shadowRoot!.querySelector('.strip-tokens token-figures'))
          .to.not.exist;
      };
      try {
        await waitUntil(() => (element as any).loadedSections.has('sessions'));
        await element.updateComplete;
        expect((element as any).sessions[0].id).to.equal('runtime-session-2');
        expect(element.shadowRoot!.textContent).to.contain('Loading spend');
        const strip = element.shadowRoot!.querySelector('.strip-spend')!;
        expect(
          parseFloat(getComputedStyle(strip).minBlockSize)
        ).to.be.greaterThan(0);
        expect(getComputedStyle(strip.parentElement!).display).to.equal('grid');
        assertUnavailable();
      } finally {
        release();
      }
      await waitUntil(() => !(element as any).spendLoading);
      await element.updateComplete;
      expect(element.shadowRoot!.textContent).to.contain('Spend unavailable');
      assertUnavailable();
    });

    it('defers hidden-view invalidations and reconciles once when visible', async () => {
      const element = await mount();
      await waitUntil(() => (element as any).loadedSections.has('sessions'));
      let hidden = true;
      Object.defineProperty(document, 'hidden', {
        configurable: true,
        get: () => hidden,
      });
      const clock = sinon.useFakeTimers({
        now: Date.now(),
        toFake: ['setTimeout', 'clearTimeout', 'Date'],
      });
      const load = sinon.stub(element as any, 'loadData').resolves();
      try {
        for (let i = 0; i < 100; i++)
          (element as any).handleResourceEvent(
            { payload: { managed_agent_id: 'agent-1' } },
            false
          );
        await clock.tickAsync(30000);
        expect(load.callCount).to.equal(0);
        hidden = false;
        document.dispatchEvent(new Event('visibilitychange'));
        await clock.tickAsync(300);
        expect(load.callCount).to.equal(1);
      } finally {
        delete (document as unknown as { hidden?: boolean }).hidden;
        clock.restore();
      }
    });

    it('shows skeleton rows until the first session page arrives', async () => {
      let release!: () => void;
      const gate = new Promise<void>((resolve) => (release = resolve));
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = String(input);
          if (url.includes('include=sessions')) await gate;
          return defaultFetch(input, init);
        }
      );
      const element = await mount();
      await waitUntil(() =>
        element.shadowRoot!.querySelector('[data-testid="sessions-skeleton"]')
      );
      expect(element.shadowRoot!.querySelector('preloop-session-observer')).to
        .be.null;
      release();
      await waitUntil(() =>
        element.shadowRoot!.querySelector('preloop-session-observer')
      );
      const observer = element.shadowRoot!.querySelector(
        'preloop-session-observer'
      )!;
      expect(observer.getAttribute('layout')).to.equal('full');
    });

    it('pages sessions with Load more and keeps the rows on refresh', async () => {
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = new URL(String(input), window.location.origin);
          if (url.searchParams.get('include') === 'sessions') {
            const offset = Number(url.searchParams.get('session_offset') || 0);
            const limit = Number(url.searchParams.get('session_limit') || 20);
            const sessions = Array.from(
              { length: Math.min(limit, 45 - offset) },
              (_, i) => ({
                id: `s-${offset + i}`,
                session_source_type: 'claude_code',
                session_source_id: `src-${offset + i}`,
                started_at: '2026-10-01T00:00:00Z',
              })
            );
            return new Response(
              JSON.stringify({
                agent: { id: 'agent-1' },
                sessions,
                session_total: 45,
              }),
              { status: 200, headers: { 'Content-Type': 'application/json' } }
            );
          }
          return defaultFetch(input, init);
        }
      );
      const element = await mount();
      await waitUntil(() => (element as any).sessions.length === 20);
      await element.updateComplete;
      const more = element.shadowRoot!.querySelector(
        '[data-testid="load-more-sessions"]'
      ) as HTMLElement;
      expect(more.textContent?.replace(/\s+/g, ' ')).to.contain('20 of 45');
      more.click();
      await waitUntil(() => (element as any).sessions.length === 40);
      expect(agentCalls().at(-1)!.searchParams.get('session_offset')).to.equal(
        '20'
      );

      await (element as any).loadSessions({ refresh: true });
      const refresh = agentCalls().at(-1)!;
      expect(refresh.searchParams.get('session_limit')).to.equal('40');
      expect(refresh.searchParams.has('session_offset')).to.equal(false);
      expect((element as any).sessions).to.have.length(40);
    });

    function sessionsServer(total: number | null, fail = () => false) {
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = new URL(String(input), window.location.origin);
          const include = url.searchParams.get('include');
          if (include === 'sessions' || include === 'usage_by_model') {
            if (fail()) return new Response('{}', { status: 500 });
          }
          if (include === 'sessions' && total !== null) {
            const offset = Number(url.searchParams.get('session_offset') || 0);
            const limit = Number(url.searchParams.get('session_limit') || 20);
            const sessions = Array.from(
              { length: Math.max(0, Math.min(limit, total - offset)) },
              (_, i) => ({
                id: `s-${offset + i}`,
                session_source_type: 'claude_code',
                session_source_id: `src-${offset + i}`,
                started_at: '2026-10-01T00:00:00Z',
              })
            );
            return new Response(
              JSON.stringify({
                agent: { id: 'agent-1' },
                sessions,
                session_total: total,
              }),
              { status: 200, headers: { 'Content-Type': 'application/json' } }
            );
          }
          return defaultFetch(input, init);
        }
      );
    }

    it('shows the list without Load more on a server that does not page', async () => {
      sessionsServer(null);
      const element = await mount();
      await waitUntil(() => (element as any).loadedSections.has('sessions'));
      await element.updateComplete;
      expect((element as any).sessions.length).to.be.greaterThan(0);
      expect((element as any).sessionTotal).to.equal(null);
      expect(
        Boolean(
          element.shadowRoot!.querySelector(
            '[data-testid="load-more-sessions"]'
          )
        )
      ).to.equal(false);
    });

    for (const source of ['header', 'empty page', 'gateway']) {
      it(`passes the ${source} cost veto to the pinned observer despite stale prices`, async () => {
        const element = await mount();
        await waitUntil(() => element['sessions'].length === 1);
        const observer = element.shadowRoot!.querySelector<
          HTMLElement & { hideCost: boolean }
        >('preloop-session-observer')!;
        observer.dispatchEvent(
          new CustomEvent('session-selected', {
            detail: { sessionId: 'runtime-session-2' },
          })
        );
        expect(observer.hideCost).to.be.false;
        if (source === 'gateway') {
          gatewayCall(element, 7, true);
        } else {
          fetchStub.callsFake(
            async (input: RequestInfo | URL, init?: RequestInit) => {
              const response = await defaultFetch(input, init);
              const include = new URL(
                String(input),
                location.origin
              ).searchParams.get('include');
              if (include !== (source === 'header' ? '' : 'sessions'))
                return response;
              const data = await response.json();
              data.agent.cost_withheld = true;
              return Response.json({
                agent: data.agent,
                sessions: [],
                session_total: source === 'header' ? null : 0,
                aggregate: null,
                usage_by_model: [],
              });
            }
          );
          if (source === 'header') await element['loadData'](true);
          else await element['loadSessions']({ refresh: true });
        }
        gatewayCall(element, 8);
        await element['loadSpend']();
        await element['loadUsageByModel'](true);
        await element.updateComplete;
        expect(observer.isConnected).to.be.true;
        expect(observer.hideCost).to.be.true;
        expect(element['selectedSessionId']).to.equal('runtime-session-2');
        expect(element['aggregate']).to.equal(null);
        expect(element['usageByModel']).to.be.empty;
        expect(
          element.shadowRoot!.querySelector('.strip-value')!.textContent
        ).to.contain('—');
      });
    }

    it('evicts the selected session and rejects an outstanding page on a header veto', async () => {
      const element = await mount();
      await waitUntil(() => element['sessions'].length === 1);
      const observer = element.shadowRoot!.querySelector(
        'preloop-session-observer'
      )!;
      observer.dispatchEvent(
        new CustomEvent('session-selected', {
          detail: { sessionId: 'runtime-session-2' },
        })
      );
      element['activityByServer'] = [
        {
          server_name: 'example',
          call_count: 1,
          successful_calls: 1,
          failed_calls: 0,
          last_activity_at: null,
        },
      ];
      element['activityByTool'] = [
        { ...element['activityByServer'][0], tool_name: 'sample' },
      ];
      let release!: () => void;
      const pending = new Promise<void>((resolve) => (release = resolve));
      let started = false;
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) => {
          const response = await defaultFetch(input, init);
          const include = new URL(
            String(input),
            location.origin
          ).searchParams.get('include');
          if (include === 'sessions') {
            started = true;
            await pending;
          }
          if (include !== '') return response;
          return Response.json({
            ...(await response.json()),
            sessions_withheld: true,
          });
        }
      );
      const more = element['loadSessions']({ more: true });
      await waitUntil(() => started);
      try {
        await element['loadData'](true);
        await element.updateComplete;
        expect(element['sessions']).to.be.empty;
        expect(element['sessionTotal']).to.equal(null);
        expect(element['selectedSessionId']).to.equal(null);
        expect(new URL(location.href).searchParams.has('session')).to.be.false;
        expect(element['activityByServer']).to.be.empty;
        expect(element['activityByTool']).to.be.empty;
        expect(observer.isConnected).to.be.false;
        expect(element['aggregate']?.estimated_cost).to.equal(0.57);
      } finally {
        release();
      }
      await more;
      expect(element['sessions']).to.be.empty;
      expect(element['sessionsLoadingMore']).to.be.false;
    });

    for (const denial of [
      'empty',
      'omitted',
      'masked',
      'profile',
      'cost',
      'sessions',
    ]) {
      it(`discards stale session prices past row 100 on ${denial} refresh`, async () => {
        let refused = false;
        fetchStub.callsFake(
          async (input: RequestInfo | URL, init?: RequestInit) => {
            const url = new URL(String(input), location.origin);
            if (
              url.pathname === '/api/v1/auth/users/me' &&
              refused &&
              denial === 'profile'
            )
              return Response.json({
                id: 'member',
                account_id: 'example',
                permissions: ['view_agents', 'view_runtime_sessions'],
              });
            if (url.searchParams.get('include') !== 'sessions')
              return defaultFetch(input, init);
            const agent = {
              id: 'agent-1',
              cost_withheld: refused && denial === 'cost',
            };
            if (refused && denial === 'sessions')
              return Response.json({
                agent,
                sessions: [],
                session_total: null,
                sessions_withheld: true,
              });
            if (refused && denial === 'empty')
              return Response.json({
                agent,
                sessions: [],
                session_total: null,
              });
            if (refused && denial === 'omitted')
              return Response.json({ agent });
            const offset = Number(url.searchParams.get('session_offset'));
            const limit = Number(url.searchParams.get('session_limit'));
            const sessions = Array.from({ length: limit }, (_, i) => ({
              id: 's-' + (offset + i),
              estimated_cost: 12.34,
              cost_is_known: true,
              cost_withheld: refused && denial === 'masked',
              optimization_potential_savings_usd: 2.34,
              total_requests: 3,
              token_usage: { total_tokens: 876 },
            }));
            return Response.json({ agent, sessions, session_total: 150 });
          }
        );
        const element = await mount();
        await waitUntil(() => element['sessions'].length === 20);
        for (let i = 0; i < 5; i++)
          await element['loadSessions']({ more: true });
        expect(element['sessions'][119].estimated_cost).to.equal(12.34);
        refused = true;
        invalidateUserProfileCache();
        await element['loadSessions']({ refresh: true });
        expect(element['sessionsError']).to.equal(null);
        if (
          denial === 'empty' ||
          denial === 'omitted' ||
          denial === 'sessions'
        ) {
          expect(element['sessions']).to.be.empty;
          expect(element['sessionTotal']).to.equal(null);
          if (denial !== 'sessions') {
            refused = false;
            await element['loadSessions']({ refresh: true });
            expect(element['sessions']).to.have.length(20);
          }
        } else {
          expect(element['sessions']).to.have.length(120);
          expect(element['sessions'][119].total_requests).to.equal(3);
          expect(element['sessionTotal']).to.equal(150);
          for (const session of element['sessions']) {
            expect(session.estimated_cost).to.equal(null);
            expect(session.cost_is_known).to.be.false;
            expect(session.optimization_potential_savings_usd).to.equal(null);
          }
        }
      });
    }

    it('clears both list versions on a detail veto despite current cost permission', async () => {
      const element = await mount();
      const scope = await getConsoleSnapshotScope();
      for (const version of ['v1', 'v2'])
        writeConsoleSnapshot(scope, 'agents-list-' + version + ':all', {
          items: [element['agent']],
        });
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) => {
          const response = await defaultFetch(input, init);
          if (!String(input).includes('include=aggregate')) return response;
          const data = await response.json();
          data.agent.cost_withheld = true;
          return Response.json(data);
        }
      );
      await element['loadSpend']();
      await element['loadSessions']({ refresh: true });
      await element['loadUsageByModel'](true);
      expect(element['sessions'][0].estimated_cost).to.equal(null);
      expect(element['aggregate']).to.equal(null);
      expect(element['usageByModel']).to.be.empty;
      for (const version of ['v1', 'v2'])
        expect(
          readConsoleSnapshot(scope, 'agents-list-' + version + ':all')
        ).to.equal(null);
    });

    it('keeps rows past the first 100 when a refresh lands', async () => {
      sessionsServer(150);
      const element = await mount();
      await waitUntil(() => (element as any).sessions.length === 20);
      for (let i = 0; i < 5; i++)
        await (element as any).loadSessions({ more: true });
      expect((element as any).sessions).to.have.length(120);
      await (element as any).loadSessions({ refresh: true });
      const ids = ((element as any).sessions as Array<{ id: string }>).map(
        (r) => r.id
      );
      expect(ids).to.have.length(120);
      expect(new Set(ids).size).to.equal(120);
      expect(ids[119]).to.equal('s-119');
    });

    it('keeps rows that new sessions push past the re-read', async () => {
      sessionsServer(150);
      const element = await mount();
      await waitUntil(() => (element as any).sessions.length === 20);
      for (let i = 0; i < 5; i++)
        await (element as any).loadSessions({ more: true });
      // Two new sessions arrive at the top: s-98 and s-99 fall past row 100.
      const shifted = (element as any).sessions.slice();
      fetchStub.callsFake(
        async () =>
          new Response(
            JSON.stringify({
              agent: { id: 'agent-1' },
              sessions: [
                {
                  id: 'new-1',
                  session_source_type: 'claude_code',
                  session_source_id: 'n1',
                },
                {
                  id: 'new-2',
                  session_source_type: 'claude_code',
                  session_source_id: 'n2',
                },
                ...shifted.slice(0, 98),
              ],
              session_total: 152,
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          )
      );
      await (element as any).loadSessions({ refresh: true });
      const ids = ((element as any).sessions as Array<{ id: string }>).map(
        (r) => r.id
      );
      expect(ids).to.have.length(122);
      expect(ids).to.include.members(['s-98', 's-99', 's-119']);
      expect(new Set(ids).size).to.equal(122);
    });

    it('never lets a refresh overwrite a page loaded after it', async () => {
      sessionsServer(60);
      const element = await mount();
      await waitUntil(() => (element as any).sessions.length === 20);
      const refresh = (element as any).loadSessions({ refresh: true });
      const more = (element as any).loadSessions({ more: true });
      await Promise.all([refresh, more]);
      expect((element as any).sessions).to.have.length(40);
    });

    it('withdraws old prices when both profile and session refresh fail', async () => {
      const element = await mount();
      await waitUntil(
        () => element['sessions'].length === 1 && !!element['aggregate']
      );
      invalidateUserProfileCache();
      fetchStub.callsFake(async () => new Response('{}', { status: 503 }));
      await element['loadSessions']({ refresh: true });
      expect(element['sessions']).to.be.empty;
      expect(element['aggregate']).to.equal(null);
      expect(element['agent']?.estimated_cost).to.equal(null);
    });

    it('keeps the list and says so when a session read fails', async () => {
      let failing = false;
      sessionsServer(45, () => failing);
      const element = await mount();
      await waitUntil(() => (element as any).sessions.length === 20);
      failing = true;
      await (element as any).loadSessions({ refresh: true });
      expect((element as any).sessions).to.have.length(20);
      expect((element as any).sessionsError).to.be.a('string');
    });

    it('reports a failed usage read instead of zero spend', async () => {
      sessionsServer(5, () => true);
      const element = await mount();
      await (element as any).loadUsageByModel(true);
      expect((element as any).usageError).to.be.a('string');
      expect((element as any).loadedSections.has('usage_by_model')).to.equal(
        false
      );
    });

    it('hides spend until the usage read resolves', async () => {
      let release!: () => void;
      const gate = new Promise<void>((resolve) => {
        release = resolve;
      });
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = String(input);
          // The classic page reads spend for a profile with view_cost.
          if (url === '/api/v1/auth/users/me')
            return new Response(
              JSON.stringify({
                id: 'user-1',
                account_id: 'one',
                permissions: ['view_agents', 'view_cost'],
              })
            );
          if (url.includes('include=usage_by_model')) await gate;
          return defaultFetch(input, init);
        }
      );
      const element = await mount();
      (element as any).activeTab = 'models';
      await element.updateComplete;
      const reading = (element as any).loadActiveTabData();
      await waitUntil(() => (element as any).editorContextReady);
      await element.updateComplete;
      const modelsCard = [
        ...element.shadowRoot!.querySelectorAll('sl-card'),
      ].find((card) => getDeepText(card).includes('Models & spend'));
      expect(modelsCard, 'models card while usage is in flight').to.exist;
      const pending = getDeepText(modelsCard);
      expect(pending).to.contain('openai/gpt-5');
      expect(pending).to.not.contain('spent');
      expect(pending).to.not.contain('$0.00');
      release();
      await reading;
      await element.updateComplete;
      expect(getDeepText(modelsCard)).to.contain('spent');
    });

    it('clears a usage error when the next read starts', async () => {
      let fail = true;
      let release!: () => void;
      const gate = new Promise<void>((resolve) => {
        release = resolve;
      });
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = String(input);
          if (url.includes('include=usage_by_model')) {
            if (fail) return new Response('{}', { status: 500 });
            await gate;
          }
          return defaultFetch(input, init);
        }
      );
      const element = await mount();
      await (element as any).loadUsageByModel(true);
      expect((element as any).usageError).to.be.a('string');
      fail = false;
      const retry = (element as any).loadUsageByModel(true);
      expect((element as any).usageError).to.equal(null);
      release();
      await retry;
      expect((element as any).usageError).to.equal(null);
      expect((element as any).loadedSections.has('usage_by_model')).to.equal(
        true
      );
    });

    it('spaces live refreshes out on a busy agent', async () => {
      const element = await mount();
      const clock = sinon.useFakeTimers({
        now: Date.now(),
        toFake: ['setTimeout', 'clearTimeout', 'Date'],
      });
      const load = sinon.stub(element as any, 'loadData').resolves();
      try {
        for (let i = 0; i < 10; i++) (element as any).scheduleRefresh();
        await clock.tickAsync(300);
        expect(load.callCount, 'one refresh for a burst').to.equal(1);
        expect(load.firstCall.args[0]).to.equal(true);
        (element as any).scheduleRefresh();
        await clock.tickAsync(5_000);
        expect(load.callCount, 'not again within the interval').to.equal(1);
        await clock.tickAsync(10_100);
        expect(load.callCount, 'the trailing refresh lands').to.equal(2);
      } finally {
        load.restore();
        clock.restore();
      }
    });

    it('keeps metadata and lifecycle actions in the More menu', async () => {
      const element = await mount();
      const actions = (element as any).agentActions as Array<{
        id: string;
        menu?: boolean;
      }>;
      const pinned = actions.filter((action) => action.menu).map((a) => a.id);
      expect(pinned).to.deep.equal([
        'rename',
        'edit-tags',
        'pause',
        'decommission',
        'remove',
      ]);
    });
  });

  describe('notes', () => {
    function withNotes(
      total: number,
      agentPatch: Record<string, unknown> = {}
    ): void {
      const posted: Array<Record<string, unknown>> = [];
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = typeof input === 'string' ? input : input.toString();
          if (url.startsWith('/api/v1/operator-notes')) {
            const method = (init?.method || 'GET').toUpperCase();
            if (method === 'POST') {
              const body = init?.body
                ? (JSON.parse(String(init.body)) as Record<string, unknown>)
                : {};
              const note = {
                note_id: String(body.note_id || `posted-${posted.length}`),
                state: 'pending',
                text: String(body.text || ''),
                author: body.author || {
                  display: 'dimitris',
                  auth_method: 'jwt',
                },
              };
              posted.unshift(note);
              return new Response(JSON.stringify(note), {
                status: 201,
                headers: { 'Content-Type': 'application/json' },
              });
            }
            const generated = Array.from(
              { length: Math.min(3, total) },
              (_, i) => ({
                note_id: `note-${i}`,
                state: 'delivered',
                text: `Conductor note ${i} ${'x'.repeat(600)}`,
                author: { display: 'dimitris', auth_method: 'jwt' },
              })
            );
            const notes = [...posted, ...generated].slice(0, 3);
            return new Response(
              JSON.stringify({ notes, total: total + posted.length }),
              {
                status: 200,
                headers: { 'Content-Type': 'application/json' },
              }
            );
          }
          const response = await defaultFetch(input, init);
          if (
            url.startsWith('/api/v1/agents/agent-1') &&
            !url.includes('/governance') &&
            response.ok
          ) {
            const body = await response.json();
            if (body.agent) Object.assign(body.agent, agentPatch);
            return new Response(JSON.stringify(body), {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            });
          }
          return response;
        }
      );
    }

    async function mount(): Promise<AgentDetailView> {
      const element = await fixture<AgentDetailView>(
        html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
      );
      await waitUntil(
        () => !(element as any).loading && (element as any).agent !== null,
        'Agent detail view did not finish loading'
      );
      await waitUntil(
        () => (element as any).notesPage !== null,
        'notes count did not load'
      );
      await element.updateComplete;
      return element;
    }

    it('keeps notes out of the page above the tabs, behind a counted tab', async () => {
      withNotes(48);
      const element = await mount();
      const root = element.shadowRoot!;
      // Nothing note-shaped renders until the tab is opened.
      expect(root.querySelector('operator-note-composer')).to.be.null;
      expect(root.querySelector('agent-notes-tab')).to.be.null;
      const tab = root.querySelector('[data-testid="notes-tab"]');
      expect(tab?.textContent?.replace(/\s+/g, ' ').trim()).to.equal(
        'Notes (48)'
      );
      const ids = ((element as any).agentActions as Array<{ id: string }>).map(
        (action) => action.id
      );
      expect(ids).to.include('note');
    });

    it('opens the Notes tab from the header Note action', async () => {
      withNotes(2);
      const element = await mount();
      const note = ((element as any).agentActions as Array<any>).find(
        (action) => action.id === 'note'
      );
      note.onClick();
      await waitUntil(() =>
        element.shadowRoot!.querySelector('agent-notes-tab')
      );
      expect((element as any).activeTab).to.equal('notes');
      expect(new URL(window.location.href).searchParams.get('tab')).to.equal(
        'notes'
      );
    });

    it('keeps a sent note in the tab and counts it', async () => {
      withNotes(5);
      const element = await mount();
      (element as any).activeTab = 'notes';
      await element.updateComplete;
      const tab = element.shadowRoot!.querySelector('agent-notes-tab')!;
      await (tab as any).updateComplete;
      expect(tab.shadowRoot!.querySelectorAll('li')).to.have.length(3);
      const sent = {
        note_id: 'note-new',
        state: 'pending',
        text: 'Rebase first.',
        author: { display: 'dimitris', auth_method: 'jwt' },
      };
      const composer = tab.shadowRoot!.querySelector('operator-note-composer')!;
      composer.dispatchEvent(
        new CustomEvent('operator-note-sent', {
          detail: sent,
          bubbles: true,
          composed: true,
        })
      );
      await element.updateComplete;
      await (tab as any).updateComplete;
      const rows = Array.from(tab.shadowRoot!.querySelectorAll('li'));
      expect(rows).to.have.length(4);
      expect(rows[0].getAttribute('data-testid')).to.equal(
        'agent-note-note-new'
      );
      const label = element.shadowRoot!.querySelector(
        '[data-testid="notes-tab"]'
      );
      expect(label?.textContent?.replace(/\s+/g, ' ').trim()).to.equal(
        'Notes (6)'
      );
      await fetch('/api/v1/operator-notes', {
        method: 'POST',
        body: JSON.stringify(sent),
      });
      // Leaving the tab and coming back reads a fresh page, not the stale one.
      (element as any).activeTab = 'sessions';
      await element.updateComplete;
      (element as any).activeTab = 'notes';
      await element.updateComplete;
      const remounted = element.shadowRoot!.querySelector('agent-notes-tab')!;
      expect((remounted as any).initial).to.equal(null);
      expect((element as any).notesPage).to.equal(null);
      expect(label?.textContent?.replace(/\s+/g, ' ').trim()).to.equal(
        'Notes (6)'
      );
      await waitUntil(
        () =>
          remounted.shadowRoot!.querySelector(
            '[data-testid="agent-note-note-new"]'
          ) !== null
      );
      const freshRows = Array.from(
        remounted.shadowRoot!.querySelectorAll('li')
      );
      expect(freshRows[0].getAttribute('data-testid')).to.equal(
        'agent-note-note-new'
      );
      // A fresh first page is three rows of six, so three stay behind Older.
      expect(
        remounted.shadowRoot!.querySelector('[data-testid="notes-older"]')
          ?.textContent
      ).to.contain('(3)');
    });

    it('drops a notes page that arrives after a send', async () => {
      withNotes(5);
      const element = await mount();
      let release!: (response: Response) => void;
      const pending = new Promise<Response>((resolve) => {
        release = resolve;
      });
      fetchStub.callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.startsWith('/api/v1/operator-notes')) return pending;
        return defaultFetch(input);
      });
      const loading = (element as any).loadNotesPage();
      (element as any).activeTab = 'notes';
      await element.updateComplete;
      const tab = element.shadowRoot!.querySelector('agent-notes-tab')!;
      tab.dispatchEvent(
        new CustomEvent('notes-count-changed', {
          detail: { total: 6 },
          bubbles: true,
          composed: true,
        })
      );
      await element.updateComplete;
      release(
        new Response(
          JSON.stringify({
            notes: [
              {
                note_id: 'note-stale',
                state: 'delivered',
                text: 'stale',
                author: { display: 'dimitris', auth_method: 'jwt' },
              },
            ],
            total: 5,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        )
      );
      await loading;
      expect((element as any).notesPage).to.equal(null);
      expect((element as any).notesTotal).to.equal(6);
    });

    it('offers no note box or tab to an agent no note can reach', async () => {
      withNotes(0, { supports_operator_notes: false });
      const element = await mount();
      const root = element.shadowRoot!;
      expect(root.querySelector('[data-testid="notes-tab"]')).to.be.null;
      const ids = ((element as any).agentActions as Array<{ id: string }>).map(
        (action) => action.id
      );
      expect(ids).not.to.include('note');
    });

    it('still lists earlier notes for an agent that can no longer receive one', async () => {
      withNotes(4, { supports_operator_notes: false });
      const element = await mount();
      const tab = element.shadowRoot!.querySelector(
        '[data-testid="notes-tab"]'
      );
      expect(tab, 'history stays reachable').to.exist;
    });
  });

  it('orders the action bar and keeps Remove last, outlined and set apart', async () => {
    const element = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );

    await waitUntil(
      () => !(element as any).loading && (element as any).agent !== null,
      'Agent detail view did not finish loading'
    );

    const actions = (element as any).agentActions as Array<{
      id: string;
      icon?: string;
      variant?: string;
      outline?: boolean;
      separated?: boolean;
    }>;
    const ids = actions.map((action) => action.id);
    expect(ids.indexOf('rename')).to.be.lessThan(ids.indexOf('edit-tags'));
    expect(ids.indexOf('edit-tags')).to.be.lessThan(ids.indexOf('pause'));
    expect(ids[ids.length - 1], 'Remove is last').to.equal('remove');

    // Pause is an everyday control, not a warning: amber competed with Talk.
    const pause = actions.find((action) => action.id === 'pause');
    expect(pause?.variant, 'Pause is neutral').to.equal('default');
    expect((pause as { icon?: string }).icon).to.equal('pause-fill');

    const remove = actions[actions.length - 1];
    expect(remove.variant).to.equal('danger');
    expect(remove.outline, 'Remove is outlined, never solid red').to.equal(
      true
    );
    expect(remove.separated, 'Remove is set apart').to.equal(true);
  });

  // The page kept its own action array and quietly lost Decommission, which
  // the list row has always offered for the same agent.
  it('offers the same lifecycle moves the agents list offers', async () => {
    const element = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );

    await waitUntil(
      () => !(element as any).loading && (element as any).agent !== null,
      'Agent detail view did not finish loading'
    );

    const ids = ((element as any).agentActions as Array<{ id: string }>).map(
      (action) => action.id
    );
    expect(ids).to.contain('decommission');
    expect(ids).to.contain('pause');
    expect(ids).to.not.contain('resume');
  });

  it('shows a desktop badge only for a loopback vnc or rdp agent', async () => {
    const element = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );

    await waitUntil(
      () => !(element as any).loading && (element as any).agent !== null,
      'Agent detail view did not finish loading'
    );

    const badge = () =>
      element.shadowRoot?.querySelector('sl-badge.desktop-badge');

    for (const desktop of [undefined, 'none'] as const) {
      (element as any).agent = { ...(element as any).agent, desktop };
      await element.updateComplete;
      expect(badge(), `no badge when desktop is ${String(desktop)}`).to.not
        .exist;
    }

    (element as any).agent = { ...(element as any).agent, desktop: 'vnc' };
    await element.updateComplete;
    expect(badge()?.textContent).to.contain('Desktop: VNC (loopback)');

    (element as any).agent = { ...(element as any).agent, desktop: 'rdp' };
    await element.updateComplete;
    expect(badge()?.textContent).to.contain('Desktop: RDP (loopback)');

    // An online desktop endpoint (#870) makes the live view reachable.
    (element as any).desktopEndpoints = [{ id: 'endpoint-1' }];
    await element.updateComplete;
    expect(badge()?.textContent).to.contain(
      'Desktop: RDP (live view available)'
    );
  });

  // Wave 4: tags are labels, not states, so they lost the pill and took a
  // leading tag icon instead of the hash.
  it('shows operator tags as text with a leading tag icon', async () => {
    const element = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );

    await waitUntil(
      () => !(element as any).loading && (element as any).agent !== null,
      'Agent detail view did not finish loading'
    );

    (element as any).agent = {
      ...(element as any).agent,
      tags: { team: 'platform', pilot: 'true' },
    };
    await element.updateComplete;

    const tagChips = Array.from(
      element.shadowRoot?.querySelectorAll('.badge-row sl-badge.tag-chip') || []
    );
    expect(tagChips.map((chip) => chip.getAttribute('variant'))).to.deep.equal([
      'neutral',
      'neutral',
    ]);
    expect(
      tagChips.map((chip) => chip.textContent?.replace(/\s+/g, '').trim())
    ).to.deep.equal(['team=platform', 'pilot']);
    expect(
      tagChips.every((chip) => chip.querySelector('sl-icon[name="tag"]')),
      'every tag chip has a leading tag icon'
    ).to.be.true;
  });

  it('does not read Idle next to calls that are arriving right now', async () => {
    const element = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    await waitUntil(
      () => !(element as any).loading && (element as any).agent !== null,
      'Agent detail view did not finish loading'
    );
    (element as any).agent = {
      ...(element as any).agent,
      turn_state: null,
      last_activity_at: null,
      last_request_at: null,
    };
    (element as any).liveActivity = {
      modelCalls: 27,
      toolCalls: 1,
      lastActivityAt: new Date().toISOString(),
    };
    element.requestUpdate();
    await element.updateComplete;
    const row = element.shadowRoot!.querySelector('.badge-row')!;
    expect(row.querySelector('sl-badge.status-chip')?.textContent).to.contain(
      'Working'
    );
    const live = row.querySelector('sl-badge.live-chip') as HTMLElement;
    expect(live, 'live chip').to.exist;
    expect(live.textContent!.replace(/\s+/g, ' ').trim()).to.equal(
      '28 calls since opened'
    );
    // A tint, not a second solid green status.
    expect(live.classList.contains('outline')).to.be.true;
  });

  // Wave 3 (A5): the facts about the agent are one hairline row between the
  // header and the tabs, not a 190px card holding one number.
  it('states the agent facts and its spend on one summary strip', async () => {
    const element = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );

    await waitUntil(
      () => !(element as any).loading && (element as any).agent !== null,
      'Agent detail view did not finish loading'
    );

    const strip = element.shadowRoot?.querySelector('.summary-strip');
    expect(strip, 'the summary strip is rendered').to.exist;
    expect(element.shadowRoot?.querySelector('.agent-overview'), 'no card').to
      .not.exist;

    const stripText = getDeepText(strip).replace(/\s+/g, ' ').trim();
    // Kind, the id the agent reports itself as, the reference it enrolled
    // with, and its status, in that order.
    expect(stripText).to.contain('Claude Code');
    expect(stripText).to.contain('claude-code-agent-1');
    expect(stripText).to.contain('claude-session-2');
    expect(
      strip?.querySelector('.badge-row sl-badge.status-chip')?.textContent
    ).to.contain('Your turn');

    // The spend is stated with the window it covers and what it is based on.
    expect(stripText).to.contain('Estimated spend · 30d');
    expect(stripText).to.contain('$0.57');
    expect(stripText).to.contain('4 requests');
    expect(
      strip?.querySelector('.strip-requests')?.getAttribute('title')
    ).to.equal('4 requests');

    // Volume leads the money on the strip as it does in the lists, so the
    // card this replaced did not take the token split down with it.
    const figures = strip?.querySelector(
      '[data-testid="agent-token-figures"] token-figures'
    ) as (HTMLElement & { updateComplete: Promise<unknown> }) | null;
    expect(figures, 'the strip states the token split').to.exist;
    await figures!.updateComplete;
    const figuresText = (figures!.shadowRoot?.textContent || '').replace(
      /\s+/g,
      ' '
    );
    expect(figuresText).to.contain('300 in');
    expect(figuresText).to.contain('120 out');
    // This aggregate reported no cache fields, so no hit rate is claimed.
    expect(figuresText).to.not.contain('hit');

    // One range control, the shared one, holding the selected window.
    const range = strip?.querySelector('time-range-select');
    expect(range, 'the strip carries the shared range control').to.exist;
    expect((range as unknown as { value: string }).value).to.equal('month');
    expect(strip?.querySelector('select'), 'no bare select').to.not.exist;
  });

  // DESIGN.md: the strip never wraps a UUID. Identifiers are shortened to
  // eight characters, the whole value stays in the title and on the
  // clipboard.
  it('shortens the uuids on the strip and keeps the full value to copy', async () => {
    const uuid = '2f1c8d9a-4b7e-4c21-9f3a-6d0e5b8c1a77';
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (
          url.startsWith('/api/v1/agents/agent-1') &&
          !url.includes('/governance')
        ) {
          const response = await defaultFetch(input, init);
          const payload = await response.json();
          payload.agent.session_source_id = uuid;
          payload.agent.session_reference = `agent-${uuid}`;
          return new Response(JSON.stringify(payload), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        return defaultFetch(input, init);
      }
    );

    const element = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    await waitUntil(
      () => !(element as any).loading && (element as any).agent !== null,
      'Agent detail view did not finish loading'
    );

    const strip = element.shadowRoot?.querySelector('.summary-strip');
    const ids = Array.from(strip?.querySelectorAll('.strip-id') || []);
    expect(ids.map((id) => id.textContent?.trim())).to.deep.equal([
      '2f1c8d9a\u2026',
      'agent-2f1c8d9a\u2026',
    ]);
    expect(ids.map((id) => id.getAttribute('title'))).to.deep.equal([
      uuid,
      `agent-${uuid}`,
    ]);

    // The full value goes to the clipboard, not to the screen.
    const copyButtons = Array.from(
      strip?.querySelectorAll('sl-copy-button') || []
    );
    expect(
      copyButtons.map((button) => button.getAttribute('value'))
    ).to.deep.equal([uuid, `agent-${uuid}`]);
    expect(strip?.textContent).to.not.contain('4b7e-4c21');
  });

  it('calls the session history panel in sentence case (U-13)', async () => {
    const element = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );

    await waitUntil(
      () => !(element as any).loading && (element as any).agent !== null,
      'Agent detail view did not finish loading'
    );

    const text = getDeepText(element).replace(/\s+/g, ' ');
    expect(text).to.not.contain('Sessions History');
    expect(text).to.contain('Session history');
    await element.updateComplete;
    const refresh = element.shadowRoot!.querySelector(
      'sl-icon-button[name="arrow-clockwise"]'
    );
    expect(refresh?.getAttribute('label')).to.equal('Refresh sessions');
  });

  it('lets the user pick the approval route for native tool approvals', async () => {
    const element = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );

    await waitUntil(
      () => !(element as any).loading && (element as any).agent !== null,
      'Agent detail view did not finish loading'
    );

    (element as any).activeTab = 'tools';
    await waitUntil(() => (element as any).editorContextReady);
    await element.updateComplete;

    const select = element.shadowRoot?.querySelector(
      '#agent-approval-workflow-select'
    ) as any;
    expect(select).to.exist;

    // Options: the account-default fallback plus every workflow.
    const optionValues = Array.from(select.querySelectorAll('sl-option')).map(
      (option: any) => option.value
    );
    expect(optionValues).to.deep.equal(['', 'wf-1']);

    // Selecting a workflow persists it through the governance PUT.
    (element as any).saveApprovalWorkflowSelection('wf-1');
    await new Promise((resolve) => setTimeout(resolve, 100));

    const putCall = fetchStub
      .getCalls()
      .find(
        (call) =>
          String(call.args[0]) === '/api/v1/agents/agent-1/governance' &&
          call.args[1]?.method === 'PUT'
      );
    expect(putCall).to.exist;
    const body = JSON.parse(putCall!.args[1].body);
    expect(body.approval_workflow_id).to.equal('wf-1');
  });

  it('lets the user switch native tool approvals off', async () => {
    const element = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );

    await waitUntil(
      () => !(element as any).loading && (element as any).agent !== null,
      'Agent detail view did not finish loading'
    );

    (element as any).activeTab = 'tools';
    await waitUntil(() => (element as any).editorContextReady);
    await element.updateComplete;

    // Default (field absent) renders as inherit; with no account default of
    // "off", the effective mode is enforce: no bypass warning.
    const modeSelect = element.shadowRoot?.querySelector(
      '#agent-native-tool-approvals-mode'
    ) as any;
    expect(modeSelect).to.exist;
    expect(modeSelect.value).to.equal('');
    expect(
      element.shadowRoot?.querySelector('#agent-native-tool-approvals-off-note')
    ).to.not.exist;

    // Selecting "off" persists native_tool_approvals="off" via the PUT.
    (element as any).saveNativeToolApprovalsMode('off');
    await new Promise((resolve) => setTimeout(resolve, 100));

    const putCall = fetchStub
      .getCalls()
      .find(
        (call) =>
          String(call.args[0]) === '/api/v1/agents/agent-1/governance' &&
          call.args[1]?.method === 'PUT'
      );
    expect(putCall).to.exist;
    const body = JSON.parse(putCall!.args[1].body);
    expect(body.native_tool_approvals).to.equal('off');

    // The bypass warning appears. The route still decides Claude Code's own
    // prompts, so it mutes only when those stay in the terminal.
    await element.updateComplete;
    const select = element.shadowRoot?.querySelector(
      '#agent-approval-workflow-select'
    ) as any;
    expect(select.disabled).to.be.false;
    // A rule that requires approval asks a person on this route in "auto" too.
    for (const claude_code_prompts of ['rules', 'auto']) {
      (element as any).governance = {
        ...(element as any).governance,
        claude_code_prompts,
      };
      await element.updateComplete;
      expect(select.disabled, claude_code_prompts).to.be.false;
    }
    (element as any).governance = {
      ...(element as any).governance,
      claude_code_prompts: 'terminal',
    };
    await element.updateComplete;
    expect(select.disabled).to.be.true;
    const note = element.shadowRoot?.querySelector(
      '#agent-native-tool-approvals-off-note'
    );
    expect(note).to.exist;
    const noteText = getDeepText(note).replace(/\s+/g, ' ');
    expect(noteText).to.contain('Approvals are bypassed server-side');
    expect(noteText).to.contain('How to fully disable the hook locally');

    // Selecting inherit clears the field (absent = inherit account default).
    (element as any).saveNativeToolApprovalsMode('');
    await new Promise((resolve) => setTimeout(resolve, 100));

    const enforcePut = fetchStub
      .getCalls()
      .filter(
        (call) =>
          String(call.args[0]) === '/api/v1/agents/agent-1/governance' &&
          call.args[1]?.method === 'PUT'
      )
      .pop();
    expect(enforcePut).to.exist;
    const enforceBody = JSON.parse(enforcePut!.args[1].body);
    expect(enforceBody.native_tool_approvals).to.equal(null);

    await element.updateComplete;
    expect(
      element.shadowRoot?.querySelector('#agent-native-tool-approvals-off-note')
    ).to.not.exist;
  });

  it("saves where Claude Code's own prompts are answered", async () => {
    const element = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    await waitUntil(
      () => !(element as any).loading && (element as any).agent !== null
    );
    (element as any).activeTab = 'tools';
    await waitUntil(() => (element as any).editorContextReady);
    await element.updateComplete;
    const control = () =>
      element.shadowRoot?.querySelector('#agent-claude-code-prompts') as any;
    expect(control().value).to.equal('');
    expect(control().textContent.replace(/\s+/g, ' ')).to.contain(
      'Account default: Ask in Preloop'
    );
    const options = [...control().querySelectorAll('sl-option')] as any[];
    expect(options.map((option) => option.value)).to.deep.equal([
      '',
      'ask',
      'rules',
      'auto',
      'terminal',
    ]);
    // The closed control shows the name only; the sentence is beside it.
    expect(options[3].getTextLabel()).to.equal('Approve automatically');
    const now = () =>
      element
        .shadowRoot!.querySelector('[data-prompts-now]')!
        .textContent!.replace(/\s+/g, ' ')
        .trim();
    expect(now()).to.contain('Now: Ask in Preloop. A person answers');

    control().value = 'terminal';
    control().dispatchEvent(new CustomEvent('sl-change'));
    const put = () =>
      fetchStub
        .getCalls()
        .filter(
          (call) =>
            String(call.args[0]) === '/api/v1/agents/agent-1/governance' &&
            call.args[1]?.method === 'PUT'
        )
        .pop();
    await waitUntil(put);
    const body = JSON.parse(put()!.args[1].body);
    expect(body.claude_code_prompts).to.equal('terminal');
    // The other setting is not touched.
    expect(body.native_tool_approvals).to.equal(null);
    await element.updateComplete;

    for (const choice of ['rules', 'auto']) {
      control().value = choice;
      control().dispatchEvent(new CustomEvent('sl-change'));
      await waitUntil(
        () =>
          JSON.parse(put()!.args[1].body).claude_code_prompts === choice &&
          (element as any).governance.claude_code_prompts === choice
      );
      await element.updateComplete;
    }
    expect(now()).to.contain('They will run without anyone seeing them first');

    (element as any).governance = {
      ...(element as any).governance,
      claude_code_prompts: null,
    };
    (element as any).accountClaudeCodePrompts = 'rules';
    await element.updateComplete;
    expect(control().textContent.replace(/\s+/g, ' ')).to.contain(
      'Account default: Follow my rules'
    );
    expect(now()).to.contain('Now: Follow my rules.');

    (element as any).agent = {
      ...(element as any).agent,
      agent_kind: 'codex_cli',
    };
    await element.updateComplete;
    expect(control(), 'only Claude Code has these prompts').to.not.exist;
  });

  it('lets the user update the available models from the Models & Spend tab', async () => {
    const element = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );

    await waitUntil(
      () => !(element as any).loading && (element as any).agent !== null,
      'Agent detail view did not finish loading'
    );

    (element as any).activeTab = 'models';
    await waitUntil(() => (element as any).editorContextReady);
    await element.updateComplete;

    // Every configured AI model renders as an allow toggle.
    const toggles = Array.from(
      element.shadowRoot!.querySelectorAll(
        'sl-checkbox[data-model-allow-toggle]'
      )
    );
    expect(
      toggles.map((t: any) => t.getAttribute('data-model-allow-toggle'))
    ).to.deep.equal(['openai/gpt-5', 'anthropic/claude-sonnet-4']);

    // Governance already allows openai/gpt-5, so only that one is checked.
    const gptToggle = element.shadowRoot?.querySelector(
      'sl-checkbox[data-model-allow-toggle="openai/gpt-5"]'
    ) as any;
    expect(gptToggle.checked).to.be.true;
    const claudeToggle = element.shadowRoot?.querySelector(
      'sl-checkbox[data-model-allow-toggle="anthropic/claude-sonnet-4"]'
    ) as any;
    expect(claudeToggle.checked).to.be.false;

    // Checking a model persists it through the governance PUT.
    claudeToggle.checked = true;
    claudeToggle.dispatchEvent(new Event('sl-change'));
    await new Promise((resolve) => setTimeout(resolve, 100));

    const putCall = fetchStub
      .getCalls()
      .filter(
        (call) =>
          String(call.args[0]) === '/api/v1/agents/agent-1/governance' &&
          call.args[1]?.method === 'PUT'
      )
      .pop();
    expect(putCall).to.exist;
    const body = JSON.parse(putCall!.args[1].body);
    expect(body.allowed_models).to.deep.equal([
      'anthropic/claude-sonnet-4',
      'openai/gpt-5',
    ]);
    // Budgets ride along unchanged; the model list is not rewritten from them.
    expect(body.model_budgets).to.deep.equal({
      'openai/gpt-5': { monthly_usd_limit: 25 },
    });

    await element.updateComplete;
    expect((element as any).governance.allowed_models).to.deep.equal([
      'anthropic/claude-sonnet-4',
      'openai/gpt-5',
    ]);
    // The status line reflects restricted mode.
    const status = element.shadowRoot?.querySelector(
      '#available-models-status'
    );
    expect(getDeepText(status).replace(/\s+/g, ' ')).to.contain(
      'may only use the checked models'
    );
  });

  describe('the model that writes the session summaries', () => {
    const model = { id: 'model-s', name: 'Example small', refused: true };
    beforeEach(() => setNewConsoleForTest(true));
    afterEach(() => resetConsolePreferencesForTest());
    async function open(
      summary: unknown,
      chosen: string[] = [],
      save?: () => Response
    ): Promise<{ el: AgentDetailView; sent: any[] }> {
      const sent: any[] = [];
      fetchStub.callsFake(async (input: any, init?: any) => {
        const url = String(input);
        if (!url.startsWith('/api/v1/agents/agent-1/governance'))
          return defaultFetch(input, init);
        if (init?.method === 'PUT') {
          sent.push(JSON.parse(init.body));
          if (save) return save();
        }
        return Response.json({
          subject_type: 'managed_agents',
          subject_id: 'agent-1',
          config: sent.at(-1) ?? {
            allowed_models: ['openai/gpt-5'],
            model_budgets: {},
            tool_rules: {},
            session_summary_models: chosen,
          },
          summary_model: summary,
        });
      });
      const el = await fixture<AgentDetailView>(
        html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
      );
      await waitUntil(() => !(el as any).loading && !!(el as any).agent);
      (el as any).activeTab = 'models';
      await waitUntil(() => (el as any).editorContextReady);
      await el.updateComplete;
      return { el, sent };
    }
    const control = (el: Element) =>
      el.shadowRoot!.querySelector<HTMLElement>('[data-summary-model]');
    const words = (el: Element) =>
      control(el)!.textContent!.replace(/\s+/g, ' ');

    it('is offered for summaries only, off until somebody chooses it', async () => {
      const { el, sent } = await open(model);
      const box = control(el)!.querySelector('sl-checkbox') as any;
      expect(box.checked).to.equal(false);
      expect(words(el)).to.contain(
        'Allow Example small for session summaries only'
      );
      expect(words(el)).to.contain('get no summary');
      box.checked = true;
      box.dispatchEvent(new Event('sl-change'));
      await waitUntil(() => sent.length === 1);
      expect(sent[0].session_summary_models).to.deep.equal(['model-s']);
      // The list the agent itself is held to does not change.
      expect(sent[0].allowed_models).to.deep.equal(['openai/gpt-5']);
      await waitUntil(() =>
        words(el).includes('The agent itself still cannot use it')
      );
      expect(words(el)).to.contain('until you choose again');
    });

    it('rides along with other changes and can be taken back', async () => {
      const { el, sent } = await open(model, ['model-s']);
      await (el as any).saveGovernance();
      expect(sent[0].session_summary_models).to.deep.equal(['model-s']);
      const box = control(el)!.querySelector('sl-checkbox') as any;
      expect(box.checked).to.equal(true);
      box.checked = false;
      box.dispatchEvent(new Event('sl-change'));
      await waitUntil(() => sent.length === 2);
      expect(sent[1].session_summary_models).to.deep.equal([]);
    });

    it('is not offered when the list allows the model or the reader may not see it', async () => {
      const allowed = await open({ ...model, refused: false });
      expect(control(allowed.el)).to.equal(null);
      const hidden = await open(null);
      expect(control(hidden.el)).to.equal(null);
      setNewConsoleForTest(false);
      const classic = await open(model);
      expect(control(classic.el)).to.equal(null);
    });

    it('shows the stored choice again after a failed save', async () => {
      sinon.stub(console, 'error');
      const { el, sent } = await open(model, [], () =>
        Response.json({ detail: 'Not allowed' }, { status: 403 })
      );
      const box = control(el)!.querySelector('sl-checkbox') as any;
      box.checked = true;
      box.dispatchEvent(new Event('sl-change'));
      await waitUntil(() => sent.length === 1 && !(el as any).actionLoading);
      await el.updateComplete;
      expect((el as any).governance.session_summary_models).to.deep.equal([]);
      const again = control(el)?.querySelector('sl-checkbox') as any;
      expect(again?.checked ?? false).to.equal(false);
      expect((el as any).error).to.be.a('string');
    });
  });

  it('unchecking the only allowed model clears the restriction via the manual override', async () => {
    const element = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );

    await waitUntil(
      () => !(element as any).loading && (element as any).agent !== null,
      'Agent detail view did not finish loading'
    );

    (element as any).activeTab = 'models';
    await waitUntil(() => (element as any).editorContextReady);
    await element.updateComplete;

    // Governance allows exactly openai/gpt-5. Unchecking it empties the list,
    // which the backend reads as "every model allowed".
    const gptToggle = element.shadowRoot?.querySelector(
      'sl-checkbox[data-model-allow-toggle="openai/gpt-5"]'
    ) as any;
    gptToggle.checked = false;
    gptToggle.dispatchEvent(new Event('sl-change'));
    await new Promise((resolve) => setTimeout(resolve, 100));

    const putCall = fetchStub
      .getCalls()
      .filter(
        (call) =>
          String(call.args[0]) === '/api/v1/agents/agent-1/governance' &&
          call.args[1]?.method === 'PUT'
      )
      .pop();
    expect(putCall).to.exist;
    const body = JSON.parse(putCall!.args[1].body);
    expect(body.allowed_models).to.deep.equal([]);

    await element.updateComplete;
    // The toggle must stay unchecked after the re-render instead of bouncing
    // back to checked: an empty list is "all allowed", rendered as such.
    expect(gptToggle.checked).to.be.false;
    // This fixture agent has no configured bindings, so an empty allowlist
    // really is "every model allowed".
    const status = element.shadowRoot?.querySelector(
      '#available-models-status'
    );
    expect(getDeepText(status).replace(/\s+/g, ' ')).to.contain(
      'Every model is currently allowed'
    );

    const overrideInput = element.shadowRoot?.querySelector(
      'sl-input[label="Allowed models"]'
    ) as any;
    expect(overrideInput.value).to.equal('');
  });

  it('describes the configured-models default when bindings exist and no allowlist is set', async () => {
    const element = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );

    await waitUntil(
      () => !(element as any).loading && (element as any).agent !== null,
      'Agent detail view did not finish loading'
    );

    // Two onboarding bindings and an empty allowlist: the gateway offers the
    // agent exactly those two models, and the status line must say so
    // instead of claiming every model is allowed.
    (element as any).agent = {
      ...(element as any).agent,
      configured_models: [
        {
          ai_model_id: 'model-astra',
          gateway_alias: 'openai/gpt-6-astra',
          config_key: 'model',
          binding_type: 'configured',
          is_primary: true,
          status: 'gateway_ready',
        },
        {
          ai_model_id: 'model-sol',
          gateway_alias: 'openai/gpt-6.1-sol',
          config_key: 'gateway.autoregister.gpt-6.1-sol',
          binding_type: 'configured',
          is_primary: false,
          status: 'gateway_ready',
        },
      ],
    };
    (element as any).activeTab = 'models';
    await waitUntil(() => (element as any).editorContextReady);
    await element.updateComplete;
    // The governance fixture allows openai/gpt-5; clear it the way the
    // console does when the last checkbox is unchecked.
    (element as any).governance = {
      ...(element as any).governance,
      allowed_models: [],
    };
    (element as any).allowedModelsText = '';
    await element.updateComplete;

    const status = element.shadowRoot?.querySelector(
      '#available-models-status'
    );
    const text = getDeepText(status).replace(/\s+/g, ' ');
    expect(text).to.contain('uses its configured models');
    expect(text).to.contain('2');
    expect(text).to.not.contain('Every model is currently allowed'); // The footer under the alias field must tell the same story (#2589).
    const help = getDeepText(
      element.shadowRoot?.querySelector('#allowed-models-help')
    ).replace(/\s+/g, ' ');
    expect(help).to.not.contain('allow all models');
    expect(help).to.not.contain('allow every model');
    expect(help).to.contain('only the configured models');
  });

  it('keeps a model somebody else removed out of the list when another setting is saved', async () => {
    const usual = window.fetch;
    let stored: Record<string, unknown> = {
      allowed_models: ['openai/gpt-5', 'openai/gpt-4o'],
      model_budgets: {},
      tool_rules: {},
      native_tool_approvals: null,
    };
    let revision = 1;
    fetchStub.restore();
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = new URL(String(input), location.origin);
        if (!url.pathname.endsWith('/agents/agent-1/governance'))
          return usual(input, init);
        if (init?.method === 'PUT') {
          const basis = url.searchParams.get('expected_revision');
          if (basis !== null && basis !== String(revision))
            return new Response('{"detail":"changed"}', { status: 409 });
          stored = JSON.parse(String(init.body));
          revision++;
        }
        return new Response(
          JSON.stringify({ config: stored, revision: String(revision) }),
          { headers: { 'Content-Type': 'application/json' } }
        );
      });
    const element = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    const toasts: string[] = [];
    element.addEventListener('show-toast', (event) =>
      toasts.push((event as CustomEvent).detail.message)
    );
    const view = element as any;
    await waitUntil(() => !view.loading && view.agent !== null);
    view.activeTab = 'models';
    await waitUntil(() => view.editorContextReady);
    // Somebody else removes a model while this page stays open.
    stored = { ...stored, allowed_models: ['openai/gpt-5'] };
    revision++;
    view.saveNativeToolApprovalsMode('off');
    await waitUntil(() => stored.native_tool_approvals === 'off');
    expect(stored.allowed_models).to.deep.equal(['openai/gpt-5']);
    await waitUntil(() => toasts.length === 1);
    expect(toasts[0]).to.contain('Both changes are kept');
    expect(view.governance.allowed_models).to.deep.equal(['openai/gpt-5']);

    // Both now change the same setting: theirs stays and is shown.
    stored = { ...stored, native_tool_approvals: 'enforce' };
    revision++;
    view.saveNativeToolApprovalsMode('');
    await waitUntil(() => toasts.length === 2);
    expect(toasts[1]).to.contain('Your change was not saved');
    expect(stored.native_tool_approvals).to.equal('enforce');
    expect(view.governance.native_tool_approvals).to.equal('enforce');
    expect(view.error).to.equal(null);
  });

  it('keeps every quick change of one person without a word about somebody else', async () => {
    const element = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    const view = element as any;
    let toasts = 0;
    element.addEventListener('show-toast', () => toasts++);
    await waitUntil(() => !view.loading && view.agent !== null);
    view.activeTab = 'models';
    await waitUntil(() => view.editorContextReady);
    view.saveNativeToolApprovalsMode('off');
    void view.saveAllowedModels(['openai/gpt-5', 'b']);
    void view.saveAllowedModels(['openai/gpt-5', 'b', 'c']);
    await view.governanceSaveChain;
    await waitUntil(() => !view.actionLoading);
    const last = fetchStub
      .getCalls()
      .filter((call) => call.args[1]?.method === 'PUT')
      .pop();
    const body = JSON.parse(String(last!.args[1].body));
    expect(body.allowed_models).to.deep.equal(['openai/gpt-5', 'b', 'c']);
    expect(body.native_tool_approvals).to.equal('off');
    expect(view.governance.allowed_models).to.deep.equal(body.allowed_models);
    expect(toasts).to.equal(0);
  });

  it('saving budgets no longer derives allowed_models from the budget keys', async () => {
    const element = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );

    await waitUntil(
      () => !(element as any).loading && (element as any).agent !== null,
      'Agent detail view did not finish loading'
    );

    // Governance loads with allowed_models=['openai/gpt-5']. Editing the
    // budgets to add a different model must not silently allow that model.
    (element as any).activeTab = 'models';
    await waitUntil(() => (element as any).editorContextReady);
    (element as any).modelBudgetsText = JSON.stringify({
      'openai/gpt-5': { monthly_usd_limit: 25 },
      'anthropic/claude-sonnet-4': { monthly_usd_limit: 10 },
    });
    await (element as any).saveGovernance();

    const putCall = fetchStub
      .getCalls()
      .filter(
        (call) =>
          String(call.args[0]) === '/api/v1/agents/agent-1/governance' &&
          call.args[1]?.method === 'PUT'
      )
      .pop();
    expect(putCall).to.exist;
    const body = JSON.parse(putCall!.args[1].body);
    expect(body.model_budgets['anthropic/claude-sonnet-4']).to.deep.equal({
      monthly_usd_limit: 10,
    });
    expect(body.allowed_models).to.deep.equal(['openai/gpt-5']);
  });

  /**
   * Re-stub fetch so the account models carry display names distinct from
   * their gateway aliases and the stored allowlist uses the legacy keys
   * (display name, model id) the console used to persist.
   */
  function stubDisplayNamedModels(allowedModels: unknown[]): void {
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url === '/api/v1/ai-models') {
          return new Response(
            JSON.stringify([
              {
                id: 'model-alpha',
                name: 'Alpha Chat',
                provider_name: 'acme',
                model_identifier: 'alpha-chat',
                meta_data: {
                  gateway: { enabled: true, model_alias: 'acme/alpha-chat' },
                },
              },
              {
                id: 'model-beta',
                name: 'Beta Flash',
                provider_name: 'other',
                model_identifier: 'beta-flash',
                meta_data: { gateway: { enabled: true } },
              },
            ]),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        if (
          url === '/api/v1/agents/agent-1/governance' &&
          (!init?.method || init.method === 'GET')
        ) {
          return new Response(
            JSON.stringify({
              subject_type: 'managed_agents',
              subject_id: 'agent-1',
              config: {
                allowed_models: allowedModels,
                model_budgets: {},
                tool_rules: {},
              },
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        return defaultFetch(input, init);
      }
    );
  }

  /**
   * Re-stub fetch so two imports of the same upstream model share one bare
   * tail (acme/alpha-chat and vendor/alpha-chat).
   */
  function stubSameTailModels(allowedModels: string[]): void {
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url === '/api/v1/ai-models') {
          return new Response(
            JSON.stringify([
              {
                id: 'model-alpha',
                name: 'Alpha Chat',
                provider_name: 'acme',
                model_identifier: 'alpha-chat',
                meta_data: {
                  gateway: { enabled: true, model_alias: 'acme/alpha-chat' },
                },
              },
              {
                id: 'model-alpha-import',
                name: 'Imported alpha-chat',
                provider_name: 'vendor',
                model_identifier: 'alpha-chat',
                meta_data: {
                  gateway: {
                    enabled: true,
                    model_alias: 'vendor/alpha-chat',
                  },
                },
              },
              {
                id: 'model-beta',
                name: 'Beta Flash',
                provider_name: 'other',
                model_identifier: 'beta-flash',
                meta_data: { gateway: { enabled: true } },
              },
            ]),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        if (
          url === '/api/v1/agents/agent-1/governance' &&
          (!init?.method || init.method === 'GET')
        ) {
          return new Response(
            JSON.stringify({
              subject_type: 'managed_agents',
              subject_id: 'agent-1',
              config: {
                allowed_models: allowedModels,
                model_budgets: {},
                tool_rules: {},
              },
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        return defaultFetch(input, init);
      }
    );
  }

  /** Re-stub fetch with one model whose configured alias differs from its identifier. */
  function stubCustomAliasModel(allowedModels: string[]): void {
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url === '/api/v1/ai-models') {
          return new Response(
            JSON.stringify([
              {
                id: 'model-gamma',
                name: 'Gamma Chat',
                provider_name: 'acme',
                model_identifier: 'gamma-upstream-v2',
                meta_data: {
                  gateway: { enabled: true, model_alias: 'team/gamma' },
                },
              },
            ]),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        if (
          url === '/api/v1/agents/agent-1/governance' &&
          (!init?.method || init.method === 'GET')
        ) {
          return new Response(
            JSON.stringify({
              subject_type: 'managed_agents',
              subject_id: 'agent-1',
              config: {
                allowed_models: allowedModels,
                model_budgets: {},
                tool_rules: {},
              },
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        return defaultFetch(input, init);
      }
    );
  }

  async function loadModelsTab(): Promise<AgentDetailView> {
    const element = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    await waitUntil(
      () => !(element as any).loading && (element as any).agent !== null,
      'Agent detail view did not finish loading'
    );
    (element as any).activeTab = 'models';
    await waitUntil(() => (element as any).editorContextReady);
    await element.updateComplete;
    return element;
  }

  function lastGovernancePutBody(): any {
    const putCall = fetchStub
      .getCalls()
      .filter(
        (call) =>
          String(call.args[0]) === '/api/v1/agents/agent-1/governance' &&
          call.args[1]?.method === 'PUT'
      )
      .pop();
    expect(putCall).to.exist;
    return JSON.parse(putCall!.args[1].body);
  }

  it('shows inherited Claude releases and keeps an exact ID pinned', async () => {
    stubDisplayNamedModels(['anthropic/claude-opus-5-5']);
    const element = await loadModelsTab();
    (element as any).availableModels = ['5-5', '5-6'].map((version) => ({
      id: 'model-' + version,
      provider_name: 'anthropic',
      name: 'Claude Opus ' + version.replace('-', '.'),
      model_identifier: 'claude-opus-' + version,
    }));
    await element.updateComplete;
    const boxes = element.shadowRoot!.querySelectorAll(
      'sl-checkbox[data-model-allow-toggle]'
    );
    expect((boxes[1] as any).checked).to.be.true;
    expect((boxes[1] as any).disabled).to.be.true;
    (element as any).handleAllowedModelsTextChange('model-5-5');
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(lastGovernancePutBody().allowed_models).to.deep.equal(['model-5-5']);
  });

  it('renders legacy display-name allowlist entries as checked models and persists aliases', async () => {
    stubDisplayNamedModels(['Alpha Chat']);
    const element = await loadModelsTab();

    // Toggles are keyed by gateway alias, labelled by display name.
    const toggles = Array.from(
      element.shadowRoot!.querySelectorAll(
        'sl-checkbox[data-model-allow-toggle]'
      )
    );
    expect(
      toggles.map((t: any) => t.getAttribute('data-model-allow-toggle'))
    ).to.deep.equal(['acme/alpha-chat', 'other/beta-flash']);
    const alphaToggle = toggles[0] as any;
    expect(alphaToggle.checked).to.be.true;
    expect(getDeepText(alphaToggle)).to.contain('Alpha Chat');
    const betaToggle = toggles[1] as any;
    expect(betaToggle.checked).to.be.false;

    // The manual override shows the policy as aliases, not display names.
    const overrideInput = element.shadowRoot?.querySelector(
      'sl-input[label="Allowed models"]'
    ) as any;
    expect(overrideInput.value).to.equal('acme/alpha-chat');

    // Checking the second model rewrites the whole list to aliases.
    betaToggle.checked = true;
    betaToggle.dispatchEvent(new Event('sl-change'));
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(lastGovernancePutBody().allowed_models).to.deep.equal([
      'acme/alpha-chat',
      'other/beta-flash',
    ]);
  });

  it('renders model-id allowlist entries as checked and converts typed names to aliases', async () => {
    stubDisplayNamedModels(['model-beta']);
    const element = await loadModelsTab();

    const betaToggle = element.shadowRoot?.querySelector(
      'sl-checkbox[data-model-allow-toggle="other/beta-flash"]'
    ) as any;
    expect(betaToggle.checked).to.be.true;
    const alphaToggle = element.shadowRoot?.querySelector(
      'sl-checkbox[data-model-allow-toggle="acme/alpha-chat"]'
    ) as any;
    expect(alphaToggle.checked).to.be.false;

    // Typing display names, ids, bare tails, and unknown aliases into the
    // override persists aliases where a model is known and keeps the rest.
    const overrideInput = element.shadowRoot?.querySelector(
      'sl-input[label="Allowed models"]'
    ) as any;
    overrideInput.value = 'alpha chat, model-beta, beta-flash, other/unknown';
    overrideInput.dispatchEvent(new Event('sl-change'));
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(lastGovernancePutBody().allowed_models).to.deep.equal([
      'acme/alpha-chat',
      'other/beta-flash',
      'other/unknown',
    ]);
  });

  it('drops non-string allowlist entries instead of stringifying them', async () => {
    stubDisplayNamedModels(['Alpha Chat', null, 3]);
    const element = await loadModelsTab();

    const overrideInput = element.shadowRoot?.querySelector(
      'sl-input[label="Allowed models"]'
    ) as any;
    expect(overrideInput.value).to.equal('acme/alpha-chat');
  });

  it('keeps an ambiguous bare-tail entry as typed instead of narrowing it to one import', async () => {
    stubSameTailModels(['alpha-chat']);
    const element = await loadModelsTab();

    // The bare tail matches two rows, so it resolves to neither alias: the
    // override shows it unchanged and both same-tail toggles render
    // unchecked (the backend honours the tail for both rows).
    const overrideInput = element.shadowRoot?.querySelector(
      'sl-input[label="Allowed models"]'
    ) as any;
    expect(overrideInput.value).to.equal('alpha-chat');
    for (const alias of ['acme/alpha-chat', 'vendor/alpha-chat']) {
      const toggle = element.shadowRoot?.querySelector(
        `sl-checkbox[data-model-allow-toggle="${alias}"]`
      ) as any;
      expect(toggle.checked).to.be.false;
    }

    // Toggling an unrelated model must not rewrite the bare tail to one
    // import's alias.
    const betaToggle = element.shadowRoot?.querySelector(
      'sl-checkbox[data-model-allow-toggle="other/beta-flash"]'
    ) as any;
    betaToggle.checked = true;
    betaToggle.dispatchEvent(new Event('sl-change'));
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(lastGovernancePutBody().allowed_models).to.deep.equal([
      'alpha-chat',
      'other/beta-flash',
    ]);
  });

  it('checks a model whose allowlist entry is its bare model_identifier under a custom alias', async () => {
    stubCustomAliasModel(['gamma-upstream-v2']);
    const element = await loadModelsTab();

    // The gateway accepts the bare identifier even though the model answers
    // to team/gamma, so the console must show it as allowed and write it
    // back under the alias.
    const gammaToggle = element.shadowRoot?.querySelector(
      'sl-checkbox[data-model-allow-toggle="team/gamma"]'
    ) as any;
    expect(gammaToggle.checked).to.be.true;
    const overrideInput = element.shadowRoot?.querySelector(
      'sl-input[label="Allowed models"]'
    ) as any;
    expect(overrideInput.value).to.equal('team/gamma');

    gammaToggle.checked = false;
    gammaToggle.dispatchEvent(new Event('sl-change'));
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(lastGovernancePutBody().allowed_models).to.deep.equal([]);
  });

  describe('navigation and failure states', () => {
    afterEach(() => {
      window.history.replaceState({}, '', '/');
    });

    it('writes the open tab to ?tab= so a reload keeps it', async () => {
      window.history.replaceState({}, '', '/console/agents/agent-1');
      const element = await fixture<AgentDetailView>(
        html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
      );
      await waitUntil(() => !(element as any).loading);
      await element.updateComplete;

      const group = element.shadowRoot!.querySelector('sl-tab-group')!;
      group.dispatchEvent(
        new CustomEvent('sl-tab-show', { detail: { name: 'tools' } })
      );
      expect(new URL(window.location.href).searchParams.get('tab')).to.equal(
        'tools'
      );
      expect(window.location.pathname).to.equal('/console/agents/agent-1');
    });

    it('sends Back to the Agents list on a page loaded directly', async () => {
      window.history.replaceState(null, '', '/console/agents/agent-1');
      const element = await fixture<AgentDetailView>(
        html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
      );
      await waitUntil(() => !(element as any).loading);
      await element.updateComplete;
      const back = sinon.stub(window.history, 'back');
      try {
        const click = new MouseEvent('click', { cancelable: true });
        (element as any).handleBack(click);
        // The click is left alone, so the button's href (/console/agents)
        // is followed instead of leaving the console.
        expect(click.defaultPrevented).to.equal(false);
        expect(back.called).to.equal(false);
      } finally {
        back.restore();
      }
    });

    it('goes back in history after an in-app navigation', async () => {
      // The router writes in-app entries with pushState, which never updates
      // document.referrer; the entry's own in-app depth is what counts.
      window.history.replaceState(null, '', '/console/agents');
      window.history.pushState(
        historyStateForNavigation('push'),
        '',
        '/console/agents/agent-1'
      );
      const element = await fixture<AgentDetailView>(
        html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
      );
      await waitUntil(() => !(element as any).loading);
      await element.updateComplete;
      const back = sinon.stub(window.history, 'back');
      try {
        const click = new MouseEvent('click', { cancelable: true });
        (element as any).handleBack(click);
        expect(click.defaultPrevented).to.equal(true);
        expect(back.calledOnce).to.equal(true);
      } finally {
        back.restore();
      }
    });

    it('links Back to the Agents list for a reader with no history here', async () => {
      const element = await fixture<AgentDetailView>(
        html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
      );
      await waitUntil(() => !(element as any).loading);
      await element.updateComplete;
      const back = element.shadowRoot!.querySelector('sl-button.back-button');
      expect(back?.getAttribute('href')).to.equal('/console/agents');
    });

    it('offers Back to Agents and Try again when the agent fails to load', async () => {
      let fail = true;
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = typeof input === 'string' ? input : input.toString();
          if (fail && url.startsWith('/api/v1/agents/agent-1')) {
            return new Response(JSON.stringify({ detail: 'Unavailable' }), {
              status: 500,
            });
          }
          return defaultFetch(input, init);
        }
      );
      const element = await fixture<AgentDetailView>(
        html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
      );
      await waitUntil(() => !(element as any).loading);
      await element.updateComplete;

      const root = element.shadowRoot!;
      const alert = root.querySelector('[data-agent-error]');
      expect(alert?.textContent).to.contain('Could not load this agent');
      const back = root.querySelector('view-header sl-button');
      expect(back?.getAttribute('href')).to.equal('/console/agents');
      expect(back?.textContent).to.contain('Back to Agents');

      fail = false;
      const retry = [...alert!.querySelectorAll('sl-button')].find((button) =>
        button.textContent?.includes('Try again')
      ) as HTMLElement;
      retry.click();
      await waitUntil(() =>
        getDeepText(element).includes('Claude Code Workspace')
      );
    });

    it('says "Agent not found" without internal jargon', async () => {
      const element = document.createElement(
        'agent-detail-view'
      ) as AgentDetailView & Record<string, any>;
      element.initialized = true;
      element.loading = false;
      element.error = null;
      element.agent = null;
      element.loadData = async () => undefined;
      document.body.appendChild(element);
      try {
        element.loading = false;
        await element.updateComplete;
        const text = element.shadowRoot!.textContent || '';
        expect(text).to.contain('Agent not found');
        expect(text).to.not.contain('Managed agent');
      } finally {
        element.remove();
      }
    });
  });
  for (const enabled of [false, true])
    it(
      (enabled ? 'New' : 'Classic') +
        ' keeps one current provider assignment without remounting key reveal',
      async () => {
        setNewConsoleForTest(enabled);
        const cache = new ConsoleReadCache({
          person: 'user-1',
          effectivePerson: 'user-1',
          scope: 'account',
          account: 'demo',
          accessRevision: 'one',
        });
        setConsoleSession({
          enabled,
          cache,
          permissions: ['view_agents', 'manage_account'],
        });
        const route = (tab: string) => ({
          params: { agentId: 'agent-1' },
          search:
            '?tab=' +
            tab +
            (['tools', 'credentials'].includes(tab) ? '&assign=reports' : ''),
        });
        try {
          const el = document.createElement(
            'agent-detail-view'
          ) as AgentDetailView;
          el.onBeforeEnter(route(enabled ? 'connections' : 'credentials'));
          await fixture(el);
          const root = el.shadowRoot!;
          const panels = () => root.querySelectorAll('upstream-connections');
          await waitUntil(() => panels().length === 1);
          const card = root.querySelector('agent-credentials-card');
          expect(card).to.exist;
          for (const tab of enabled
            ? ['rules', 'access', 'tools', 'credentials']
            : ['tools', 'credentials']) {
            el.onBeforeEnter(route(tab));
            await el.updateComplete;
            await waitUntil(() => panels().length === 1);
            expect(panels()[0]).to.have.property('principalId', 'agent-1');
            expect(panels()[0]).to.have.property(
              'focusServer',
              ['tools', 'credentials'].includes(tab) ? 'reports' : ''
            );
            expect(root.querySelector('agent-credentials-card')).to.equal(card);
          }
          if (enabled) {
            Object.assign(el, { pageIdentity: true });
            await el.updateComplete;
            expect(panels()).to.have.length(0);
            Object.assign(el, { pageIdentity: false });
            await el.updateComplete;
          }
          Object.assign(el, {
            agent: { ...(el as any).agent, lifecycle_state: 'decommissioned' },
          });
          await el.updateComplete;
          expect(panels()).to.have.length(0);
          cache.dispose();
          await el.updateComplete;
          expect(root.querySelector('agent-credentials-card')).to.be.null;
        } finally {
          setConsoleSession(null);
          resetConsolePreferencesForTest();
        }
      }
    );

  it('keeps the assignment independent of denied governance and drops it on failed identity refresh', async () => {
    fetchStub
      .withArgs('/api/v1/agents/agent-1/governance')
      .callsFake(async () => Response.json({}, { status: 403 }));
    const el = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    await waitUntil(() => !!(el as any).agent);
    Object.assign(el, { activeTab: 'tools' });
    await waitUntil(() => !!(el as any).editorContextError);
    const root = el.shadowRoot!;
    expect(root.querySelector('tools-editor-component')).to.be.null;
    expect(root.querySelector('upstream-connections')).to.have.property(
      'principalId',
      'agent-1'
    );
    fetchStub
      .withArgs(sinon.match(/agents\/agent-1\?include=&lightweight/))
      .callsFake(async () => Response.json({}, { status: 403 }));
    await (el as any).loadData(true);
    await waitUntil(() =>
      root.textContent?.includes('Provider assignments unavailable')
    );
    expect(root.querySelector('upstream-connections')).to.be.null;
  });

  it('exposes the shared credential create action and hides keys for shared agents', async () => {
    const el = await fixture<AgentDetailView>(
      html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
    );
    await waitUntil(() => !(el as any).loading);
    await showTab(el, 'credentials');
    const card = el.shadowRoot!.querySelector('agent-credentials-card') as any;
    const open = sinon.stub(card, 'openCreate').resolves(null);
    expect(card.agentId).to.equal('agent-1');
    await showTab(el, 'sessions');
    await el.openCreateCredential();
    expect(new URL(window.location.href).searchParams.get('tab')).to.equal(
      'credentials'
    );
    expect(open.calledOnce).to.equal(true);
    (el as any).agent = { ...(el as any).agent, is_shared: true };
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('agent-credentials-card')).to.equal(
      null
    );
    expect(await el.openCreateCredential()).to.equal(null);
  });

  describe('Models tab spend follows access and price coverage', () => {
    type Row = Record<string, unknown>;
    const row = (alias: string, extra: Row): Row => ({
      ai_model_id: null,
      model_alias: alias,
      provider_name: 'provider-a',
      request_count: 2,
      token_usage: {
        prompt_tokens: 10,
        completion_tokens: 0,
        total_tokens: 10,
      },
      last_request_at: '2026-03-10T09:58:00Z',
      ...extra,
    });
    const checked = { unpriced_request_count: 0, zero_priced_request_count: 0 };
    /**
     * The classic page's profile: null permissions is a server without roles
     * (everything allowed); 'fail' answers the profile read with a 500.
     */
    let profile: string[] | null | 'fail' = null;
    beforeEach(() => {
      profile = null;
      invalidateApiCaches();
    });
    afterEach(() => invalidateApiCaches());

    /** Answer the per-model read with these rows and withheld mark. */
    function answerModels(
      rows: Row[],
      withheld = false,
      gate?: Promise<void>
    ): void {
      fetchStub.callsFake(
        async (input: RequestInfo | URL, init?: RequestInit) => {
          const url = String(input);
          if (url === '/api/v1/auth/users/me') {
            if (profile === 'fail') return new Response('{}', { status: 500 });
            return new Response(
              JSON.stringify({
                id: 'one',
                account_id: 'one',
                username: 'reader',
                email: 'reader@example.com',
                permissions: profile,
              })
            );
          }
          if (!url.includes('include=usage_by_model'))
            return defaultFetch(input, init);
          if (gate) await gate;
          const base = await (await defaultFetch(input, init)).json();
          return new Response(
            JSON.stringify({
              ...base,
              agent: { ...base.agent, cost_withheld: withheld || undefined },
              usage_by_model: rows,
            })
          );
        }
      );
    }

    async function openModels(aliases: string[]): Promise<AgentDetailView> {
      const element = await fixture<AgentDetailView>(
        html`<agent-detail-view agentId="agent-1"></agent-detail-view>`
      );
      await waitUntil(
        () => !(element as any).loading && (element as any).agent !== null,
        'Agent detail view did not finish loading'
      );
      (element as any).activeTab = 'models';
      await waitUntil(() => (element as any).editorContextReady);
      (element as any).governance = {
        ...(element as any).governance,
        allowed_models: aliases,
      };
      await (element as any).loadUsageByModel(true);
      await element.updateComplete;
      return element;
    }

    const spendOf = (element: AgentDetailView, alias: string): string =>
      (
        element.shadowRoot!.querySelector(`[data-model-row="${alias}"]`)
          ?.textContent ?? ''
      )
        .replace(/\s+/g, ' ')
        .trim();

    it('tells unpriced, partial, subscription, real zero and unchecked apart', async () => {
      answerModels([
        row('m/unpriced', {
          ...checked,
          estimated_cost: 0,
          unpriced_request_count: 2,
          subscription_request_count: 0,
        }),
        row('m/partial', {
          ...checked,
          estimated_cost: 0.1,
          unpriced_request_count: 1,
          subscription_request_count: 0,
        }),
        row('m/zero', {
          ...checked,
          estimated_cost: 0,
          zero_priced_request_count: 2,
          subscription_request_count: 0,
        }),
        row('m/covered', {
          ...checked,
          estimated_cost: 0,
          subscription_request_count: 2,
        }),
        row('m/unchecked', { estimated_cost: 0 }),
        row('m/unchecked-amount', { estimated_cost: 0.3 }),
      ]);
      const element = await openModels([
        'm/unpriced',
        'm/partial',
        'm/zero',
        'm/covered',
        'm/unchecked',
        'm/unchecked-amount',
      ]);
      expect(spendOf(element, 'm/unpriced')).to.contain('Unpriced');
      expect(spendOf(element, 'm/unpriced')).to.contain(
        '2 requests with no price'
      );
      expect(spendOf(element, 'm/unpriced')).to.not.contain('$0.00');
      expect(spendOf(element, 'm/partial')).to.contain('≥ $0.10 spent');
      expect(spendOf(element, 'm/partial')).to.contain(
        'leaves out 1 request with no price'
      );
      expect(spendOf(element, 'm/zero')).to.contain('$0.00 spent');
      expect(spendOf(element, 'm/covered')).to.contain(
        'Covered by subscription'
      );
      expect(spendOf(element, 'm/covered')).to.not.contain('$');
      // Coverage the server did not check is neither known unpriced nor free.
      expect(spendOf(element, 'm/unchecked')).to.contain('Spend unknown');
      expect(spendOf(element, 'm/unchecked')).to.not.contain('Unpriced');
      expect(spendOf(element, 'm/unchecked')).to.not.contain('$0.00');
      expect(spendOf(element, 'm/unchecked-amount')).to.contain(
        'price coverage not checked'
      );
      // The configured model without usage has no use, not "$0.00 spent".
      expect(spendOf(element, 'openai/gpt-5')).to.contain('No use');
      expect(spendOf(element, 'openai/gpt-5')).to.not.contain('$0.00 spent');
    });

    it('shows no amount, zero or budget when the server withheld cost', async () => {
      // An older or misbehaving server still sends figures with the mark.
      profile = ['view_agents'];
      answerModels(
        [
          row('openai/gpt-5', { estimated_cost: 4.2 }),
          row('m/zero', {
            ...checked,
            estimated_cost: 0,
            subscription_request_count: 0,
          }),
        ],
        true
      );
      const element = await openModels(['openai/gpt-5', 'm/zero']);
      const text = getDeepText(element).replace(/\s+/g, ' ');
      expect(
        element.shadowRoot!.querySelector('[data-testid="model-cost-withheld"]')
      ).to.exist;
      expect(spendOf(element, 'openai/gpt-5')).to.not.contain('$');
      expect(spendOf(element, 'm/zero')).to.not.contain('$');
      expect(text).to.not.contain('$4.20');
      expect(text).to.not.contain('$0.00 spent');
      expect(text).to.not.contain('No use');
      // The fixture's $25 budget is spend data too.
      expect(spendOf(element, 'openai/gpt-5')).to.not.contain('budget');
    });

    describe('in the classic console', () => {
      const priced = (): Row[] => [
        row('openai/gpt-5', {
          ...checked,
          estimated_cost: 4.2,
          subscription_request_count: 0,
        }),
      ];

      it('hides a positive amount from a profile without view_cost, with no withheld mark', async () => {
        profile = ['view_agents', 'manage_agents'];
        answerModels(priced());
        const element = await openModels(['openai/gpt-5']);
        expect((element as any).usageByModel).to.deep.equal([]);
        expect(spendOf(element, 'openai/gpt-5')).to.not.contain('$');
        expect(getDeepText(element)).to.not.contain('$4.20');
        expect(
          element.shadowRoot!.querySelector(
            '[data-testid="model-cost-withheld"]'
          )
        ).to.exist;
      });

      it('shows spend to a profile with view_cost', async () => {
        profile = ['view_agents', 'view_cost'];
        answerModels(priced());
        const element = await openModels(['openai/gpt-5']);
        expect(spendOf(element, 'openai/gpt-5')).to.contain('$4.20 spent');
        expect(spendOf(element, 'openai/gpt-5')).to.contain('$25.00 budget');
      });

      it('keeps showing spend on a server without roles', async () => {
        profile = null;
        answerModels(priced());
        const element = await openModels(['openai/gpt-5']);
        expect(spendOf(element, 'openai/gpt-5')).to.contain('$4.20 spent');
      });

      it('shows no spend while the profile cannot be read', async () => {
        profile = 'fail';
        answerModels(priced());
        const element = await openModels(['openai/gpt-5']);
        expect(getDeepText(element)).to.not.contain('$4.20');
      });

      it('keeps the budget for a budget manager without view_cost', async () => {
        profile = ['view_agents', 'manage_budgets'];
        answerModels(priced());
        const element = await openModels(['openai/gpt-5']);
        const text = spendOf(element, 'openai/gpt-5');
        expect(text).to.contain('$25.00 budget');
        expect(text).to.not.contain('$4.20');
        expect(text).to.not.contain('spent');
      });

      it('drops a stale reply after the profile lost view_cost', async () => {
        profile = ['view_agents', 'view_cost'];
        answerModels(priced());
        const element = await openModels(['openai/gpt-5']);
        expect(spendOf(element, 'openai/gpt-5')).to.contain('$4.20 spent');
        // The role changes; the next read still carries an old amount.
        profile = ['view_agents'];
        invalidateApiCaches();
        answerModels(priced());
        await (element as any).loadUsageByModel(true);
        await element.updateComplete;
        expect((element as any).usageByModel).to.deep.equal([]);
        expect(getDeepText(element)).to.not.contain('$4.20');
      });

      it('follows a live session in the classic frame over the profile', async () => {
        profile = ['view_agents', 'view_cost'];
        setConsoleSession({
          enabled: false,
          permissions: ['view_agents'],
          cache: new ConsoleReadCache({
            account: 'one',
            scope: 'own',
            person: 'one',
            effectivePerson: 'one',
            accessRevision: '1',
          }),
        });
        try {
          answerModels(priced());
          const element = await openModels(['openai/gpt-5']);
          expect(getDeepText(element)).to.not.contain('$4.20');
        } finally {
          setConsoleSession(null);
        }
      });
    });

    describe('in the new console', () => {
      function session(permissions: string[], revision = '1'): void {
        profile = permissions;
        setConsoleSession({
          enabled: true,
          permissions,
          cache: new ConsoleReadCache({
            account: 'one',
            scope: 'own',
            person: 'one',
            effectivePerson: 'one',
            accessRevision: revision,
          }),
        });
      }
      beforeEach(() => setNewConsoleForTest(true));
      afterEach(() => {
        setConsoleSession(null);
        resetConsolePreferencesForTest();
      });

      it('shows no figure to a reader without view_cost, whatever the reply holds', async () => {
        session(['view_agents', 'manage_account']);
        answerModels([
          row('openai/gpt-5', {
            ...checked,
            estimated_cost: 4.2,
            subscription_request_count: 0,
          }),
          row('m/zero', {
            ...checked,
            estimated_cost: 0,
            subscription_request_count: 0,
          }),
        ]);
        const element = await openModels(['openai/gpt-5', 'm/zero']);
        expect((element as any).usageByModel).to.deep.equal([]);
        expect(spendOf(element, 'openai/gpt-5')).to.not.contain('$');
        expect(spendOf(element, 'm/zero')).to.not.contain('$');
        expect(
          element.shadowRoot!.querySelector(
            '[data-testid="model-cost-withheld"]'
          )
        ).to.exist;
      });

      it('keeps budget management for a budget manager without view_cost', async () => {
        session(['view_agents', 'manage_budgets']);
        answerModels([
          row('openai/gpt-5', {
            ...checked,
            estimated_cost: 4.2,
            subscription_request_count: 0,
          }),
        ]);
        const element = await openModels(['openai/gpt-5']);
        const text = spendOf(element, 'openai/gpt-5');
        expect(text).to.contain('$25.00 budget');
        expect(text).to.not.contain('$4.20');
        expect(text).to.not.contain('spent');
      });

      it('drops a reply that lands after view_cost was lost', async () => {
        session(['view_agents', 'view_cost']);
        let release!: () => void;
        const gate = new Promise<void>((resolve) => (release = resolve));
        answerModels([]);
        const element = await openModels(['openai/gpt-5']);
        answerModels(
          [
            row('openai/gpt-5', {
              ...checked,
              estimated_cost: 4.2,
              subscription_request_count: 0,
            }),
          ],
          false,
          gate
        );
        const pending = (element as any).loadUsageByModel(true);
        // Rights change while the read is in flight.
        const { currentConsoleSession } = await import('../../console-session');
        currentConsoleSession()!.cache.dispose();
        session(['view_agents'], '2');
        release();
        await pending;
        await element.updateComplete;
        expect((element as any).usageByModel).to.deep.equal([]);
        expect(spendOf(element, 'openai/gpt-5')).to.not.contain('$4.20');
        expect(getDeepText(element)).to.not.contain('$4.20');
      });

      it('hides figures already on screen when view_cost is lost', async () => {
        session(['view_agents', 'view_cost']);
        answerModels([
          row('openai/gpt-5', {
            ...checked,
            estimated_cost: 4.2,
            subscription_request_count: 0,
          }),
        ]);
        const element = await openModels(['openai/gpt-5']);
        expect(spendOf(element, 'openai/gpt-5')).to.contain('$4.20 spent');
        const { currentConsoleSession } = await import('../../console-session');
        currentConsoleSession()!.cache.dispose();
        session(['view_agents'], '2');
        await element.updateComplete;
        expect(spendOf(element, 'openai/gpt-5')).to.not.contain('$4.20');
        expect((element as any).usageByModel).to.deep.equal([]);
      });
    });
  });
});

describe('agent scoped rule save settlement', () => {
  afterEach(() => sinon.restore());
  it('settles the editor only after governance persistence and restores rules on error', async () => {
    const el = await fixture<AgentDetailView>(
      html`<agent-detail-view></agent-detail-view>`
    );
    const view = el as any;
    const previous = { read_file: [] };
    view.scopedToolRules = previous;
    const save = sinon
      .stub(view, 'saveGovernance')
      .rejects(new Error('Invalid scoped condition'));
    const resolve = sinon.spy();
    const reject = sinon.spy();
    await view.saveScopedToolRule(
      'read_file',
      null,
      { action: 'deny' },
      { resolve, reject }
    );
    expect(resolve.called).to.equal(false);
    expect(reject.firstCall.args[0]).to.equal('Invalid scoped condition');
    expect(view.scopedToolRules).to.equal(previous);
    save.resolves();
    await view.saveScopedToolRule(
      'read_file',
      null,
      { action: 'deny' },
      { resolve, reject }
    );
    expect(resolve.calledOnce).to.equal(true);
    expect(view.scopedToolRules.read_file).to.have.length(1);
  });
});
