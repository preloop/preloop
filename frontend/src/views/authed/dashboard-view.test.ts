import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { setViewport } from '@web/test-runner-commands';

import '../../components/view-header.ts';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import {
  ATTENTION_SUMMARY_EVENT,
  readAttentionSummary,
} from '../../utils/attention-summary';
import { consoleRouteLoaders } from '../../components/console-route-loaders';
import {
  getUserProfile,
  invalidateApiCaches,
  invalidateUserProfileCache,
} from '../../api';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { resetConfirmDialogForTests } from '../../components/confirm-dialog';
import './dashboard-control-plane-view';
import { fleetHistoryHref } from '../../components/fleet-activity-card';

/** The live feed, inside the Fleet activity card's shadow root. */
function feedOf(element: HTMLElement): HTMLElement | null {
  return (
    element.shadowRoot
      ?.querySelector('fleet-activity-card')
      ?.shadowRoot?.querySelector('activity-feed') ?? null
  );
}
import type { DashboardView } from './dashboard-control-plane-view';

describe('DashboardView', () => {
  let fetchStub: sinon.SinonStub;
  let connectStub: sinon.SinonStub;
  let subscribeStub: sinon.SinonStub;
  let gatewaySummaryResponse: any;
  let runtimeSessionsResponse: any;
  let agentsResponse: any;
  let gatewaySearchResponse: any;
  let auditResponse: any;
  let trackersResponse: any;
  let apiKeysResponse: any;
  let issueCountResponse: any;
  let mcpServersResponse: any;
  let mcpServersFail = false;
  let toolsResponse: any;
  let flowsResponse: any[];
  let flowExecutionsResponse: any[];
  let pendingApprovalRequestsResponse: any[];
  let allApprovalRequestsResponse: any[];
  let aiModelsResponse: any[];
  let aiModelsOverviewResponse: any;
  let usersResponse: any;
  let budgetPoliciesResponse: any[];
  let budgetPoliciesFail = false;
  let budgetPoliciesDenied: boolean;
  /** Set by a test that wants to hold the secondary pass open. */
  let aiModelsGate: Promise<void> | null;
  /** Holds `GET /api/v1/tools` so Next steps and the Tools tab can wait. */
  let toolsGate: Promise<void> | null;
  /** Holds `GET /api/v1/flows` so the Flows tab can paint identity first. */
  let flowsGate: Promise<void> | null;
  /** Holds flow executions so Flows usage can arrive after the list. */
  let executionsGate: Promise<void> | null;
  /** Holds `GET /api/v1/ai-models/overview/usage` so Models usage can wait. */
  let overviewGate: Promise<void> | null;
  /**
   * Holds the Overview's wave-2 breakdown call in flight. Attention also
   * asks for a 30-day copy after first paint.
   */
  let breakdownGate: Promise<void> | null;
  let agentUsageGate: Promise<void> | null;
  let breakdownCalls = 0;
  let flowAnswer: Promise<Response> | null;
  let denyModelBreakdown = false;
  let pulseGate: Promise<void> | null;
  let pulseStatus: number;
  let profileAccount: string;
  /** Holds every gateway summary call, for tests about a range change. */
  let summaryGate: Promise<void> | null;
  let priorSummaryGate: Promise<void> | null;
  /** Holds `GET /api/v1/cost/timeseries`, the Usage card's chart. */
  let seriesGate: Promise<void> | null;
  /** Holds the Audit trail's count call (`limit=1`), not the page of events. */
  let auditCountGate: Promise<void> | null;
  /** Holds the secondary audit pass (exceptions, trackers, tool metrics). */
  let auditSecondaryGate: Promise<void> | null;
  /** null means RBAC is off, so every permission check passes. */
  let mePermissions: string[] | null;
  /** URL prefix -> how many of its next requests answer 500. */
  let failNext: Map<string, number>;
  /** Merged into `GET /api/v1/features`. */
  let extraFeatures: Record<string, boolean>;
  let fleetResponse: any;
  let deliveryReportsResponse: any[];
  /** `is_superuser` on the profile: instance admins get the Map toggle. */
  let meSuperuser: boolean;
  /** `GET /guide/me`; null makes the endpoint answer 404 (older server). */
  let guideResponse: Record<string, any> | null;
  /** Bodies of every `PATCH /guide/me`, in order. */
  let guidePatches: Record<string, any>[];
  /** Holds `GET /guide/me`, for tests about Next steps waiting on it. */
  let guideGate: Promise<void> | null;
  /** `total` of the discovered-agents read the Compliance card makes. */
  let discoveredTotal: number;

  beforeEach(() => {
    aiModelsGate = null;
    toolsGate = null;
    flowsGate = null;
    executionsGate = null;
    overviewGate = null;
    breakdownGate = null;
    agentUsageGate = null;
    breakdownCalls = 0;
    flowAnswer = null;
    denyModelBreakdown = false;
    pulseGate = null;
    pulseStatus = 200;
    profileAccount = 'overview-account';
    summaryGate = null;
    priorSummaryGate = null;
    seriesGate = null;
    auditCountGate = null;
    auditSecondaryGate = null;
    budgetPoliciesDenied = false;
    mePermissions = null;
    failNext = new Map();
    extraFeatures = {};
    fleetResponse = null;
    deliveryReportsResponse = [];
    meSuperuser = false;
    guideResponse = {
      intent: null,
      welcome_dismissed: false,
      next_steps_hidden: false,
      skipped_steps: {},
      legacy_migrated: false,
      delivery_report_enabled: null,
    };
    guidePatches = [];
    guideGate = null;
    discoveredTotal = 0;
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');

    gatewaySummaryResponse = {
      period_start: '2026-03-01T00:00:00Z',
      period_end: '2026-03-31T00:00:00Z',
      total_requests: 22,
      successful_requests: 19,
      failed_requests: 3,
      token_usage: {
        prompt_tokens: 1000,
        completion_tokens: 500,
        total_tokens: 1500,
      },
      estimated_cost: 12.34,
      budget: {
        monthly_limit_usd: 50,
        soft_limit_usd: 40,
        current_spend_usd: 12.34,
        soft_limit_exceeded: false,
        hard_limit_exceeded: false,
      },
      requests_by_day: [],
      usage_by_model: [
        {
          ai_model_id: 'model-1',
          model_alias: 'gpt-5.4',
          provider_name: 'openai',
          request_count: 10,
          token_usage: {
            prompt_tokens: 100,
            completion_tokens: 50,
            total_tokens: 150,
          },
          estimated_cost: 6.5,
        },
      ],
      usage_by_flow: [],
      usage_by_session: [
        {
          runtime_session_id: 'runtime-session-1',
          session_source_type: 'managed_agent',
          session_source_id: 'hermes-runtime-principal',
          agent_id: 'agent-1',
          agent_name: 'Ops Agent',
          title: 'Agent Session',
          flow_execution_id: null,
          flow_id: null,
          flow_name: null,
          session_reference: 'Agent Session',
          model_alias: 'gpt-5.4',
          provider_name: 'openai',
          request_count: 8,
          token_usage: {
            prompt_tokens: 10,
            completion_tokens: 5,
            total_tokens: 15,
          },
          estimated_cost: 4.2,
          last_request_at: '2026-03-07T10:00:00Z',
        },
      ],
      usage_by_agent: [
        {
          agent_id: 'agent-1',
          session_count: 1,
          request_count: 8,
          successful_requests: 8,
          failed_requests: 0,
          token_usage: {
            prompt_tokens: 10,
            completion_tokens: 5,
            total_tokens: 15,
          },
          estimated_cost: 4.2,
          last_request_at: '2026-03-07T10:00:00Z',
        },
      ],
    };

    runtimeSessionsResponse = {
      period_start: '2026-03-01T00:00:00Z',
      period_end: '2026-03-31T00:00:00Z',
      query: null,
      session_source_type: null,
      status: 'all',
      total: 1,
      limit: 12,
      offset: 0,
      items: [
        {
          id: 'runtime-session-1',
          session_source_type: 'managed_agent',
          session_source_id: 'hermes-runtime-principal',
          session_reference: 'Agent Session',
          runtime_principal_type: 'managed_agent',
          runtime_principal_id: 'hermes-runtime-principal',
          runtime_principal_name: 'Ops Agent',
          started_at: '2026-03-07T09:00:00Z',
          last_activity_at: '2026-03-07T10:05:00Z',
          ended_at: null,
          flow_id: null,
          flow_name: null,
          flow_execution_id: null,
          latest_model_alias: 'gpt-5.4',
          latest_provider_name: 'openai',
          total_requests: 8,
          successful_requests: 7,
          failed_requests: 1,
          token_usage: {
            prompt_tokens: 10,
            completion_tokens: 5,
            total_tokens: 15,
          },
          estimated_cost: 4.2,
          last_request_at: '2026-03-07T10:00:00Z',
          activity_status: 'active_now',
        },
      ],
    };

    agentsResponse = {
      query: null,
      session_source_type: null,
      status: 'all',
      total: 1,
      limit: 12,
      offset: 0,
      items: [
        {
          id: 'agent-1',
          runtime_session_id: 'runtime-session-1',
          display_name: 'Ops Agent',
          session_source_type: 'managed_agent',
          session_source_id: 'hermes-runtime-principal',
          session_reference: 'Agent Session',
          enrolled_via: 'runtime_session_token',
          managed_mcp_servers: ['github'],
          last_seen_at: '2026-03-07T10:05:00Z',
          started_at: '2026-03-07T09:00:00Z',
          last_activity_at: '2026-03-07T10:05:00Z',
          ended_at: null,
          total_requests: 8,
          estimated_cost: 4.2,
          latest_model_alias: 'gpt-5.4',
          latest_provider_name: 'openai',
          last_request_at: '2026-03-07T10:00:00Z',
          activity_status: 'active_now',
        },
      ],
    };

    gatewaySearchResponse = {
      period_start: '2026-03-01T00:00:00Z',
      period_end: '2026-03-31T00:00:00Z',
      query: null,
      total: 2,
      limit: 12,
      offset: 0,
      items: [
        {
          api_usage_id: 'usage-1',
          timestamp: '2026-03-07T10:00:00Z',
          status_code: 502,
          outcome: 'error',
          endpoint: '/openai/v1/responses',
          method: 'POST',
          provider_name: 'openai',
          model_alias: 'gpt-5.4',
          flow_id: null,
          flow_name: null,
          flow_execution_id: null,
          runtime_session_id: 'runtime-session-1',
          session_source_type: 'managed_agent',
          session_source_id: 'hermes-runtime-principal',
          session_reference: 'Agent Session',
          runtime_principal_type: 'managed_agent',
          runtime_principal_id: 'hermes-runtime-principal',
          runtime_principal_name: 'Ops Agent',
          auth_subject_type: 'api_key',
          api_key_id: 'api-key-1',
          api_key_name: 'Runtime Session managed_agent:agent-1',
          estimated_cost: 0,
          token_usage: {
            prompt_tokens: 0,
            completion_tokens: 0,
            total_tokens: 0,
          },
          excerpt: '',
          meta_data: {},
        },
      ],
    };

    auditResponse = {
      groups: [
        {
          correlation_id: null,
          outcome: 'failed',
          primary_event: {
            id: 'audit-1',
            action: 'tool_call',
            resource_id: 'run_tests',
            status: 'failed',
            timestamp: '2026-03-07T10:00:00Z',
            details: { runtime_principal_name: 'Example agent' },
          },
          sub_events: [],
        },
      ],
      total: 1,
    };

    trackersResponse = [
      { id: 'tracker-1', name: 'GitHub', type: 'github' },
      { id: 'tracker-2', name: 'Jira', type: 'jira' },
    ];
    apiKeysResponse = [];
    issueCountResponse = { total_issues: 27 };
    mcpServersFail = false;
    mcpServersResponse = [
      {
        id: 'mcp-1',
        name: 'Example MCP Server',
        url: 'http://localhost:8001/mcp',
        status: 'active',
      },
    ];
    toolsResponse = [
      {
        name: 'verify_refund_eligibility',
        source: 'builtin',
        source_id: null,
        source_name: 'builtin',
        schema: {},
        is_enabled: true,
        approval_workflow_id: null,
        has_approval_condition: false,
      },
      {
        name: 'refund_order',
        source: 'mcp',
        source_id: 'mcp-1',
        source_name: 'Example MCP Server',
        schema: {},
        is_enabled: true,
        approval_workflow_id: 'approval-1',
        has_approval_condition: true,
        config_id: 'config-1',
      },
    ];
    flowsResponse = [{ id: 'flow-1', name: 'Refund Assistant' }];
    // Relative, not a fixed date: the Inventory Flows tab counts the runs the
    // page range contains, so a run pinned to a calendar day leaves the range
    // as soon as the clock moves past it.
    flowExecutionsResponse = [
      {
        id: 'execution-1',
        flow_id: 'flow-1',
        flow_name: 'Refund Assistant',
        status: 'FAILED',
        start_time: new Date(Date.now() - 2 * 3600 * 1000).toISOString(),
        end_time: new Date(Date.now() - 2 * 3600 * 1000 + 180000).toISOString(),
        error_message: 'Provider timeout',
      },
    ];
    pendingApprovalRequestsResponse = [
      {
        id: 'approval-1',
        tool_name: 'refund_order',
        status: 'pending',
        requested_at: '2026-03-07T10:01:00Z',
      },
    ];
    allApprovalRequestsResponse = [
      ...pendingApprovalRequestsResponse,
      {
        id: 'approval-2',
        tool_name: 'send_email',
        status: 'approved',
        requested_at: '2026-03-07T09:00:00Z',
        resolved_at: '2026-03-07T09:02:00Z',
      },
      {
        id: 'approval-3',
        tool_name: 'rollback_deployment',
        status: 'declined',
        requested_at: '2026-03-07T08:00:00Z',
        resolved_at: '2026-03-07T08:10:00Z',
      },
    ];
    aiModelsResponse = [
      {
        id: 'model-1',
        name: 'OpenAI GPT-5.4',
        provider_name: 'openai',
        model_identifier: 'gpt-5.4',
      },
    ];
    aiModelsOverviewResponse = {
      period_start: '2026-03-01T00:00:00Z',
      period_end: '2026-03-31T00:00:00Z',
      models: [
        {
          ai_model_id: 'model-1',
          total_requests: 10,
          token_usage: {
            prompt_tokens: 700,
            completion_tokens: 300,
            total_tokens: 1000,
          },
          estimated_cost: 5.5,
        },
      ],
    };
    usersResponse = {
      users: [{ id: 'user-1', is_active: true }],
      total: 1,
      skip: 0,
      limit: 100,
    };
    budgetPoliciesResponse = [
      {
        id: 'budget-global',
        subject_type: 'global',
        subject_id: null,
        model_alias: null,
        period: 'monthly',
        hard_limit_usd: 50,
        soft_limit_usd: 40,
        notify_on_soft: true,
        notify_on_hard: true,
        notification_emails: null,
      },
      {
        id: 'budget-global-daily',
        subject_type: 'global',
        subject_id: null,
        model_alias: null,
        period: 'daily',
        hard_limit_usd: 10,
        soft_limit_usd: 8,
        notify_on_soft: true,
        notify_on_hard: true,
        notification_emails: null,
      },
      {
        id: 'budget-agent',
        subject_type: 'managed_agent',
        subject_id: 'agent-1',
        model_alias: null,
        period: 'monthly',
        hard_limit_usd: 25,
        soft_limit_usd: 20,
        current_spend_usd: 4.2,
        notify_on_soft: true,
        notify_on_hard: true,
        notification_emails: null,
      },
    ];

    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const json = (data: unknown) =>
          new Response(JSON.stringify(data), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });

        for (const [prefix, left] of failNext) {
          if (left > 0 && url.startsWith(prefix)) {
            failNext.set(prefix, left - 1);
            return new Response('', { status: 500 });
          }
        }

        if (url.startsWith('/api/v1/account/gateway-usage/summary')) {
          if (summaryGate) {
            await summaryGate;
          }
          if (
            priorSummaryGate &&
            new URL(url, location.href).searchParams.has('end_date')
          ) {
            await priorSummaryGate;
          }
          if (url.includes('breakdown=agents') && agentUsageGate) {
            await agentUsageGate;
          }
          if (url.includes('include_breakdown=true')) {
            breakdownCalls += 1;
            if (flowAnswer && url.includes('breakdown=flows'))
              return flowAnswer;
            if (denyModelBreakdown && url.includes('breakdown=models'))
              return new Response('', { status: 403 });
            if (breakdownGate) {
              await breakdownGate;
            }
          }
          if (url.includes('runtime_principal_id=hermes-runtime-principal')) {
            return json({
              ...gatewaySummaryResponse,
              estimated_cost: 4.2,
              budget: {
                ...gatewaySummaryResponse.budget,
                current_spend_usd: 4.2,
              },
            });
          }
          return json(gatewaySummaryResponse);
        }

        if (url.startsWith('/api/v1/cost/timeseries')) {
          if (seriesGate) {
            await seriesGate;
          }
          const params = new URL(url, 'http://x').searchParams;
          return json({
            period_start: params.get('start_date'),
            period_end: params.get('end_date'),
            granularity: params.get('granularity'),
            buckets: [],
          });
        }

        if (url.startsWith('/api/v1/runtime-sessions')) {
          return json(runtimeSessionsResponse);
        }

        if (url.startsWith('/api/v1/agents/discovery-candidates')) {
          return json({ items: [], total: discoveredTotal, truncated: false });
        }

        if (url.startsWith('/api/v1/agents')) {
          return json(agentsResponse);
        }

        if (url.startsWith('/api/v1/account/gateway-usage/search')) {
          return json(gatewaySearchResponse);
        }

        if (url.startsWith('/api/v1/audit-logs/overview')) {
          if (auditCountGate) {
            await auditCountGate;
          }
          return json({
            events_total: auditResponse.total,
            events_total_capped: auditResponse.total_capped === true,
            tool_calls_total: auditResponse.total,
            tool_calls_failed: 0,
            exceptions: auditResponse,
          });
        }

        if (url.startsWith('/api/v1/overview/pulse')) {
          if (pulseGate) await pulseGate;
          if (pulseStatus !== 200)
            return new Response('{}', { status: pulseStatus });
          const query = new URL(url, 'http://x').searchParams;
          return json({
            since: query.get('start_date'),
            until: query.get('end_date'),
            granularity: query.get('granularity'),
            buckets: [query.get('start_date')],
            activity: {
              activity: [3],
              errors: [1],
              work: [1],
              activity_total: 3,
              errors_total: 1,
              work_total: 1,
            },
            delivery: {
              total: 0,
              pull_requests: 0,
              merge_requests: 0,
              issues: 0,
              artifacts: 0,
              buckets: [0],
              items: [],
              truncated: false,
              prior: null,
            },
            governance: { policy_blocks: 0, redactions: 0 },
          });
        }

        if (url.startsWith('/api/v1/audit-logs/grouped')) {
          if (/[?&]limit=1(&|$)/.test(url) && auditCountGate) {
            await auditCountGate;
          }
          return json(auditResponse);
        }

        if (url.startsWith('/api/v1/trackers')) {
          if (auditSecondaryGate) {
            await auditSecondaryGate;
          }
          return json(trackersResponse);
        }

        if (url === '/api/v1/auth/api-keys') {
          return json(apiKeysResponse);
        }

        if (url === '/api/v1/auth/api-keys/count') {
          return json({ active: 3 });
        }

        if (url.startsWith('/api/v1/attention/extension-items')) {
          return json(
            deliveryReportsResponse.map((report) => ({
              id: report.id,
              source: 'core:delivery_report',
              title: 'Delivery report needs you',
              detail: '1 pending proposal',
              href: `/console/delivery-reports/${report.id}#needs-you`,
              severity: 'action',
              opened_at: report.started_at,
              delivery_report: report,
            }))
          );
        }

        if (url === '/api/v1/auth/users/me') {
          return json({
            id: 'overview-user',
            account_id: profileAccount,
            username: 'tester',
            email: 'tester@example.com',
            email_verified: true,
            is_superuser: meSuperuser,
            is_account_owner: true,
            permissions: mePermissions,
          });
        }

        if (url === '/api/v1/issue-count') {
          return json(issueCountResponse);
        }

        if (url.startsWith('/api/v1/mcp-servers')) {
          if (mcpServersFail) return new Response('{}', { status: 500 });
          return json(mcpServersResponse);
        }

        if (url.startsWith('/api/v1/tools')) {
          if (toolsGate) await toolsGate;
          return json(toolsResponse);
        }

        if (url === '/api/v1/runners') return json([]);

        if (url.startsWith('/api/v1/flows/executions')) {
          if (executionsGate) await executionsGate;
          return json(flowExecutionsResponse);
        }

        if (url.startsWith('/api/v1/flows')) {
          if (flowsGate) await flowsGate;
          return json(flowsResponse);
        }

        if (url.startsWith('/api/v1/approval-requests')) {
          return json(
            url.includes('status=pending')
              ? pendingApprovalRequestsResponse
              : allApprovalRequestsResponse
          );
        }

        if (url.startsWith('/api/v1/ai-models/overview/usage')) {
          if (overviewGate) await overviewGate;
          return json(aiModelsOverviewResponse);
        }

        if (url === '/api/v1/ai-models') {
          if (aiModelsGate) await aiModelsGate;
          return json(aiModelsResponse);
        }

        if (url === '/api/v1/users?skip=0&limit=100') {
          return json(usersResponse);
        }

        if (url.startsWith('/api/v1/budget/policies')) {
          if (budgetPoliciesDenied) return new Response('{}', { status: 403 });
          if (budgetPoliciesFail) {
            return new Response('{}', { status: 500 });
          }
          return json(budgetPoliciesResponse);
        }

        if (url === '/api/v1/guide/me') {
          if (guideResponse === null) {
            return new Response('{"detail":"Not Found"}', { status: 404 });
          }
          if (init?.method !== 'PATCH' && guideGate) await guideGate;
          if (init?.method === 'PATCH') {
            const body = JSON.parse(String(init.body));
            guidePatches.push(body);
            const { welcome_dismissed, legacy_migrated, ...rest } = body;
            guideResponse = { ...guideResponse, ...rest };
            if (welcome_dismissed !== undefined) {
              guideResponse.welcome_dismissed = welcome_dismissed;
            }
            if (legacy_migrated !== undefined) {
              guideResponse.legacy_migrated = legacy_migrated;
            }
          }
          return json(guideResponse);
        }

        if (url === '/api/v1/features') {
          return json({ features: { billing: true, ...extraFeatures } });
        }

        if (url.startsWith('/api/v1/fleet/device-fleet') && fleetResponse) {
          return json(fleetResponse);
        }

        return json({ detail: `Unhandled ${url}` });
      });

    connectStub = sinon.stub(unifiedWebSocketManager, 'connect').resolves();
    subscribeStub = sinon
      .stub(unifiedWebSocketManager, 'subscribe')
      .callsFake(() => () => undefined);
  });

  afterEach(() => {
    const url = new URL(window.location.href);
    url.searchParams.delete('onboard');
    history.replaceState(history.state, '', url);
    setConsoleSession(null);
    fetchStub.restore();
    connectStub.restore();
    subscribeStub.restore();
    localStorage.clear();
    sessionStorage.clear();
    resetConfirmDialogForTests();
  });

  async function mountDashboard(): Promise<DashboardView> {
    return fixture(html`<dashboard-view></dashboard-view>`);
  }

  /** The `<next-steps-card>`, or null when the card is not in the DOM. */
  function nextStepsOf(element: DashboardView): any {
    return element.shadowRoot?.querySelector('next-steps-card') ?? null;
  }

  /**
   * Whether the card is in the DOM. Assert on this, not on the element: a
   * failing `expect(element).to.not.exist` makes the runner serialise the
   * whole component into the report and the run never finishes.
   */
  function hasNextSteps(element: DashboardView): boolean {
    return nextStepsOf(element) !== null;
  }

  /** The step ids the card shows, top to bottom. */
  function stepIdsOf(element: DashboardView): string[] {
    const card = nextStepsOf(element);
    return card
      ? [...card.shadowRoot.querySelectorAll('.next-step')].map(
          (row: HTMLElement) => row.dataset.step!
        )
      : [];
  }

  /** Wait until every input Next steps is decided on has answered. */
  async function settleNextSteps(element: DashboardView): Promise<void> {
    await waitUntil(() => {
      const inputs = element['guideInputs'];
      return (
        element['nextStepsInputsResolved'] &&
        element['guideResolved'] &&
        inputs.discoveredNotOnboarded !== null &&
        inputs.unapprovedExtensions !== null &&
        inputs.outsideRequiredRunner !== null
      );
    }, 'Next steps inputs never resolved');
    await element.updateComplete;
    await nextStepsOf(element)?.updateComplete;
  }

  /** Answer the open confirm dialog: true confirms, false cancels. */
  async function answerConfirm(confirm: boolean): Promise<string> {
    await waitUntil(
      () => document.querySelector('confirm-dialog')?.shadowRoot?.textContent,
      'no confirm dialog'
    );
    const dialog = document.querySelector('confirm-dialog') as any;
    await dialog.updateComplete;
    const text = dialog.shadowRoot.textContent.replace(/\s+/g, ' ');
    dialog.shadowRoot
      .querySelector(
        confirm
          ? '[data-testid="confirm-dialog-confirm"]'
          : 'sl-button[slot="footer"]:not([data-testid])'
      )
      .click();
    return text;
  }

  it('renders the merged overview dashboard with legacy and control-plane cards', async () => {
    const element = await mountDashboard();
    await waitUntil(
      () =>
        !element['loading'] &&
        !element['fetchingAudit'] &&
        !element['fetchingMCPAndTools'] &&
        element['attentionInputs'] != null,
      'dashboard did not finish loading'
    );
    await element.updateComplete;

    const header = element.shadowRoot?.querySelector('view-header');
    expect(header?.getAttribute('headerText')).to.equal('Overview');
    // Both boxes own their shadow roots, so the page holds the elements and
    // their own tests hold their contents.
    expect(element.shadowRoot?.querySelector('inventory-card')).to.exist;
    expect(element.shadowRoot?.querySelector('fleet-activity-card')).to.exist;
    expect(feedOf(element)).to.exist;
    expect(element.shadowRoot?.querySelector('delivery-card')).to.exist;
    expect(element.shadowRoot?.querySelector('compliance-card')).to.exist;
    expect(element.shadowRoot?.textContent).to.contain('need attention');
  });

  it('counts API keys without reading the key list (#1694)', async () => {
    const element = await mountDashboard();
    await waitUntil(
      () => !element['fetchingMCPAndTools'] && element['apiKeysCount'] !== null,
      'API key count never loaded'
    );

    expect(element['apiKeysCount']).to.equal(3);
    const urls = fetchStub.getCalls().map((call) => String(call.args[0]));
    expect(urls).to.include('/api/v1/auth/api-keys/count');
    expect(urls).not.to.include('/api/v1/auth/api-keys');
  });

  it('paints Fleet activity and Delivery while the fold is still loading', async () => {
    // The pulse used to start in the deferred wave, after every fold read
    // had answered; the cards waited on the slowest of them.
    let releaseSummary = () => {};
    summaryGate = new Promise<void>((resolve) => {
      releaseSummary = resolve;
    });
    try {
      const element = await mountDashboard();
      const card = () =>
        element.shadowRoot!.querySelector('fleet-activity-card') as
          (HTMLElement & { pulse: unknown }) | null;
      await waitUntil(
        () => card()?.pulse != null,
        'the pulse waited for the fold'
      );
      expect(element['loading'], 'the fold is still held').to.equal(true);
      const pulses = fetchStub
        .getCalls()
        .map((call) => String(call.args[0]))
        .filter((url) => url.startsWith('/api/v1/overview/pulse'));
      expect(pulses, 'one pulse request for the window').to.have.length(1);
      // The same previous window the Usage card compares with.
      const query = new URL(pulses[0], 'http://x').searchParams;
      const prior = element['getPriorGatewayWindow']();
      expect(query.get('prior_start_date')).to.equal(prior.startDate);
      expect(query.get('prior_end_date')).to.equal(prior.endDate);
    } finally {
      releaseSummary();
    }
  });

  it('cancels the pulse on a range change and on leaving Overview', async () => {
    let release!: () => void;
    pulseGate = new Promise<void>((resolve) => (release = resolve));
    try {
      const element = await mountDashboard();
      const pulses = () =>
        fetchStub
          .getCalls()
          .filter((call) =>
            String(call.args[0]).startsWith('/api/v1/overview/pulse')
          );
      await waitUntil(() => pulses().length === 1);
      const signal = () => pulses().at(-1)!.args[1].signal as AbortSignal;
      const first = signal();
      const range = element['gatewayTimeRange'];
      void element['loadPulse'](range);
      expect(first.aborted).to.equal(false);
      void element['loadPulse'](range === 'last-7' ? 'last-30' : 'last-7');
      await waitUntil(() => pulses().length === 2);
      expect(first.aborted).to.equal(true);
      const second = signal();
      expect(second.aborted).to.equal(false);
      element.remove();
      expect(second.aborted).to.equal(true);
    } finally {
      release();
    }
  });

  it('reads the pulse again after a quick switch away and back', async () => {
    // A then B then A, with B still in flight: the figures for A must come
    // back, not stay cleared under A's label until the reuse window ends.
    const element = await mountDashboard();
    await waitUntil(() => element['pulse'] != null, 'the pulse never landed');
    const first = element['gatewayTimeRange'];
    const other = first === 'last-7' ? 'last-30' : 'last-7';
    element['gatewayTimeRange'] = other;
    void element['loadPulse'](other);
    element['gatewayTimeRange'] = first;
    await element['loadPulse'](first);
    await waitUntil(
      () => element['currentPulse'] != null,
      'the pulse stayed null after switching back'
    );
  });

  it('opens failures and denials in Audit from the Errors filter', async () => {
    const element = await mountDashboard();
    await waitUntil(
      () => feedOf(element) != null,
      'fleet activity did not render'
    );
    const card = element.shadowRoot!.querySelector(
      'fleet-activity-card'
    ) as HTMLElement & {
      filter: string;
      pulse: unknown;
      updateComplete: Promise<unknown>;
    };
    await waitUntil(() => card.pulse != null, 'the pulse never landed');
    card.filter = 'errors';
    await card.updateComplete;
    expect((feedOf(element) as any).filter).to.equal('errors');
    const link = card.shadowRoot!.querySelector(
      '[data-testid="fleet-history"]'
    ) as HTMLAnchorElement;
    const url = new URL(link.getAttribute('href')!, 'http://x');
    expect(url.pathname).to.equal('/console/audit');
    expect(url.searchParams.getAll('event_type')).to.deep.equal(['tool_call']);
    expect(url.searchParams.getAll('outcome')).to.include('failed');
    expect(url.searchParams.get('outcome_match')).to.equal('any');
    // The card's own window, to the instant.
    const pulse = (
      card as unknown as { pulse: { since: string; until: string } }
    ).pulse;
    expect(url.searchParams.get('since')).to.equal(pulse.since);
    expect(url.searchParams.get('until')).to.equal(pulse.until);
    expect(fleetHistoryHref('all', null)).to.equal(
      '/console/audit?event_type=tool_call'
    );
  });

  it('publishes the attention counts when the inputs land, not while rendering', async () => {
    const element = await mountDashboard();
    await waitUntil(
      () => element['attentionInputs'] != null,
      'attention inputs never loaded'
    );
    await element.updateComplete;

    const published = readAttentionSummary();
    expect(published, 'counts published for the header bell').to.not.equal(
      null
    );
    expect(published!.total).to.be.greaterThan(0);

    // Deriving the items is a pure read. It used to dispatch from the getter,
    // which the template calls, so a render published an event.
    let events = 0;
    const onSummary = () => {
      events += 1;
    };
    window.addEventListener(ATTENTION_SUMMARY_EVENT, onSummary);
    element['attentionMemo'] = null;
    void element['attentionItems'];
    window.removeEventListener(ATTENTION_SUMMARY_EVENT, onSummary);
    expect(events).to.equal(0);
  });

  it('subscribes to realtime topics and fetches dashboard data', async () => {
    const element = await mountDashboard();
    await waitUntil(
      () =>
        !element['loading'] &&
        !element['fetchingAgents'] &&
        !element['fetchingBudget'] &&
        !element['fetchingAudit'] &&
        !element['fetchingMCPAndTools'] &&
        element['attentionInputs'] != null,
      'dashboard did not finish loading'
    );

    expect(connectStub).to.have.been.calledOnce;
    // Six for the page's own topic refreshers (audit and the authenticated
    // signal no longer cost a request), seven for the Activity feed's topics.
    expect(subscribeStub.callCount).to.equal(13);

    const urls = fetchStub.getCalls().map((call) => String(call.args[0]));
    expect(
      urls.some((url) =>
        url.startsWith('/api/v1/account/gateway-usage/summary')
      )
    ).to.be.true;
    // Three for the cards (summary and two independent breakdowns), one for the prior
    // window behind the Usage delta, and one rolling 30-day breakdown for
    // attention (a calendar month is not those 30 days).
    expect(
      urls.filter((url) =>
        url.startsWith('/api/v1/account/gateway-usage/summary')
      ).length
    ).to.equal(5);
    expect(urls.some((url) => url.includes('include_breakdown=false'))).to.be
      .true;
    expect(
      urls.filter((url) => url.includes('include_breakdown=true')).length
    ).to.equal(3);
    // One list of agents for the whole load: the attention rules are handed
    // the list the fold already fetched. The other two are the Compliance
    // card's reads, the same routes Settings > Compliance and Agents use.
    expect(
      urls.filter((url) => url.startsWith('/api/v1/agents')).sort(),
      'agents reads'
    ).to.deep.equal([
      '/api/v1/agents/discovery-candidates?status=new',
      '/api/v1/agents/discovery-extensions/state-counts',
      '/api/v1/agents?status=all&limit=100',
    ]);
    expect(urls.some((url) => url === '/api/v1/auth/api-usage')).to.be.false;
    // One people list for the page and the activity feed: the feed waits for
    // the page's list instead of racing it with its own (#1590).
    expect(
      urls.filter((url) => url.startsWith('/api/v1/users')).length
    ).to.equal(1);
    // The page's audit figures and exceptions are one request (#1590); the
    // grouped timeline is the activity feed's own.
    expect(
      urls.filter((url) => url.startsWith('/api/v1/audit-logs/overview')).length
    ).to.equal(1);
    expect(
      urls.filter(
        (url) =>
          url.startsWith('/api/v1/audit-logs/grouped') &&
          (url.includes('outcome=') || /[?&]limit=1(&|$)/.test(url))
      )
    ).to.deep.equal([]);
    expect(urls).to.include('/api/v1/trackers');
    expect(urls).to.include('/api/v1/mcp-servers');
    expect(urls).to.include('/api/v1/tools/summary');
    expect(urls).to.include('/api/v1/flows/summary');
    // Raised from 10 in wave 6: the Inventory Flows tab counts runs and
    // failures per flow across the range, not the last five runs.
    expect(urls).to.include('/api/v1/flows/executions?part=page&limit=100');
    expect(urls.some((url) => url.startsWith('/api/v1/approval-requests'))).to
      .be.true;

    const updatedAt = element.shadowRoot?.querySelector('.updated-at');
    expect(updatedAt?.textContent || '').to.match(/Updated (just now|\d)/);
    expect(updatedAt?.textContent || '').to.not.contain('Never');
    expect(updatedAt?.textContent || '').to.not.contain('Loading');
  });

  it('hides exception cards when there is nothing actionable to show', async () => {
    gatewaySearchResponse = {
      ...gatewaySearchResponse,
      items: [],
    };
    auditResponse = {
      groups: [],
      total: 0,
    };

    const element = await mountDashboard();
    await waitUntil(
      () =>
        !element['loading'] &&
        !element['fetchingAudit'] &&
        !element['fetchingMCPAndTools'],
      'dashboard did not finish loading'
    );
    await element.updateComplete;

    const content = element.shadowRoot?.textContent || '';
    expect(content).to.not.contain('Gateway failures needing attention');
    expect(content).to.not.contain('Failures and denials');
  });

  it('shows usage first with the global budgets under it', async () => {
    const element = await mountDashboard();
    await waitUntil(
      () =>
        !element['loading'] &&
        !element['fetchingAgents'] &&
        !element['fetchingBudget'] &&
        !element['fetchingAudit'] &&
        !element['fetchingMCPAndTools'],
      'dashboard did not finish loading'
    );
    await element.updateComplete;

    expect(element.shadowRoot?.querySelector('budget-health-card')).to.not
      .exist;

    const usageCard = element.shadowRoot?.querySelector('usage-card');
    expect(usageCard).to.exist;
    await usageCard?.updateComplete;
    const usageContent = usageCard?.shadowRoot?.textContent || '';

    // Tokens lead, dollars are one toggle away.
    expect(usageContent).to.contain('1.5K');
    // A fresh browser opens the card on This month (#1610).
    expect(usageContent).to.contain('tokens · this month');
    // The split lives in the figures element: input and output separately.
    const figures = usageCard?.shadowRoot?.querySelector('token-figures') as
      (HTMLElement & { updateComplete: Promise<unknown> }) | null;
    expect(figures).to.exist;
    await figures!.updateComplete;
    const figuresText = (figures!.shadowRoot?.textContent || '').replace(
      /\s+/g,
      ' '
    );
    expect(figuresText).to.contain('1K in');
    expect(figuresText).to.contain('500 out');

    // Global policies only, ordered daily then monthly; the agent policy is
    // summarised on one line.
    expect(usageContent).to.contain('Daily budget');
    expect(usageContent).to.contain('Monthly budget');
    expect(usageContent).to.contain('$50.00');
    expect(usageContent).to.contain('+ 1 more limit (agents)');
    expect(usageContent).to.contain('Configure limits');
  });

  it('offers to set a budget when none is configured', async () => {
    gatewaySummaryResponse = {
      ...gatewaySummaryResponse,
      total_requests: 0,
      successful_requests: 0,
      failed_requests: 0,
      estimated_cost: 0,
      token_usage: {
        prompt_tokens: 0,
        completion_tokens: 0,
        total_tokens: 0,
      },
      budget: {
        monthly_limit_usd: null,
        soft_limit_usd: null,
        current_spend_usd: 0,
        soft_limit_exceeded: false,
        hard_limit_exceeded: false,
      },
      usage_by_model: [],
      usage_by_session: [],
    };
    budgetPoliciesResponse = [];

    const element = await mountDashboard();
    await waitUntil(
      () =>
        !element['loading'] &&
        !element['fetchingAgents'] &&
        !element['fetchingBudget'] &&
        !element['fetchingAudit'] &&
        !element['fetchingMCPAndTools'],
      'dashboard did not finish loading'
    );
    await element.updateComplete;

    const usageCard = element.shadowRoot?.querySelector('usage-card');
    await usageCard?.updateComplete;
    const usageContent = usageCard?.shadowRoot?.textContent || '';
    expect(usageContent).to.contain('No budget set.');
    expect(usageContent).to.contain('Configure limits');
    expect(usageContent).to.contain('Cost details');
  });

  /** A usage summary whose only oddity is a model that costs nothing. */
  const zeroPricedSummary = (): any => ({
    total_requests: 12,
    successful_requests: 12,
    failed_requests: 0,
    token_usage: { prompt_tokens: 4, completion_tokens: 4, total_tokens: 40 },
    estimated_cost: 0,
    unpriced_requests: 0,
    requests_by_day: [],
    price_catalog: { fetched_at: new Date().toISOString(), model_count: 120 },
    usage_by_model: [
      {
        ai_model_id: 'model-2',
        model_alias: 'local/qwen-3-coder',
        provider_name: 'ollama',
        request_count: 12,
        token_usage: {
          prompt_tokens: 4,
          completion_tokens: 4,
          total_tokens: 40,
        },
        estimated_cost: 0,
        unpriced_request_count: 0,
        zero_priced_request_count: 12,
        last_request_at: new Date(Date.now() - 60_000).toISOString(),
      },
    ],
    usage_by_flow: [],
    usage_by_session: [],
  });

  it('warms only the inbox module after sustained intent on a visible, unrestricted connection', async () => {
    const element = await mountDashboard();
    await waitUntil(() => element['attentionInputs'] != null);
    const link = element.shadowRoot!.querySelector<HTMLAnchorElement>(
      '.attention-strip-all'
    )!;
    const loader = sinon.stub(consoleRouteLoaders, 'attention-view').resolves();
    const clock = sinon.useFakeTimers();
    const visibility = sinon.stub(document, 'visibilityState');
    const connection = { saveData: false };
    Object.defineProperty(navigator, 'connection', {
      configurable: true,
      value: connection,
    });
    const enter = (pointerType = 'mouse'): void => {
      link.dispatchEvent(new PointerEvent('pointerenter', { pointerType }));
    };
    try {
      visibility.get(() => 'visible');
      enter('touch');
      clock.tick(200);
      enter();
      link.dispatchEvent(new PointerEvent('pointerleave'));
      clock.tick(200);
      connection.saveData = true;
      enter();
      clock.tick(200);
      connection.saveData = false;
      enter();
      visibility.get(() => 'hidden');
      clock.tick(200);
      expect(loader.called).to.be.false;
      visibility.get(() => 'visible');
      const calls = fetchStub.callCount;
      enter();
      clock.tick(200);
      expect(loader.calledOnce).to.be.true;
      expect(fetchStub.callCount).to.equal(calls);
    } finally {
      Reflect.deleteProperty(navigator, 'connection');
      visibility.restore();
      clock.restore();
      loader.restore();
    }
  });

  it('surfaces pending approvals in the attention strip', async () => {
    const element = await mountDashboard();
    await waitUntil(
      () =>
        !element['loading'] &&
        !element['fetchingApprovals'] &&
        !element['fetchingAudit'] &&
        !element['fetchingMCPAndTools'] &&
        element['attentionInputs'] != null,
      'dashboard did not finish loading'
    );
    await element.updateComplete;

    const strip = element.shadowRoot?.querySelector('.attention-strip');
    expect(
      element.shadowRoot!.querySelectorAll('a[href="/console/attention"]')
    ).to.have.length(1);
    expect(
      strip?.querySelector('.attention-strip-all')?.getAttribute('aria-label')
    ).to.contain('attention');
    expect(strip, 'the attention strip').to.exist;
    expect(strip?.textContent).to.contain('need attention');
    expect(
      strip?.querySelector('a.attention-strip-all')?.getAttribute('href')
    ).to.equal('/console/attention');
    expect(element.shadowRoot?.textContent || '').to.not.contain(
      'Pending approvals'
    );
  });

  it('shows one complete issue with both context and a direct action', async () => {
    const element = await mountDashboard();
    await waitUntil(
      () =>
        !element['loading'] &&
        !element['fetchingApprovals'] &&
        !element['fetchingAudit'] &&
        !element['fetchingMCPAndTools'] &&
        element['attentionInputs'] != null,
      'dashboard did not finish loading'
    );
    await element.updateComplete;
    const chip = element.shadowRoot!.querySelector(
      '.attention-strip a.attention-chip-link'
    ) as HTMLAnchorElement;
    const first = element['attentionItems'][0];
    const strip = chip.closest('.attention-strip')!;
    expect(strip.querySelectorAll('.attention-chip-link')).to.have.length(1);
    expect(chip.textContent!.trim()).to.equal(first.title);
    expect(strip.textContent).to.contain(first.detail);
    expect(
      strip.querySelector('.attention-action')!.getAttribute('href')
    ).to.equal(first.action?.href || first.href);
  });

  it('opens budget limits directly from a budget attention item', async () => {
    const element = await mountDashboard();
    await waitUntil(
      () => !element['loading'] && element['attentionInputs'] != null
    );
    element['attentionInputs'] = {
      budgetPolicies: [
        {
          id: 'budget-1',
          subject_type: 'global',
          period: 'monthly',
          hard_limit_usd: 100,
          current_spend_usd: 110,
        },
      ],
    } as any;
    await element.updateComplete;
    const root = element.shadowRoot!;
    const action = root.querySelector<HTMLButtonElement>(
      'button.attention-action'
    )!;
    expect(action.textContent).to.contain('Configure limits');
    expect(root.querySelector('budget-limits-dialog[open]')).to.equal(null);
    action.click();
    await element.updateComplete;
    expect(root.querySelector('budget-limits-dialog[open]')).to.exist;
  });

  it('points each strip chip at its own row on the attention page', async () => {
    const element = await mountDashboard();
    await waitUntil(
      () =>
        !element['loading'] &&
        !element['fetchingApprovals'] &&
        !element['fetchingAudit'] &&
        !element['fetchingMCPAndTools'] &&
        element['attentionInputs'] != null,
      'dashboard did not finish loading'
    );
    await element.updateComplete;

    const strip = element.shadowRoot?.querySelector(
      '.attention-strip'
    ) as HTMLElement;
    const chips = Array.from(
      strip.querySelectorAll('a.attention-chip-link')
    ) as HTMLAnchorElement[];
    expect(chips.length).to.be.greaterThan(0);
    // A chip used to open the entity itself, which lost the context that
    // explained why it was on the list. It now lands on the row.
    for (const chip of chips) {
      expect(chip.getAttribute('href')).to.match(/^\/console\/attention#item-/);
    }
    const first = element['attentionItems'][0];
    expect(chips[0].getAttribute('href')).to.equal(
      `/console/attention#item-${encodeURIComponent(first.id)}`
    );
  });

  // Wave 8: a model priced at $0 is a question. It never takes a slot from
  // something that is actually wrong.
  it('keeps zero-priced models out of the strip while warnings are open', async () => {
    const element = await mountDashboard();
    await waitUntil(
      () =>
        !element['loading'] &&
        !element['fetchingApprovals'] &&
        !element['fetchingAudit'] &&
        !element['fetchingMCPAndTools'] &&
        element['attentionInputs'] != null,
      'dashboard did not finish loading'
    );
    element['attentionInputs'] = {
      approvals: [
        {
          id: 'approval-1',
          tool_name: 'refund_order',
          status: 'pending',
          requested_at: new Date(Date.now() - 60_000).toISOString(),
        },
      ],
      usageSummary: zeroPricedSummary(),
    } as any;
    await element.updateComplete;

    const strip = element.shadowRoot?.querySelector(
      '.attention-strip'
    ) as HTMLElement;
    expect(strip.classList.contains('low-only')).to.be.false;
    expect(strip.textContent).to.contain('need attention');
    expect(strip.textContent).to.not.contain('with $0 requests');
    // The count is what the strip shows, not what the page derived.
    expect(strip.textContent!.replace(/\s+/g, ' ')).to.contain(
      '1 need attention'
    );
  });

  it('shows a zero-priced model on its own, without the amber tone', async () => {
    const element = await mountDashboard();
    await waitUntil(
      () =>
        !element['loading'] &&
        !element['fetchingApprovals'] &&
        !element['fetchingAudit'] &&
        !element['fetchingMCPAndTools'] &&
        element['attentionInputs'] != null,
      'dashboard did not finish loading'
    );
    element['attentionInputs'] = {
      usageSummary: zeroPricedSummary(),
    } as any;
    await element.updateComplete;

    const strip = element.shadowRoot?.querySelector(
      '.attention-strip'
    ) as HTMLElement;
    expect(
      element.shadowRoot!.querySelectorAll('a[href="/console/attention"]')
    ).to.have.length(1);
    expect(
      strip?.querySelector('.attention-strip-all')?.getAttribute('aria-label')
    ).to.contain('attention');
    expect(strip, 'the attention strip').to.exist;
    expect(strip.classList.contains('low-only')).to.be.true;
    expect(strip.textContent).to.contain('worth a look');
    expect(strip.textContent).to.contain('1 model with $0 requests');
    expect(strip.querySelector('.attention-action')?.textContent).to.contain(
      'Review prices'
    );
  });

  it('hides the attention strip when nothing needs attention', async () => {
    const element = await mountDashboard();
    await waitUntil(
      () =>
        !element['loading'] &&
        !element['fetchingApprovals'] &&
        !element['fetchingAudit'] &&
        !element['fetchingMCPAndTools'] &&
        element['attentionInputs'] != null,
      'dashboard did not finish loading'
    );
    // A quiet account: the same shape the loader returns, with nothing in it.
    element['attentionInputs'] = {};
    await element.updateComplete;

    expect(
      element['attentionItems'].length,
      'nothing needs attention'
    ).to.equal(0);
    expect(element.shadowRoot?.querySelector('.attention-strip')).to.not.exist;
    const links = element.shadowRoot!.querySelectorAll(
      'a[href="/console/attention"]'
    );
    expect(links).to.have.length(1);
    expect(links[0].textContent?.trim()).to.equal('Attention');
    // Wave 6: at zero the page is simply quiet. There is no counter left to
    // state the fact, and the strip is the only thing that ever did.
    expect(element.shadowRoot?.textContent).to.not.contain('need attention');
  });

  it('shows Updated beside the page title, and Manage keys in the gateway header', async () => {
    const element = await mountDashboard();
    await waitUntil(() => !element['loading'], 'dashboard did not load');
    await element.updateComplete;

    const updated = element.shadowRoot?.querySelector(
      'view-header .updated-at'
    );
    expect(updated, 'the page-level updated line renders').to.exist;
    expect(updated?.closest('[slot]')?.getAttribute('slot')).to.equal('meta');
    expect(updated?.textContent).to.contain('Updated');

    const manageKeys = element.shadowRoot?.querySelector(
      'a.header-action-link[href="/console/settings/api-keys"]'
    );
    expect(manageKeys?.textContent?.trim()).to.equal('Manage keys');
  });

  describe('wave 2 Overview', () => {
    async function mountLoaded(): Promise<DashboardView> {
      const element = await mountDashboard();
      await waitUntil(
        () =>
          !element['loading'] &&
          !element['fetchingAgents'] &&
          !element['fetchingBudget'] &&
          !element['fetchingAudit'] &&
          !element['fetchingMCPAndTools'] &&
          // Onboarding prompts wait for the flows and their runs too, so a
          // test about one is only meaningful once those have answered.
          element['onboardingResolved'],
        'dashboard did not finish loading'
      );
      await element.updateComplete;
      return element;
    }

    it('draws both plane rows before the numbers arrive, with no status and no prompt', async () => {
      let releaseSummary = () => {};
      summaryGate = new Promise<void>((resolve) => {
        releaseSummary = resolve;
      });

      const element = await mountDashboard();
      await element.updateComplete;

      const rows = element.shadowRoot?.querySelectorAll('.plane-row') || [];
      expect(rows.length, 'both planes on the first frame').to.equal(2);
      expect(rows[0].textContent).to.contain('Model gateway');
      expect(rows[0].textContent).to.contain('/openai/v1');
      expect(rows[1].textContent).to.contain('Tool firewall');
      // No status and no metrics until the requests behind them answer: a
      // neutral dot and "No traffic yet" are claims, not blanks.
      expect(
        element.shadowRoot?.querySelectorAll('.plane-dot.pending').length,
        'both dots pending'
      ).to.equal(2);
      expect(
        element.shadowRoot?.querySelectorAll('.plane-dot.served').length
      ).to.equal(0);
      expect(rows[0].querySelector('.plane-stats sl-skeleton'), 'metrics cell')
        .to.exist;
      // The waiting cell says so itself: sl-skeleton has no role, so a label
      // on it alone leaves the row reading as empty.
      const waiting = rows[0].querySelector('.plane-stats') as HTMLElement;
      expect(waiting.getAttribute('role')).to.equal('status');
      expect(waiting.getAttribute('aria-busy')).to.equal('true');
      expect(waiting.getAttribute('aria-label')).to.contain('Loading');
      expect(
        waiting.querySelector('sl-skeleton')?.getAttribute('aria-hidden')
      ).to.equal('true');
      expect(element.shadowRoot?.textContent).to.not.contain('No traffic yet');
      // And no onboarding line while the agents list is still unanswered.
      expect(element.shadowRoot?.querySelector('.connect-first')).to.not.exist;
      expect(element.shadowRoot?.querySelector('.welcome-container')).to.not
        .exist;

      releaseSummary();
      await waitUntil(
        () => !element['fetchingGatewaySummary'],
        'summary never landed'
      );
      await element.updateComplete;

      const filled = element.shadowRoot?.querySelector(
        '.plane-row .plane-stats'
      ) as HTMLElement;
      expect(filled.querySelector('sl-skeleton')).to.not.exist;
      expect(filled.textContent).to.contain('requests');
      expect(
        element.shadowRoot?.querySelectorAll('.plane-dot.served').length
      ).to.be.greaterThan(0);
    });

    it('holds the get-started card until every onboarding input has answered', async () => {
      agentsResponse = { ...agentsResponse, total: 0, items: [] };
      flowsResponse = [];
      flowExecutionsResponse = [];
      runtimeSessionsResponse = { items: [], total: 0 };
      let releaseFlows = () => {};
      flowsGate = new Promise<void>((resolve) => {
        releaseFlows = resolve;
      });

      const element = await mountDashboard();
      await waitUntil(() => !element['fetchingAgents'], 'fold never finished');
      await element.updateComplete;

      // Agents answered "none", the flows list has not answered at all. A
      // page that decides here takes the whole console away from an account
      // that turns out to have flows.
      expect(element['onboardingResolved'], 'still unresolved').to.be.false;
      expect(
        element.shadowRoot?.querySelector('.welcome-container'),
        'no get-started card before the flows list'
      ).to.not.exist;
      expect(
        element.shadowRoot?.querySelector('preloop-deploy-wizard'),
        'no wizard before the flows list'
      ).to.not.exist;
      expect(element.shadowRoot?.querySelector('.gateway-card'), 'the console')
        .to.exist;

      releaseFlows();
      await waitUntil(
        () => element['onboardingResolved'],
        'onboarding never resolved'
      );
      await element.updateComplete;

      expect(
        element.shadowRoot?.querySelector('.welcome-container'),
        'get-started card after every input answered'
      ).to.exist;
    });

    it('uses only the owner profile for the hint and withdraws it on account change', async () => {
      mePermissions = ['view_agents', 'view_flows'];
      agentsResponse = { ...agentsResponse, total: 0, items: [] };
      flowsResponse = [];
      flowExecutionsResponse = [];
      runtimeSessionsResponse = { items: [], total: 0 };
      const element = await mountDashboard();
      const hint = (): boolean =>
        !!element.shadowRoot
          ?.querySelector('.welcome-container')
          ?.textContent?.includes('tester@example.com');
      await waitUntil(hint);
      expect(
        fetchStub
          .getCalls()
          .some((call) =>
            /\/api\/v1\/(users|invitations)(?:[/?]|$)/.test(
              String(call.args[0])
            )
          )
      ).to.equal(false);
      invalidateApiCaches();
      await element.updateComplete;
      expect(hint()).to.equal(false);
    });

    it('remembers a dismissed get-started card even before any agent exists', async () => {
      // An admin who starts with policies or teams dismisses the takeover,
      // goes elsewhere and comes back: it must not take the Overview again.
      agentsResponse = { ...agentsResponse, total: 0, items: [] };
      flowsResponse = [];
      flowExecutionsResponse = [];
      runtimeSessionsResponse = { items: [], total: 0 };

      const element = await mountDashboard();
      await waitUntil(
        () => element.shadowRoot?.querySelector('.welcome-container'),
        'get-started card never rendered'
      );
      expect(
        element.shadowRoot
          ?.querySelector('.welcome-container')
          ?.textContent?.replace(/\s+/g, ' ')
      ).to.contain(
        'Waiting for an invitation? Ask your admin to invite tester@example.com'
      );
      // The theme-aware badge is decorative for screen readers.
      expect(
        element
          .shadowRoot!.querySelector('.welcome-container .welcome-badge')!
          .getAttribute('aria-hidden')
      ).to.equal('true');

      element
        .shadowRoot!.querySelector<HTMLElement>(
          '.welcome-container sl-button[aria-label="Dismiss get started"]'
        )!
        .click();
      await element.updateComplete;
      expect(element.shadowRoot?.querySelector('.welcome-container')).to.not
        .exist;
      // Remembered on the server, as a choice to look around first: the X
      // is as much an answer to "how do you want to start" as a card is.
      expect(guidePatches).to.deep.equal([
        { welcome_dismissed: true, intent: 'explore' },
      ]);
      expect(localStorage.getItem('dashboard_welcome_dismissed')).to.equal(
        null
      );

      element.remove();
      const again = await mountDashboard();
      await waitUntil(
        () => again['onboardingResolved'],
        'onboarding never resolved'
      );
      await again.updateComplete;
      expect(again.shadowRoot?.querySelector('.welcome-container')).to.not
        .exist;
    });

    it('shows both endpoints without a disclosure', async () => {
      const element = await mountLoaded();

      // Wave 2 hid the URLs behind "Show endpoints". They are reference
      // material, but they are one line each: the disclosure cost more than
      // it saved.
      expect(element.shadowRoot?.querySelector('.connect-toggle')).to.not.exist;
      const rows = element.shadowRoot?.querySelectorAll('.plane-row') || [];
      expect(rows.length, 'one row per plane').to.equal(2);
      expect(rows[0].textContent).to.contain('Model gateway');
      expect(rows[0].textContent).to.contain('/openai/v1');
      expect(rows[1].textContent).to.contain('Tool firewall');
      expect(rows[1].textContent).to.contain('/mcp');
    });

    it('spends the endpoint line on the host and the path, not the scheme', async () => {
      const element = await mountLoaded();

      const endpoint = element.shadowRoot?.querySelector(
        '.plane-row .server-endpoint'
      ) as HTMLElement;
      // The card is a third of the window wide: seven characters of "https://"
      // cost the reader the hostname. The copy button and the tooltip still
      // carry the exact URL.
      expect(endpoint.textContent).to.not.contain('http');
      expect(endpoint.querySelector('.endpoint-tail')!.textContent).to.equal(
        '/openai/v1'
      );
      expect(endpoint.getAttribute('title')).to.contain('://');
      expect(endpoint.getAttribute('title')).to.contain('/openai/v1');
    });

    it('states what each plane did, and never shows a zero it cannot measure', async () => {
      gatewaySummaryResponse = {
        ...gatewaySummaryResponse,
        total_requests: 13932,
        failed_requests: 12,
      };
      const element = await mountLoaded();

      const rows = element.shadowRoot?.querySelectorAll('.plane-row') || [];
      const modelStats = rows[0].querySelector('.plane-stats')!.textContent!;
      // Compact above a thousand, like every other count in the console.
      expect(modelStats).to.contain('13.9K requests');
      expect(modelStats).to.contain('12 failed');
      // The rate-limit report is empty, so no "0 rate limited" is invented.
      expect(modelStats).to.not.contain('rate limited');
      expect(rows[0].querySelector('.plane-dot')!.classList.contains('served'))
        .to.be.true;
    });

    it('names the card Gateway and drops the question mark', async () => {
      const element = await mountLoaded();

      const header = element.shadowRoot?.querySelector(
        '.gateway-card .chart-header'
      ) as HTMLElement;
      expect(header.textContent!.trim()).to.equal('Gateway');
      expect(header.querySelector('sl-tooltip')).to.not.exist;
      const meta = element.shadowRoot?.querySelector('.gateway-header-meta');
      expect(meta?.textContent?.replace(/\s+/g, ' ')).to.contain(
        'active API key'
      );
    });

    it('switches the model endpoint with the format select', async () => {
      const element = await mountLoaded();

      const select = element.shadowRoot?.querySelector(
        '.plane-row .format-select'
      ) as HTMLSelectElement;
      select.value = '/anthropic/v1';
      select.dispatchEvent(new Event('change'));
      await element.updateComplete;

      const row = element.shadowRoot?.querySelector('.plane-row')!;
      expect(row.querySelector('.endpoint-tail')!.textContent).to.equal(
        '/anthropic/v1'
      );
    });

    it('replaces the plane rows with one onboarding line on a new instance', async () => {
      agentsResponse = { ...agentsResponse, total: 0, items: [] };
      const element = await mountLoaded();

      // Nothing has ever called the gateway, so two endpoint rows would be
      // reference material for a reader with nothing to point at them.
      expect(
        element.shadowRoot?.querySelectorAll('.plane-row').length
      ).to.equal(0);
      const line = element.shadowRoot?.querySelector(
        '.connect-first'
      ) as HTMLElement;
      expect(line, 'the connect line').to.exist;
      expect(line.textContent).to.contain('Connect your first agent');
      expect(line.querySelector('code')?.textContent).to.equal(
        'preloop agents onboard'
      );
      expect(line.querySelector('a[href="/console/agents"]')).to.exist;
      // The Next steps card is still there to carry the rest of the setup.
      await settleNextSteps(element);
      expect(hasNextSteps(element)).to.be.true;
    });

    it('wraps a plane row onto two lines on a phone', async () => {
      const element = await mountLoaded();
      const row = element.shadowRoot?.querySelector(
        '.plane-row'
      ) as HTMLElement;
      // The test window is a phone width, where the row is name + stats on
      // the first line and the endpoint underneath.
      const name = row.querySelector('.plane-name') as HTMLElement;
      const stats = row.querySelector('.plane-stats') as HTMLElement;
      const endpoint = row.querySelector('.plane-endpoint') as HTMLElement;
      expect(window.innerWidth, 'phone width').to.be.at.most(800);
      expect(stats.getBoundingClientRect().top).to.be.closeTo(
        name.getBoundingClientRect().top,
        6
      );
      expect(endpoint.getBoundingClientRect().top).to.be.greaterThan(
        name.getBoundingClientRect().top
      );
    });

    // Wave 8: spend reaches a person through the agents they own, which is
    // the only link the gateway records between a request and a human.
    it("attributes an owned agent's tokens and spend to its owner", async () => {
      agentsResponse = {
        ...agentsResponse,
        items: agentsResponse.items.map((agent: any) => ({
          ...agent,
          owner_user_id: 'user-1',
          owner_username: 'ada',
        })),
      };
      const element = await mountLoaded();
      element['accountUsers'] = [
        {
          id: 'user-1',
          username: 'ada',
          full_name: 'Ada Lovelace',
          is_active: true,
          last_login: '2026-03-07T09:00:00Z',
          roles: [{ name: 'Admin' }],
        },
        {
          id: 'user-2',
          username: 'grace',
          full_name: null,
          is_active: true,
          last_login: null,
          roles: [],
        },
      ] as any;
      await element.updateComplete;

      const rows = element['inventoryUserRows'];
      expect(rows.map((row: any) => row.name)).to.eql([
        'Ada Lovelace',
        'grace',
      ]);
      expect(rows[0].role).to.equal('Admin');
      expect(rows[0].agentsOwned).to.equal(1);
      expect(rows[0].tokens).to.equal(15);
      expect(rows[0].cost).to.equal(4.2);
      // Nobody's agent, nobody's spend: a zero here is true, not missing.
      expect(rows[1].agentsOwned).to.equal(0);
      expect(rows[1].cost).to.equal(0);
    });

    it('shows the Users tab only where user management is on', async () => {
      const element = await mountLoaded();
      const inventory = element.shadowRoot!.querySelector('inventory-card')!;
      expect((inventory as any).showUsers).to.be.false;

      element['userManagementEnabled'] = true;
      await element.updateComplete;
      await (inventory as any).updateComplete;
      expect((inventory as any).showUsers).to.be.true;
    });

    // Wave 8: the tab is a list of people, and the API behind it answers only
    // to view_users. Without that permission the tab would open on an error,
    // so it is not offered at all.
    it('offers the Fleet map in the page header to a member who may view a source', async () => {
      mePermissions = ['view_agents'];
      const element = await mountLoaded();
      const header = element.shadowRoot!.querySelector('view-header')!;
      const meta = header.querySelector('[slot="meta"]')!;
      const launcher = meta.querySelector('fleet-map-launcher') as any;
      expect(launcher, 'the button renders for a non-admin member').to.exist;
      // Right side, left of the freshness stamp.
      expect(launcher.nextElementSibling.classList.contains('updated-at')).to.be
        .true;
      expect(launcher.instanceAdmin).to.equal(false);
      // Nothing is fetched until the button is pressed.
      expect(
        fetchStub
          .getCalls()
          .map((call: any) => String(call.args[0]))
          .filter((url: string) => url.startsWith('/api/v1/fleet/map'))
      ).to.deep.equal([]);
      // The Inventory card is the table, with no map toggle.
      const inventory = element.shadowRoot!.querySelector('inventory-card')!;
      await (inventory as any).updateComplete;
      expect(inventory.shadowRoot!.querySelector('[data-inventory-view]')).to
        .not.exist;
    });

    it('offers no Fleet map to a member who may view none of its sources', async () => {
      mePermissions = ['view_tools'];
      const element = await mountLoaded();
      expect(element.shadowRoot!.querySelector('fleet-map-launcher')).to.not
        .exist;
    });

    it('hides the Users tab from a reader without view_users', async () => {
      mePermissions = ['view_agents', 'view_flows'];
      const element = await mountLoaded();
      element['userManagementEnabled'] = true;
      await element.updateComplete;
      const inventory = element.shadowRoot!.querySelector('inventory-card')!;
      await (inventory as any).updateComplete;
      expect((inventory as any).showUsers).to.be.false;
      expect(
        [...inventory.shadowRoot!.querySelectorAll('sl-tab')].map((tab) =>
          tab.getAttribute('panel')
        )
      ).to.not.contain('users');
    });

    it('shows the Users tab to a reader with view_users', async () => {
      mePermissions = ['view_agents', 'view_users'];
      const element = await mountLoaded();
      element['userManagementEnabled'] = true;
      await element.updateComplete;
      const inventory = element.shadowRoot!.querySelector('inventory-card')!;
      await (inventory as any).updateComplete;
      expect((inventory as any).showUsers).to.be.true;
    });

    // Protects AC 15: nothing left to do or everything left skipped means
    // no card. Rejects a card kept alive by a step the user skipped.
    it('hides next steps when every step is done or skipped', async () => {
      // The fixture has a connected agent, budget policies and a tool under
      // approval; the one open step, a second agent, is skipped.
      guideResponse!.skipped_steps = { 'grow-second-agent': '1' };
      const element = await mountLoaded();
      await settleNextSteps(element);

      const steps = element['guideSteps'];
      expect(steps.map((step: any) => step.id)).to.include('grow-second-agent');
      expect(steps.every((step: any) => step.done || step.skipped)).to.be.true;
      expect(hasNextSteps(element)).to.be.false;
    });

    // Wave 8: the checklist reads four separate fetches. Before they land
    // every step looks undone, so a finished account used to watch the card
    // appear and vanish on every refresh.
    it('does not flash next steps while the page is still loading', async () => {
      // A finished account: its one open step, a second agent, is skipped.
      guideResponse!.skipped_steps = { 'grow-second-agent': '1' };
      const element = await mountDashboard();

      // Mid-load: agents, policies and tools have not answered yet.
      expect(element['loading'] || element['fetchingTools']).to.be.true;
      expect(hasNextSteps(element), 'no card during loading').to.be.false;

      await waitUntil(
        () =>
          !element['loading'] &&
          !element['fetchingAgents'] &&
          !element['fetchingBudget'] &&
          !element['fetchingTools'],
        'dashboard did not finish loading'
      );
      await settleNextSteps(element);
      expect(hasNextSteps(element)).to.be.false;
    });

    it('hides next steps while inventory lists are in flight, even for an unfinished account', async () => {
      guideResponse!.skipped_steps = { 'grow-second-agent': '1' };
      let releaseTools = () => {};
      toolsGate = new Promise<void>((resolve) => {
        releaseTools = resolve;
      });

      const element = await mountDashboard();
      await waitUntil(() => !element['loading'], 'fold never finished');
      await element.updateComplete;

      expect(element['fetchingTools'], 'tools list still in flight').to.be.true;
      expect(
        hasNextSteps(element),
        'no checklist while the tools list is unanswered'
      ).to.be.false;

      releaseTools();
      await settleNextSteps(element);
      // Fixture has an agent, budget policies and a gated tool: done.
      expect(hasNextSteps(element)).to.be.false;
    });

    it('lists the open steps for a new account, with the done ones ticked', async () => {
      budgetPoliciesResponse = [];
      toolsResponse = toolsResponse.map((tool: any) => ({
        ...tool,
        is_enabled: true,
        approval_workflow_id: null,
      }));

      const element = await mountLoaded();
      await settleNextSteps(element);

      const card = nextStepsOf(element);
      expect(card, 'the next steps card').to.exist;
      // Collapsed: open steps only, setup before grow. The fixture's tools
      // still carry an access rule, so "Write a rule for a tool" is done; their
      // approval condition is not an approval, so that step stays open.
      expect(stepIdsOf(element)).to.deep.equal([
        'setup-budget',
        'grow-tool-approval',
        'grow-second-agent',
      ]);
      const rows = card.shadowRoot.querySelectorAll('.next-step');
      expect(rows[0].textContent).to.contain('Set a spending limit');
      expect(rows[0].querySelector('.next-step-link').tagName).to.equal(
        'BUTTON'
      );
      // The agent exists, so "Onboard an agent" is ticked under Show all.
      card.shadowRoot.querySelector('.next-steps-toggle').click();
      await card.updateComplete;
      const row = (id: string) =>
        card.shadowRoot.querySelector(`[data-step="${id}"]`);
      expect(row('setup-agent').classList.contains('done'), 'agent step done')
        .to.be.true;
      expect(
        row('setup-tool-policy')
          .querySelector('a.next-step-link')
          ?.getAttribute('href')
      ).to.equal('/console/policies');
    });

    it('does not tick "Onboard an agent" for an agent that never connected', async () => {
      const element = await mountLoaded();
      const agentStep = () =>
        element['guideSteps'].find((step: any) => step.id === 'setup-agent');
      element['managedAgents'] = [
        { ...element['managedAgents'][0], onboarding_state: 'incomplete' },
      ];
      expect(agentStep().done).to.be.false;
      element['managedAgents'] = [
        { ...element['managedAgents'][0], onboarding_state: 'fully_onboarded' },
      ];
      expect(agentStep().done).to.be.true;
    });

    it('does not tick "Write a rule for a tool" for a builtin that ships disabled', async () => {
      // A brand new account: builtins with default_enabled false report
      // is_enabled false, but nobody configured them (no config_id).
      toolsResponse = [
        {
          ...toolsResponse[0],
          name: 'get_issue',
          is_enabled: false,
          approval_workflow_id: null,
          has_approval_condition: false,
          config_id: null,
          access_rules: [],
        },
      ];

      const element = await mountLoaded();
      await settleNextSteps(element);

      expect(stepIdsOf(element), 'restrict step open').to.include(
        'setup-tool-policy'
      );
    });

    it('leaves "Connect a tool" out when the server list could not be read', async () => {
      mcpServersFail = true;
      const element = await mountLoaded();
      await settleNextSteps(element);
      expect(element['guideInputs'].hasMcpServer).to.equal(undefined);
      expect(stepIdsOf(element)).to.not.include('setup-tool');
    });

    it('does not tick "Write a rule for a tool" for the seeded send_note policy', async () => {
      toolsResponse = [
        {
          ...toolsResponse[0],
          name: 'send_note',
          source: 'builtin',
          is_enabled: false,
          approval_workflow_id: null,
          has_approval_condition: true,
          config_id: 'config-seed',
          access_rules: [{ id: 'r1', action: 'require_approval' }],
        },
      ];
      const element = await mountLoaded();
      expect(element['hasToolPolicy']).to.be.false;
    });

    it('ticks "Write a rule for a tool" when send_note is gated by a workflow', async () => {
      toolsResponse = [
        {
          ...toolsResponse[0],
          name: 'send_note',
          source: 'builtin',
          is_enabled: true,
          approval_workflow_id: 'wf-1',
          has_approval_condition: false,
          config_id: 'config-seed',
          access_rules: [],
        },
      ];
      const element = await mountLoaded();
      expect(element['hasToolPolicy']).to.be.true;
    });

    it('ticks "Write a rule for a tool" once somebody disables a tool', async () => {
      toolsResponse = [
        {
          ...toolsResponse[0],
          is_enabled: false,
          approval_workflow_id: null,
          has_approval_condition: false,
          config_id: 'config-2',
          access_rules: [],
        },
      ];

      const element = await mountLoaded();
      await settleNextSteps(element);

      // Agent, budget and the restriction are all in.
      expect(element['hasToolPolicy']).to.be.true;
      expect(stepIdsOf(element)).to.not.include('setup-tool-policy');
    });

    for (const failing of [
      '/api/v1/agents',
      '/api/v1/runtime-sessions',
      '/api/v1/flows/summary',
      '/api/v1/flows/executions',
      '/api/v1/budget/policies',
      '/api/v1/tools/summary',
    ]) {
      it(`does not prompt onboarding when ${failing} fails on a set-up account`, async () => {
        failNext.set(failing, 1);
        guideResponse!.skipped_steps = { 'grow-second-agent': '1' };

        const element = await mountDashboard();
        await waitUntil(
          () =>
            !element['loading'] &&
            !element['fetchingAgents'] &&
            !element['fetchingBudget'] &&
            !element['fetchingTools'] &&
            !element['fetchingFlows'] &&
            !element['fetchingRecentExecutions'] &&
            element['featuresResolved'],
          'dashboard did not finish loading'
        );
        await element.updateComplete;

        // The read failed: the account is unknown, not empty.
        expect(element['unansweredInputs'].size).to.equal(1);
        expect(
          element.shadowRoot?.querySelector('.connect-first'),
          'no "Connect your first agent" on an unknown fleet'
        ).to.not.exist;
        expect(hasNextSteps(element), 'no checklist on unknown inputs').to.be
          .false;
        expect(element.shadowRoot?.querySelector('.welcome-container')).to.not
          .exist;

        // The next answer settles it, and a set-up account stays quiet.
        await element['refreshFleet']();
        await element['refreshFlowRuns']();
        await element['fetchBudgetSummary']();
        await element['fetchToolsList']();
        await element.updateComplete;
        expect(element['unansweredInputs'].size).to.equal(0);
        expect(element['managedAgents'].length).to.be.greaterThan(0);
        expect(element.shadowRoot?.querySelector('.connect-first')).to.not
          .exist;
        await settleNextSteps(element);
        expect(hasNextSteps(element), stepIdsOf(element).join(',')).to.be.false;
      });
    }

    it('treats a refused read as answered for a reader without the permission', async () => {
      // The API helpers throw "Failed to fetch ..." with no status, so the
      // refusal is recognised from the reader's permissions.
      mePermissions = ['view_flows', 'view_tools'];
      failNext.set('/api/v1/agents', 1);
      failNext.set('/api/v1/budget/policies', 1);

      const element = await mountDashboard();
      await waitUntil(
        () =>
          !element['fetchingAgents'] &&
          !element['fetchingBudget'] &&
          element['profileResolved'] &&
          element['unansweredInputs'].size === 0 &&
          element['onboardingResolved'],
        'a refused read never answered'
      );
    });

    it('says Models and Users could not load instead of claiming zero', async () => {
      const element = await mountLoaded();
      const models = element['aiModels'].length;
      failNext.set('/api/v1/ai-models', 1);
      await element['fetchModelsList']();
      await element.updateComplete;
      expect(element['aiModels'].length, 'kept on a failed read').to.equal(
        models
      );
      expect(element['unavailableInventoryTabs']).to.include('models');

      await element['fetchModelsList']();
      expect(element['unavailableInventoryTabs']).to.not.include('models');

      // Users: the people already listed stay, and the tab says it failed.
      element['userManagementEnabled'] = true;
      element['permissions'] = null;
      await element['fetchUsersList']();
      const people = element['accountUsers'].length;
      const enabled = element['enabledUsersCount'];
      expect(people, 'fixture lists people').to.be.greaterThan(0);
      failNext.set('/api/v1/users', 1);
      await element['fetchUsersList']();
      expect(element['accountUsers'].length).to.equal(people);
      expect(element['enabledUsersCount']).to.equal(enabled);
      expect(element['unavailableInventoryTabs']).to.include('users');
      await element['fetchUsersList']();
      expect(element['unavailableInventoryTabs']).to.not.include('users');
    });

    it('holds Next steps while the people list is unanswered', async () => {
      // Budget is still open, so the card would show; the invite step reads
      // the people list and must not be drawn from a failed read.
      budgetPoliciesResponse = [];
      const element = await mountLoaded();
      element['userManagementEnabled'] = true;
      failNext.set('/api/v1/users', 1);
      await element['fetchUsersList']();
      await element.updateComplete;
      expect(element['nextStepsInputsResolved']).to.be.false;
      expect(hasNextSteps(element)).to.be.false;

      await element['fetchUsersList']();
      await settleNextSteps(element);
      expect(element['nextStepsInputsResolved']).to.be.true;
      expect(hasNextSteps(element)).to.be.true;
    });

    it('keeps the agents on screen when a refresh of them fails', async () => {
      const element = await mountLoaded();
      const before = element['managedAgents'].length;
      expect(before).to.be.greaterThan(0);
      failNext.set('/api/v1/agents', 1);

      await element['refreshFleet']();
      await element.updateComplete;

      expect(element['managedAgents'].length).to.equal(before);
      expect(element.shadowRoot?.querySelector('.connect-first')).to.not.exist;
    });

    it('fills the Devices tab from the fleet, only for a reader who may see it', async () => {
      invalidateApiCaches();
      const element = await mountLoaded();
      await waitUntil(() => !element['fetchingDevices'], 'fleet never settled');
      expect(element['canViewFleet'], 'no fleet feature, no tab').to.be.false;
      expect(
        fetchStub
          .getCalls()
          .some((call) => String(call.args[0]).startsWith('/api/v1/fleet')),
        'no fleet request without the feature'
      ).to.be.false;

      extraFeatures = { fleet_coverage: true };
      mePermissions = ['view_device_fleet'];
      fleetResponse = {
        items: [
          {
            device_key: 'fp:aaaa',
            hostname: 'build-01',
            os: 'linux',
            runner_state: 'online',
            collection_state: 'reporting',
            inventory_state: 'complete',
            roster_state: 'none',
            verification: 'unverified',
            last_seen_at: new Date().toISOString(),
            agents_onboarded: 2,
            agents_not_onboarded: 1,
            users: [
              { id: 'user-1', label: 'Jane Doe', source: 'runner_registrant' },
              { id: 'user-1', label: 'Jane Doe', source: 'agent_owner' },
            ],
            runners: [],
            agents: [],
            sources: [],
            possible_same_machine_as: [],
            findings: [],
          },
        ],
        total: 1,
        truncated: false,
        summary: {},
        unassigned_agents: [],
      };
      invalidateApiCaches();
      await element['fetchDevicesList']();
      await element.updateComplete;

      expect(element['canViewFleet']).to.be.true;
      const rows = element['inventoryDeviceRows'];
      expect(rows).to.have.length(1);
      expect(rows[0]).to.include({
        name: 'build-01',
        os: 'Linux',
        href: '/console/settings/device-fleet?device=fp%3Aaaaa',
        runnerLabel: 'Runner online',
        runnerLive: true,
      });
      // One person, listed once, linked to their page.
      expect(rows[0].people).to.eql([
        {
          id: 'user-1',
          label: 'Jane Doe',
          href: '/console/settings/users/user-1',
        },
      ]);
      const inventory = element.shadowRoot!.querySelector(
        'inventory-card'
      ) as any;
      expect(inventory.showDevices).to.be.true;
      expect(inventory.devicesTotal).to.equal(1);

      failNext.set('/api/v1/fleet/device-fleet', 1);
      await element['fetchDevicesList']();
      await element.updateComplete;
      expect(
        element['inventoryDeviceRows'],
        'kept on a failed read'
      ).to.have.length(1);
      expect(inventory.unavailableTabs).to.include('devices');
      invalidateApiCaches();
    });

    it('adds the invite step only when user management is on', async () => {
      budgetPoliciesResponse = [];
      const element = await mountLoaded();
      expect(element['guideSteps'].map((step: any) => step.id)).to.not.include(
        'grow-invite'
      );

      element['userManagementEnabled'] = true;
      await element.updateComplete;
      const invite = element['guideSteps'].find(
        (step: any) => step.id === 'grow-invite'
      );
      // The step opens the page's own invite dialog.
      expect(invite?.target).to.deep.equal({ action: 'open-invite' });
    });

    // Protects AC 19: hiding the card asks first and names the switch that
    // undoes it. Rejects a cancel that still writes, and a confirm that only
    // hides the card in this browser.
    it('hides next steps after a confirmation that names the way back', async () => {
      budgetPoliciesResponse = [];
      const element = await mountLoaded();
      await settleNextSteps(element);
      const hide = () =>
        nextStepsOf(element)
          .shadowRoot.querySelector('sl-icon-button[label="Hide Next steps"]')
          .click();

      hide();
      const text = await answerConfirm(false);
      expect(text).to.contain(
        'Settings > Appearance > Show Next steps on the Overview'
      );
      await element.updateComplete;
      expect(guidePatches, 'cancel sends nothing').to.have.length(0);
      expect(hasNextSteps(element)).to.be.true;

      hide();
      await answerConfirm(true);
      await waitUntil(() => guidePatches.length === 1, 'no PATCH');
      expect(guidePatches).to.deep.equal([{ next_steps_hidden: true }]);
      await element.updateComplete;
      expect(hasNextSteps(element)).to.be.false;
      expect(localStorage.getItem('dashboard_next_steps_dismissed')).to.equal(
        null
      );
    });

    it('asks the gateway for the previous window and hands it to the Usage card', async () => {
      const element = await mountLoaded();

      const summaryCalls = fetchStub
        .getCalls()
        .map((call: any) => String(call.args[0]))
        .filter((url: string) =>
          url.startsWith('/api/v1/account/gateway-usage/summary')
        );
      const priorCall = summaryCalls.find((url: string) =>
        url.includes('end_date=')
      );
      expect(priorCall, 'a bounded prior-window request').to.exist;

      const usageCard = element.shadowRoot?.querySelector('usage-card') as any;
      expect(usageCard.priorSummary, 'prior summary reaches the card').to.exist;
    });
  });
  describe('wave 6 Overview', () => {
    // Fixture runs start minutes or hours before "now" and must land in the
    // page's default range ("this month"). On the first of a month before
    // those offsets have elapsed they fall into the previous month, so pin
    // the date mid-month. Only Date is faked; timers stay real.
    let clock: sinon.SinonFakeTimers;
    before(() => {
      clock = sinon.useFakeTimers({
        now: new Date('2026-08-15T12:00:00Z'),
        toFake: ['Date'],
        shouldAdvanceTime: true,
      });
    });
    after(() => {
      clock.restore();
    });

    async function mountLoaded(): Promise<DashboardView> {
      const element = await mountDashboard();
      await waitUntil(
        () =>
          !element['loading'] &&
          !element['refreshInFlight'] &&
          !element['backgroundRefreshInFlight'] &&
          !element['fetchingAgents'] &&
          !element['fetchingBudget'] &&
          !element['fetchingAudit'] &&
          !element['fetchingMCPAndTools'] &&
          // Onboarding prompts wait for the flows and their runs too, so a
          // test about one is only meaningful once those have answered.
          element['onboardingResolved'],
        'dashboard did not finish loading'
      );
      await element.updateComplete;
      return element;
    }

    it('no longer renders the stat strip or the three folded cards', async () => {
      const element = await mountLoaded();

      expect(element.shadowRoot?.querySelector('.hero-stats')).to.not.exist;
      expect(element.shadowRoot?.querySelector('.stat-strip')).to.not.exist;
      const text = element.shadowRoot?.textContent || '';
      expect(text).to.not.contain('Active agents');
      expect(text).to.not.contain('Recent Flow Executions');
      expect(text).to.not.contain('Top Models');
      // The Active agents card had the page's second time range; there is
      // one range on the Overview now, and it lives on the Usage card.
      expect(
        element.shadowRoot?.querySelectorAll('time-range-select').length
      ).to.equal(0);
    });

    for (const width of [1280, 1440, 1920]) {
      it(`keeps the Inventory under the Gateway at ${width}px`, async () => {
        await setViewport({ width, height: 900 });
        try {
          meSuperuser = true;
          const element = await mountLoaded();
          const root = element.shadowRoot!;
          const inventory = () =>
            root.querySelector('inventory-card') as HTMLElement;
          const original = inventory();
          const side = root.querySelector('.side-stack') as HTMLElement;
          // Prod's Activity feed is far taller than the Gateway card. A
          // spanning column that tall stretched row 1 and opened a gap
          // above the Inventory, then pushed it below the column in Map.
          side.style.minHeight = '2400px';
          const gateway = root.querySelector('.main-stack')!
            .firstElementChild as HTMLElement;
          // The card is the table, always: the map opens full screen.
          expect(inventory().shadowRoot!.querySelector('[data-inventory-view]'))
            .to.not.exist;
          const check = async (view: 'table') => {
            await (inventory() as any).updateComplete;
            await element.updateComplete;
            await new Promise((r) => requestAnimationFrame(r));
            const g = gateway.getBoundingClientRect();
            const inv = inventory().getBoundingClientRect();
            const s = side.getBoundingClientRect();
            const gap = inv.top - g.bottom;
            expect(gap, `${view}: gap under Gateway`).to.be.within(0, 32);
            expect(inv.right, `${view}: left of the side column`).to.be.at.most(
              s.left
            );
            expect(inv.top, `${view}: beside the side column`).to.be.below(
              s.bottom
            );
            expect(inventory(), 'the card was not recreated').to.equal(
              original
            );
          };
          await check('table');
        } finally {
          for (const key of Object.keys(localStorage))
            if (key.startsWith('preloop:inventory:view:'))
              localStorage.removeItem(key);
          await setViewport({ width: 800, height: 600 });
        }
      });
    }

    it('states a capped audit count as a floor, not an exact figure (B-15)', async () => {
      auditResponse = { ...auditResponse, total: 10000, total_capped: true };
      const element = await mountLoaded();
      await waitUntil(
        () => element.shadowRoot?.querySelector('.audit-trail'),
        'the audit trail line'
      );
      const link = Array.from(
        element.shadowRoot!.querySelectorAll('.audit-trail a')
      ).find((a) => a.getAttribute('href') === '/console/audit')!;
      const text = (link.textContent || '').replace(/\s+/g, ' ').trim();
      expect(text).to.equal('10K+ audit events');
      expect(link.getAttribute('title')).to.contain('At least 10,000');
    });

    it('states the audit trail under the Inventory, in the page range', async () => {
      const inRange = new Date(Date.now() - 60 * 60 * 1000).toISOString();
      allApprovalRequestsResponse = [
        ...pendingApprovalRequestsResponse,
        {
          id: 'approval-2',
          tool_name: 'send_email',
          status: 'approved',
          requested_at: inRange,
          resolved_at: inRange,
        },
        {
          id: 'approval-3',
          tool_name: 'rollback_deployment',
          status: 'declined',
          requested_at: inRange,
          resolved_at: inRange,
        },
        // Decided long before the range: a record, but not this window's.
        {
          id: 'approval-4',
          tool_name: 'refund_order',
          status: 'approved',
          requested_at: '2026-03-07T09:00:00Z',
          resolved_at: '2026-03-07T09:02:00Z',
        },
      ];

      runtimeSessionsResponse.total = 42;
      const element = await mountLoaded();
      await element['refreshFleet']();
      const sessionReads = fetchStub
        .getCalls()
        .map((call) => new URL(String(call.args[0]), location.origin))
        .filter((url) => url.pathname === '/api/v1/runtime-sessions')
        .map((url) => url.searchParams);
      // The initial fold and realtime fleet refresh only need the total
      // and presence. Attention still reads its own page of recent activity.
      const fold = sessionReads.filter((query) => query.get('limit') === '1');
      expect(fold).to.have.length(2);
      expect(fold.every((query) => query.get('sort') === 'started')).to.be.true;

      expect(
        sessionReads.every(
          (query) => query.get('include_prompt_previews') === 'false'
        )
      ).to.be.true;
      const approvals = fetchStub
        .getCalls()
        .map((call) => new URL(String(call.args[0]), location.origin))
        .filter((url) => url.pathname === '/api/v1/approval-requests');
      expect(approvals.length).to.be.at.least(2);
      expect(
        approvals.every(
          (url) => url.searchParams.get('include_total') === 'false'
        )
      ).to.be.true;

      const strip = element.shadowRoot?.querySelector(
        '.audit-trail'
      ) as HTMLElement;
      expect(strip, 'the audit trail line').to.exist;
      expect(strip.textContent).to.contain('Audit trail');
      const links = Array.from(strip.querySelectorAll('a'));
      expect(links.map((link) => link.getAttribute('href'))).to.deep.equal([
        '/console/approvals',
        '/console/runtime-sessions',
        '/console/audit',
      ]);
      // Two decisions in the range; the March one is outside it.
      const linkText = (link: HTMLAnchorElement) =>
        (link.textContent ?? '').replace(/\s+/g, ' ').trim();
      expect(linkText(links[0])).to.contain('2 approvals decided');
      expect(linkText(links[1])).to.contain('42 sessions');
      expect(linkText(links[2])).to.contain('1 audit event');

      // It is a line under the Inventory, not a row inside it.
      const inventory = element.shadowRoot?.querySelector(
        'inventory-card'
      ) as HTMLElement;
      expect(strip.closest('.main-stack'), 'inventory area').to.exist;
      expect(strip.getBoundingClientRect().top).to.be.greaterThan(
        inventory.getBoundingClientRect().top
      );
      expect(inventory.contains(strip)).to.be.false;

      // The count of audit events is scoped to the range on screen.
      const counted = fetchStub
        .getCalls()
        .map((call) => String(call.args[0]))
        .filter(
          (url) =>
            url.startsWith('/api/v1/audit-logs/overview') &&
            url.includes('start_date=')
        );
      expect(counted.length, 'one range-scoped audit count').to.equal(1);
    });

    it('withholds the audit trail while a range change re-measures it', async () => {
      const inRange = new Date(Date.now() - 60 * 60 * 1000).toISOString();
      allApprovalRequestsResponse = [
        {
          id: 'approval-2',
          tool_name: 'send_email',
          status: 'approved',
          requested_at: inRange,
          resolved_at: inRange,
        },
      ];

      const element = await mountLoaded();
      const trailText = () =>
        (element.shadowRoot?.querySelector('.audit-trail')?.textContent ?? '')
          .replace(/\s+/g, ' ')
          .trim();
      expect(trailText(), 'the 30d line').to.contain('1 audit event');

      // The new range holds more of everything. A range change keeps the
      // other fetching flags false on purpose, so without a flag of its own
      // the line would restate these old figures under the new "24h" label.
      let releaseCount = () => {};
      auditCountGate = new Promise<void>((resolve) => {
        releaseCount = resolve;
      });
      auditResponse = { ...auditResponse, total: 9 };
      runtimeSessionsResponse = { ...runtimeSessionsResponse, total: 4 };

      const usage = element.shadowRoot?.querySelector('usage-card') as Element;
      usage.dispatchEvent(
        new CustomEvent('range-change', {
          detail: { value: 'day' },
          bubbles: true,
          composed: true,
        })
      );
      await waitUntil(
        () => element['totalRuntimeSessionsCount'] === 4,
        'the fold never reloaded for the new range'
      );
      await element.updateComplete;

      expect(element['auditTrailResolved'], 'still measuring').to.be.false;
      expect(
        element.shadowRoot?.querySelector('.audit-trail'),
        'no line while the count is still open'
      ).to.not.exist;

      auditCountGate = null;
      releaseCount();
      await waitUntil(
        () => element['auditTrailResolved'],
        'the audit trail never resolved'
      );
      await element.updateComplete;

      const settled = trailText();
      expect(settled, 'the new range label').to.contain('24h');
      expect(settled).to.contain('4 sessions');
      expect(settled).to.contain('9 audit events');
    });

    it('shows the audit trail without waiting on the secondary audit pass', async () => {
      let releaseSecondary = () => {};
      auditSecondaryGate = new Promise<void>((resolve) => {
        releaseSecondary = resolve;
      });

      const element = await mountDashboard();
      await waitUntil(
        () =>
          !element['loading'] &&
          !element['fetchingRecentExecutions'] &&
          !element['fetchingAuditTrail'],
        'trail figures never landed'
      );
      await element.updateComplete;

      expect(element['fetchingAudit'], 'secondary pass still open').to.be.true;
      expect(element['auditTrailResolved']).to.be.true;
      expect(
        element.shadowRoot?.querySelector('.audit-trail'),
        'the line does not wait on exceptions and trackers'
      ).to.exist;

      releaseSecondary();
      await waitUntil(
        () => !element['fetchingAudit'],
        'secondary pass never finished'
      );
    });

    it('leaves the audit trail out when the range holds no record', async () => {
      allApprovalRequestsResponse = [];
      pendingApprovalRequestsResponse = [];
      runtimeSessionsResponse = {
        ...runtimeSessionsResponse,
        total: 0,
        items: [],
      };
      auditResponse = { groups: [], total: 0 };

      const element = await mountLoaded();

      expect(
        element.shadowRoot?.querySelector('.audit-trail'),
        'no line and no zeroes'
      ).to.not.exist;
    });

    it('stacks Gateway, Inventory, Fleet activity and Usage, Delivery, Compliance', async () => {
      await setViewport({ width: 1440, height: 900 });
      try {
        const element = await mountLoaded();
        const root = element.shadowRoot!;
        const top = (selector: string) =>
          (root.querySelector(selector) as HTMLElement).getBoundingClientRect()
            .top;
        const main = root.querySelector('.main-stack')!;
        const side = root.querySelector('.side-stack')!;
        for (const tag of [
          '.gateway-card',
          'inventory-card',
          'fleet-activity-card',
        ])
          expect(root.querySelector(tag)!.closest('.main-stack'), tag).to.equal(
            main
          );
        for (const tag of ['usage-card', 'delivery-card', 'compliance-card'])
          expect(root.querySelector(tag)!.closest('.side-stack'), tag).to.equal(
            side
          );
        expect(top('.gateway-card')).to.be.lessThan(top('inventory-card'));
        expect(top('inventory-card')).to.be.lessThan(
          top('fleet-activity-card')
        );
        expect(top('usage-card')).to.be.lessThan(top('delivery-card'));
        expect(top('delivery-card')).to.be.lessThan(top('compliance-card'));
        // Two independent stacks, top-aligned.
        expect(
          Math.abs(top('.main-stack') - top('.side-stack'))
        ).to.be.lessThan(1);
      } finally {
        await setViewport({ width: 800, height: 600 });
      }
    });

    // Protects: with no next steps the first card of each Overview column
    // starts at the same height. Fails when an empty slot is left in a
    // stack and takes a flex gap. No claim about spacing below that card.
    it('lines up Gateway and Usage when there are no next steps', async () => {
      // The fixture's one open step is skipped, so no card renders.
      guideResponse!.skipped_steps = { 'grow-second-agent': '1' };
      await setViewport({ width: 1440, height: 900 });
      try {
        const element = await mountLoaded();
        // The runner loads no Shoelace theme; give the stacks their gap.
        element.style.setProperty('--sl-spacing-medium', '16px');
        await settleNextSteps(element);
        expect(hasNextSteps(element)).to.be.false;
        const root = element.shadowRoot!;
        expect(root.querySelector('.slot-next'), 'no empty slot').to.not.exist;
        const top = (selector: string) =>
          (root.querySelector(selector) as HTMLElement).getBoundingClientRect()
            .top;
        for (const [width, height] of [
          [1440, 900],
          [1600, 950],
        ]) {
          await setViewport({ width, height });
          await element.updateComplete;
          expect(
            Math.abs(top('.gateway-card') - top('usage-card')),
            `${width}x${height}`
          ).to.be.lessThan(1);
        }
      } finally {
        await setViewport({ width: 800, height: 600 });
      }
    });

    it('reports budget checks as unavailable when the budget read fails', async () => {
      budgetPoliciesFail = true;
      try {
        const element = await mountLoaded();
        await waitUntil(
          () => element['unansweredInputs'].has('budget'),
          'budget read never failed'
        );
        await element.updateComplete;
        const card = element.shadowRoot!.querySelector(
          'compliance-card'
        ) as any;
        const budget = card.checks.filter((c: any) => c.id.startsWith('over-'));
        expect(budget.map((c: any) => c.value)).to.deep.equal([
          'unavailable',
          'unavailable',
        ]);
      } finally {
        budgetPoliciesFail = false;
      }
    });

    it('labels the all-time pulse with the twelve months it reads', async () => {
      const element = await mountLoaded();
      element['gatewayTimeRange'] = 'all';
      expect(element['pulseRangePhrase']).to.equal('in the last 12 months');
    });

    it('reads the summaries first on a phone', async () => {
      await setViewport({ width: 390, height: 844 });
      try {
        const element = await mountLoaded();
        const root = element.shadowRoot!;
        const order = [
          '.slot-fleet',
          '.slot-delivery',
          '.slot-usage',
          '.slot-compliance',
          '.slot-inventory',
          '.slot-gateway',
        ].map(
          (sel) =>
            (root.querySelector(sel) as HTMLElement).getBoundingClientRect().top
        );
        expect([...order].sort((a, b) => a - b)).to.deep.equal(order);
      } finally {
        await setViewport({ width: 800, height: 600 });
      }
    });

    it('labels the tabs with the counts the strip used to carry', async () => {
      const element = await mountLoaded();

      const inventory = element.shadowRoot?.querySelector(
        'inventory-card'
      ) as any;
      expect(inventory.agentsTotal).to.equal(1);
      expect(inventory.flowsTotal).to.equal(1);
      expect(inventory.modelsTotal).to.equal(1);
      expect(inventory.toolsTotal).to.equal(2);
      expect(inventory.rangeLabel).to.equal('this month');

      const tabs = [
        ...(inventory.shadowRoot?.querySelectorAll('sl-tab') || []),
      ].map((tab: Element) =>
        (tab.textContent || '').replace(/\s+/g, ' ').trim()
      );
      expect(tabs).to.eql(['Agents 1', 'Flows 1', 'Models 1', 'Tools 2']);
    });

    // B-02: the Agents tab reads the server's per-agent totals, the same
    // attribution as the agents list and the agent page. The session list is
    // capped at the most recent sessions and is never summed into a total.
    it('reads agent usage from usage_by_agent, not the capped session list', async () => {
      gatewaySummaryResponse = {
        ...gatewaySummaryResponse,
        usage_by_session: [
          {
            ...gatewaySummaryResponse.usage_by_session[0],
            request_count: 1,
            estimated_cost: 0.01,
          },
        ],
        usage_by_agent: [
          {
            ...gatewaySummaryResponse.usage_by_agent[0],
            request_count: 70,
            estimated_cost: 0.34,
          },
        ],
      };
      const element = await mountLoaded();
      const agents = element['inventoryAgentRows'];
      expect(agents[0].requests).to.equal(70);
      expect(agents[0].cost).to.equal(0.34);
      const breakdownUrls = fetchStub
        .getCalls()
        .map((call: sinon.SinonSpyCall) => String(call.args[0]))
        .filter(
          (url: string) =>
            url.includes('/api/v1/account/gateway-usage/summary') &&
            url.includes('include_breakdown=true')
        );
      // The Inventory breakdown asks for the per-agent section.
      expect(
        breakdownUrls.some((url: string) => url.includes('breakdown=agents'))
      ).to.be.true;
    });

    // D-05: the Agents tab carries the without-subscriptions estimate from
    // the same per-agent breakdown as the spend.
    it('carries the without-subscriptions estimate from usage_by_agent', async () => {
      gatewaySummaryResponse = {
        ...gatewaySummaryResponse,
        usage_by_agent: [
          {
            ...gatewaySummaryResponse.usage_by_agent[0],
            estimated_cost: 0.34,
            subscription_usage: {
              request_count: 10,
              prompt_tokens: 1000,
              completion_tokens: 100,
              total_tokens: 1100,
              api_equivalent_cost: 2,
              api_equivalent_cost_is_estimate: true,
              covered_requests: 10,
              coverage: 1,
              billed: null,
              billed_available: false,
            },
          },
        ],
      };
      const element = await mountLoaded();
      const [agent] = element['inventoryAgentRows'];
      expect(agent.cost).to.equal(0.34);
      expect(agent.withoutSubscriptions.text).to.equal('$2.34');
      const inventory = element.shadowRoot!.querySelector(
        'inventory-card'
      ) as any;
      await inventory.updateComplete;
      // One figure in the cell; the estimate is in the accessible tooltip (UX3-04).
      const cell = inventory.shadowRoot.querySelector(
        'td[data-label="Spend"] sl-tooltip'
      );
      expect(cell.querySelector('[slot="content"]').textContent).to.contain(
        '$2.34 without subscriptions'
      );
    });

    async function deferredSpend() {
      agentsResponse.items[0].owner_user_id = 'user-1';
      gatewaySummaryResponse.usage_by_agent[0].deferred_subscription_requests = 10;
      gatewaySummaryResponse.usage_by_agent[0].estimated_cost = 0.34;
      gatewaySummaryResponse.period_end = '2026-03-31T00:00:00.123456Z';
      const element = await mountLoaded();
      const inventory = element.shadowRoot!.querySelector(
        'inventory-card'
      ) as any;
      await inventory.updateComplete;
      const tooltip = inventory.shadowRoot.querySelector(
        'td[data-label="Spend"] sl-tooltip'
      );
      const detail = fetchStub.withArgs(
        sinon.match(
          (url: string) =>
            url.includes('breakdown=agents') &&
            !url.includes('defer_agent_estimates=true')
        )
      );
      const priced = () =>
        new Response(
          JSON.stringify({
            ...gatewaySummaryResponse,
            usage_by_agent: [
              {
                ...gatewaySummaryResponse.usage_by_agent[0],
                deferred_subscription_requests: undefined,
                subscription_usage: {
                  request_count: 10,
                  api_equivalent_cost: 2,
                  covered_requests: 10,
                },
              },
            ],
          })
        );
      return { element, tooltip, detail, priced };
    }

    it('defers Inventory pricing until focus and shares the dated result with Users', async () => {
      const { element, tooltip, detail, priced } = await deferredSpend();
      element['accountUsers'] = [
        { id: 'user-1', username: 'ada', is_active: true, roles: [] },
      ] as any;
      expect(element['inventoryUserRows'][0]).to.include({
        subscriptionRequests: 10,
        cost: 0.34,
        withoutSubscriptions: null,
      });
      expect(detail.callCount).to.equal(0);
      let release!: () => void;
      const gate = new Promise<void>((resolve) => (release = resolve));
      detail.callsFake(async () => {
        await gate;
        return priced();
      });
      const button = tooltip.querySelector('button');
      try {
        button.focus();
        await waitUntil(() => detail.called);
        expect(button.getAttribute('aria-label')).to.include(
          'Loading estimate'
        );
        const params = new URL(detail.firstCall.args[0], location.href)
          .searchParams;
        expect(params.get('start_date')).to.equal(
          gatewaySummaryResponse.period_start
        );
        expect(params.get('end_date')).to.equal(
          gatewaySummaryResponse.period_end
        );
        tooltip.dispatchEvent(new CustomEvent('sl-show'));
        release();
        await waitUntil(() =>
          button.title.includes('$2.34 without subscriptions')
        );
        expect(button.getAttribute('aria-label')).to.equal(button.title);
        expect(tooltip.querySelector('button')).to.equal(button);
        expect(
          element['inventoryUserRows'][0].withoutSubscriptions?.text
        ).to.equal('$2.34');
        button.dispatchEvent(
          new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })
        );
        await waitUntil(() => !tooltip.open);
        expect(detail.callCount).to.equal(1);
      } finally {
        release();
      }
    });

    for (const [covered, figure] of [
      [4, '≥ $2.34 without subscriptions'],
      [0, 'Unknown without subscriptions'],
    ] as const) {
      it(`keeps Inventory coverage explicit with ${covered} priced requests`, async () => {
        const { element, tooltip, detail, priced } = await deferredSpend();
        const data = await priced().json();
        data.usage_by_agent[0].subscription_usage.covered_requests = covered;
        detail.resolves(new Response(JSON.stringify(data)));
        const button = tooltip.querySelector('button');
        button.click();
        await waitUntil(() => button.title.includes(figure));
        expect(button.getAttribute('aria-label')).to.include(figure);
        expect(element['inventoryAgentRows'][0].cost).to.equal(0.34);
      });
    }

    it('waits for the refreshed Inventory before pricing an open tooltip', async () => {
      const { element, tooltip, detail, priced } = await deferredSpend();
      let release!: () => void;
      agentUsageGate = new Promise<void>((resolve) => (release = resolve));
      gatewaySummaryResponse.period_end = '2026-03-31T12:00:00Z';
      detail.callsFake(async () => priced());
      try {
        const refreshed = element['fetchAgentUsage'](
          element['getGatewayStartDate'](),
          element['gatewayTimeRange']
        );
        await element.updateComplete;
        await tooltip.show();
        expect(detail.called).to.be.false;
        release();
        await refreshed;
        await waitUntil(() => detail.called);
        expect(
          new URL(detail.firstCall.args[0], location.href).searchParams.get(
            'end_date'
          )
        ).to.equal(gatewaySummaryResponse.period_end);
        expect(detail.callCount).to.equal(1);
      } finally {
        release();
      }
    });

    it('retries Inventory pricing on another tap and clears spend on denial', async () => {
      const { element, tooltip, detail } = await deferredSpend();
      detail.onFirstCall().resolves(new Response('{}', { status: 500 }));
      detail.onSecondCall().resolves(
        new Response(
          JSON.stringify({
            detail: { code: 'analytics_history_unavailable' },
          }),
          { status: 403 }
        )
      );
      const button = tooltip.querySelector('button');
      button.click();
      await waitUntil(() => button.title.includes('Reopen to retry'));
      expect(element['inventoryAgentRows'][0].cost).to.equal(0.34);
      await tooltip.hide();
      button.click();
      await waitUntil(() => !element['inventoryAgentUsage']);
      expect(detail.callCount).to.equal(2);
      expect(element['snapshots'].agentUsage).to.be.undefined;
    });

    it('updates both Inventory figures when a rolling plan cutoff advances', async () => {
      const { element, tooltip, detail, priced } = await deferredSpend();
      const narrowed = await priced().json();
      narrowed.period_start = '2026-03-02T00:00:00Z';
      narrowed.usage_by_agent[0].estimated_cost = 0.1;
      detail.resolves(new Response(JSON.stringify(narrowed)));
      tooltip.querySelector('button').click();
      await waitUntil(() => element['inventoryAgentRows'][0].cost === 0.1);
      expect(
        element['inventoryAgentRows'][0].withoutSubscriptions?.text
      ).to.equal('$2.10');
    });

    it('drops pending Inventory pricing on a login change', async () => {
      const { element, tooltip, detail, priced } = await deferredSpend();
      let release!: () => void;
      const gate = new Promise<void>((resolve) => (release = resolve));
      detail.callsFake(async () => {
        await gate;
        return priced();
      });
      try {
        tooltip.querySelector('button').click();
        await waitUntil(() => detail.called);
        profileAccount = 'different-account';
        localStorage.setItem('accessToken', 'other-reader');
        invalidateApiCaches();
        release();
        await element['snapshotScope'];
        await element.updateComplete;
        expect(element['inventoryAgentUsage']).to.be.undefined;
      } finally {
        release();
      }
    });

    it('discards late Inventory estimates after a range change', async () => {
      const { element, tooltip, detail, priced } = await deferredSpend();
      let release!: () => void;
      const gate = new Promise<void>((resolve) => (release = resolve));
      detail.callsFake(async () => {
        await gate;
        return priced();
      });
      try {
        tooltip.querySelector('button').click();
        await waitUntil(() => detail.called);
        ++element['rangeRevision'];
        release();
        await waitUntil(() => !element['estimateRequest']);
        expect(element['inventoryAgentRows'][0].withoutSubscriptions).to.be
          .null;
      } finally {
        release();
      }
    });

    it('keeps model counts but no legacy spend without the current grant', async () => {
      mePermissions = ['view_ai_models'];
      const element = await mountLoaded();
      expect(element['inventoryModelRows'][0]).to.include({
        requests: 10,
        tokens: 1000,
        cost: null,
        costWithheld: true,
      });
    });

    it('hides legacy model spend after a breakdown refusal', async () => {
      const element = await mountLoaded();
      expect(element['inventoryModelRows'][0].cost).to.equal(5.5);
      denyModelBreakdown = true;
      await element['fetchGatewayBreakdown'](element['getGatewayStartDate']());
      expect(element['inventoryModelRows'][0]).to.include({
        requests: 10,
        cost: null,
        costWithheld: true,
      });
    });

    it('drops both configured and alias spend on a later model refusal', async () => {
      const element = await mountLoaded();
      expect(element['inventoryModelRows'][0].cost).to.equal(5.5);
      const summary = element['gatewaySummary']!;
      element['gatewaySummary'] = {
        ...summary,
        usage_by_model: [
          {
            ...summary.usage_by_model[0],
            ai_model_id: 'retired',
            model_alias: 'retired',
            estimated_cost: 9.99,
          },
        ],
      };
      aiModelsOverviewResponse.cost_withheld = true;
      await element['fetchModelUsage'](element['getGatewayStartDate']());
      const rows = element['inventoryModelRows'];
      expect(rows).to.have.length(2);
      expect(rows.map((row) => row.cost)).to.eql([null, null]);
      expect(rows[0].requests).to.equal(10);
    });

    it('reads each tab from a fetch the page already made', async () => {
      const element = await mountLoaded();

      const agents = element['inventoryAgentRows'];
      expect(agents[0].name).to.equal('Ops Agent');
      // Range numbers, from the gateway breakdown, not the agent's lifetime.
      expect(agents[0].requests).to.equal(8);
      expect(agents[0].cost).to.equal(4.2);
      expect(agents[0].modelAlias).to.equal('gpt-5.4');

      const flows = element['inventoryFlowRows'];
      expect(flows[0].name).to.equal('Refund Assistant');
      expect(flows[0].runs).to.equal(1);
      expect(flows[0].failed).to.equal(1);
      expect(flows[0].lastRun.id).to.equal('execution-1');

      const models = element['inventoryModelRows'];
      expect(models[0].alias).to.equal('OpenAI GPT-5.4');
      expect(models[0].provider).to.equal('openai');
      // Numbers come from the one batch overview call, joined on the model
      // id, so a model whose gateway alias differs from its name is no
      // longer reported as idle beside a phantom row for the alias.
      expect(models[0].requests).to.equal(10);
      expect(models[0].tokens).to.equal(1000);
      expect(models[0].cost).to.equal(5.5);
      expect(models.length).to.equal(1);

      const tools = element['inventoryToolRows'].map(
        (row: { name: string; server: string }) => `${row.name} (${row.server})`
      );
      expect(tools).to.eql([
        'verify_refund_eligibility (builtin)',
        'refund_order (Example MCP Server)',
      ]);
    });

    it('distinguishes omitted tool counts from a measured zero', async () => {
      const element = await mountLoaded();
      const summary = element['gatewaySummary']!;
      element['gatewaySummary'] = {
        ...summary,
        usage_by_tool: [],
        tool_invocations_truncated: true,
      };
      expect(element['inventoryToolRows'][0].calls).to.equal(null);
      expect(element['inventoryToolRows'][0].failed).to.equal(null);
      element['gatewaySummary'] = {
        ...element['gatewaySummary'],
        tool_invocations_truncated: false,
      };
      expect(element['inventoryToolRows'][0].calls).to.equal(0);
    });

    it('keeps Inventory identities and skips another range’s cached usage', async () => {
      localStorage.setItem('overview_usage_range', 'last-24h');
      const first = await mountLoaded();
      expect(first['inventoryModelRows'][0].requests).to.equal(10);
      first.remove();

      let release!: () => void;
      const gate = new Promise<void>((resolve) => (release = resolve));
      aiModelsGate = overviewGate = breakdownGate = pulseGate = gate;
      localStorage.setItem('overview_usage_range', 'last-30');
      try {
        const restored = await mountDashboard();
        await waitUntil(() => restored['snapshots'].models !== undefined);
        expect(restored['inventoryModelRows'][0].alias).to.equal(
          'OpenAI GPT-5.4'
        );
        expect(restored['snapshots'].modelUsage).to.be.undefined;
        expect(restored['snapshots'].usage).to.be.undefined;
        expect(restored['snapshots'].agentUsage).to.be.undefined;
        expect(restored['snapshots'].pulse).to.be.undefined;
        expect(restored['modelUsagePending']).to.be.true;
      } finally {
        release();
      }
    });

    it('hides old-range spend while loading and after a failed range refresh', async () => {
      const element = await mountLoaded();
      let release!: () => void;
      const failureGate = new Promise<void>((resolve) => {
        release = resolve;
      });
      fetchStub
        .withArgs(
          sinon.match(
            (url: string) =>
              url.includes('include_breakdown=true') ||
              url.startsWith('/api/v1/ai-models/overview/usage')
          )
        )
        .callsFake(async () => {
          await failureGate;
          return new Response('', { status: 500 });
        });
      const inventory = element.shadowRoot!.querySelector(
        'inventory-card'
      ) as any;
      element
        .shadowRoot!.querySelector('usage-card')!
        .dispatchEvent(
          new CustomEvent('range-change', { detail: { value: 'day' } })
        );
      await waitUntil(() => element['fetchingUsageBreakdown']);
      await element.updateComplete;
      await inventory.updateComplete;
      expect(inventory.rangeLabel).to.equal('24h');
      expect(
        inventory.shadowRoot.querySelector('[data-label="Spend"]').textContent
      ).not.to.contain('$4.20');
      expect(inventory.usageLoading).to.equal(true);
      release();
      await waitUntil(() => !element['refreshInFlight']);
      await element.updateComplete;
      await inventory.updateComplete;
      expect(inventory.usageLoading).to.equal(false);
      expect(
        inventory.shadowRoot
          .querySelector('[data-label="Spend"]')
          .textContent.trim()
      ).to.equal('—');
      inventory.tab = 'models';
      await inventory.updateComplete;
      expect(
        inventory.shadowRoot
          .querySelector('[data-label="Spend"]')
          .textContent.trim()
      ).to.equal('—');
    });

    it('restates the Usage card range on the Inventory, which has no select', async () => {
      const element = await mountLoaded();
      const inventory = element.shadowRoot!.querySelector(
        'inventory-card'
      ) as any;
      // One range control on the page (DESIGN.md): the Usage card's.
      expect(inventory.shadowRoot!.querySelector('time-range-select')).to.not
        .exist;
      const usage = element.shadowRoot!.querySelector('usage-card') as any;
      usage.dispatchEvent(
        new CustomEvent('range-change', {
          detail: { value: 'today' },
          bubbles: true,
          composed: true,
        })
      );
      await element.updateComplete;
      await inventory.updateComplete;
      expect(element['gatewayTimeRange']).to.equal('today');
      expect(inventory.timeRange).to.equal('today');
      expect(
        inventory.shadowRoot!.querySelector('.range-label')!.textContent.trim()
      ).to.equal('Today');
    });

    it('ignores a breakdown and model overview completed after the range changes', async () => {
      const element = await mountLoaded();
      let release!: () => void;
      breakdownGate = new Promise<void>((resolve) => {
        release = resolve;
      });
      overviewGate = breakdownGate;
      const originalSummary = element['gatewaySummary'];
      const originalModels = element['aiModelOverview'];
      const pending = element['refreshUsageBreakdown'](
        element['getGatewayStartDate']()
      );
      element['gatewayTimeRange'] = 'last-24h';
      release();
      await pending;
      expect(element['gatewaySummary']).to.equal(originalSummary);
      expect(element['aiModelOverview']).to.equal(originalModels);
    });

    it('carries the original range into deferred requests after a slow first wave', async () => {
      const element = await mountLoaded();
      let release!: () => void;
      summaryGate = new Promise<void>((resolve) => {
        release = resolve;
      });
      const pending = element['fetchDashboardData']({
        preserveLoadingState: true,
      });
      element['gatewayTimeRange'] = 'last-24h';
      release();
      await pending;
      expect(element['gatewayUsageRange']).to.equal('this-month');
      expect(element['modelUsageRange']).to.equal('this-month');
      await element.updateComplete;
      const inventory = element.shadowRoot!.querySelector(
        'inventory-card'
      ) as any;
      expect(inventory.usageAvailable).to.equal(false);
      expect(inventory.modelUsageAvailable).to.equal(false);
    });

    it('does not reuse provenance after a lightweight summary replaces another range', async () => {
      const element = await mountLoaded();
      element['gatewayTimeRange'] = 'last-24h';
      gatewaySummaryResponse = {
        ...gatewaySummaryResponse,
        usage_by_session: [],
        usage_by_model: [],
        usage_by_flow: [],
        usage_by_tool: [],
      };
      await element['refreshGatewayFold']();
      expect(element['gatewayUsageRange']).to.equal(null);
      element['gatewayTimeRange'] = 'last-30';
      await element.updateComplete;
      const inventory = element.shadowRoot!.querySelector(
        'inventory-card'
      ) as any;
      await inventory.updateComplete;
      expect(inventory.usageAvailable).to.equal(false);
      expect(
        inventory.shadowRoot
          .querySelector('[data-label="Spend"]')
          .textContent.trim()
      ).to.equal('—');
    });

    it('does not expose old alias costs when model usage arrives before the new breakdown', async () => {
      const element = await mountLoaded();
      element['gatewaySummary'] = {
        ...element['gatewaySummary']!,
        usage_by_model: [
          {
            ...gatewaySummaryResponse.usage_by_model[0],
            ai_model_id: null,
            model_alias: 'retired-model',
          },
        ],
      };
      element['gatewayTimeRange'] = 'last-24h';
      await element['fetchModelUsage'](element['getGatewayStartDate']());
      expect(
        element['inventoryModelRows'].map((row) => row.alias)
      ).not.to.contain('retired-model');
    });

    it('keeps same-range usage during refresh but clears it on a successful empty breakdown', async () => {
      const element = await mountLoaded();
      let release!: () => void;
      breakdownGate = new Promise<void>((resolve) => {
        release = resolve;
      });
      const pending = element['refreshUsageBreakdown'](
        element['getGatewayStartDate']()
      );
      await element.updateComplete;
      const inventory = element.shadowRoot!.querySelector(
        'inventory-card'
      ) as any;
      await inventory.updateComplete;
      expect(inventory.usageLoading).to.equal(false);
      expect(
        inventory.shadowRoot.querySelector('[data-label="Spend"]').textContent
      ).to.contain('$4.20');
      gatewaySummaryResponse = {
        ...gatewaySummaryResponse,
        usage_by_session: [],
        usage_by_model: [],
        usage_by_flow: [],
        usage_by_tool: [],
        usage_by_agent: [],
      };
      release();
      await pending;
      await element.updateComplete;
      await inventory.updateComplete;
      expect(
        inventory.shadowRoot.querySelector('[data-label="Spend"]').textContent
      ).to.contain('$0.00');
    });

    const flowRequests = () =>
      fetchStub
        .getCalls()
        .map((call) => new URL(String(call.args[0]), location.origin))
        .filter((url) =>
          url.searchParams.getAll('breakdown').includes('flows')
        );

    it('defers flow spend until Flows opens and shares it across tab switches', async () => {
      const element = await mountLoaded();
      const inventory = element.shadowRoot!.querySelector('inventory-card')!;
      await waitUntil(() => inventory.flowToolUsageAvailable === true);
      expect(flowRequests()).to.have.length(0);
      let release!: (response: Response) => void;
      flowAnswer = new Promise((resolve) => (release = resolve));
      try {
        inventory['selectTab']('flows');
        await waitUntil(() => flowRequests().length === 1);
        const query = flowRequests()[0].searchParams;
        expect(query.getAll('breakdown')).to.deep.equal(['flows']);
        expect(query.get('attributed_flows_only')).to.equal('true');
        expect(inventory.usageLoadingFlowCost).to.equal(true);
        expect(inventory.usageLoadingTools).to.equal(false);
        inventory['selectTab']('tools');
        await inventory.updateComplete;
        inventory['selectTab']('flows');
        await inventory.updateComplete;
        expect(flowRequests()).to.have.length(1);
      } finally {
        release(new Response('{}', { status: 503 }));
      }
      await waitUntil(() => !inventory.usageLoadingFlowCost);
      expect(inventory.flowCostAvailable).to.equal(false);
      expect(
        inventory
          .shadowRoot!.querySelector('[data-label="Spend"]')
          ?.textContent?.trim()
      ).to.equal('—');
    });

    it('drops old range responses and clears saved flow spend after denial', async () => {
      localStorage.setItem('overview_inventory_tab', 'flows');
      let release!: (response: Response) => void;
      flowAnswer = new Promise((resolve) => (release = resolve));
      const element = await mountLoaded();
      const inventory = element.shadowRoot!.querySelector('inventory-card')!;
      await waitUntil(() => flowRequests().length === 1);
      const old = flowRequests()[0].searchParams.get('start_date');
      gatewaySummaryResponse.usage_by_flow = [
        { flow_id: 'flow-1', estimated_cost: 3 },
      ];
      flowAnswer = null;
      element['gatewayTimeRange'] = 'last-7';
      element['changeUsageRange']();
      await waitUntil(() => element['inventoryFlowRows'][0]?.cost === 3);
      expect(flowRequests()).to.have.length(2);
      expect(flowRequests()[1].searchParams.get('start_date')).not.to.equal(
        old
      );
      release(
        new Response(
          JSON.stringify({
            usage_by_flow: [{ flow_id: 'flow-1', estimated_cost: 99 }],
          })
        )
      );
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(element['inventoryFlowRows'][0].cost).to.equal(3);
      flowAnswer = Promise.resolve(new Response('{}', { status: 403 }));
      await element['refreshUsageBreakdown'](element['getGatewayStartDate']());
      await waitUntil(() => !inventory.flowCostAvailable);
      expect(element['inventoryFlowCosts']).to.equal(undefined);
      expect(inventory.flowToolUsageAvailable).to.equal(true);
    });

    it('retires a pending flow read when the account breakdown is refused', async () => {
      localStorage.setItem('overview_inventory_tab', 'flows');
      let release!: (response: Response) => void;
      flowAnswer = new Promise((resolve) => (release = resolve));
      const element = await mountLoaded();
      await waitUntil(() => flowRequests().length === 1);
      denyModelBreakdown = true;
      await element['fetchGatewayBreakdown'](element['getGatewayStartDate']());
      release(
        new Response(
          JSON.stringify({
            usage_by_flow: [{ flow_id: 'flow-1', estimated_cost: 99 }],
          })
        )
      );
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(element['inventoryFlowCosts']).to.equal(undefined);
    });

    it('does not request flow spend with a narrowed cost permission', async () => {
      const element = await mountLoaded();
      element['permissions'] = ['view_flows'];
      const inventory = element.shadowRoot!.querySelector('inventory-card')!;
      inventory['selectTab']('flows');
      await inventory.updateComplete;
      expect(flowRequests()).to.have.length(0);
      expect(element['inventoryFlowCosts']).to.equal(undefined);
    });

    it('restores a saved Flows tab and ignores a legacy unassigned bucket', async () => {
      localStorage.setItem('overview_inventory_tab', 'flows');
      gatewaySummaryResponse.usage_by_flow = [
        { flow_id: null, estimated_cost: 300 },
        {
          flow_id: 'flow-1',
          estimated_cost: 2.5,
          token_usage: { total_tokens: 100 },
        },
      ];
      const element = await mountLoaded();
      await waitUntil(() => element['inventoryFlowRows'][0]?.cost === 2.5);
      const urls = fetchStub
        .getCalls()
        .map((call) => String(call.args[0]))
        .filter((url) => url.includes('attributed_flows_only=true'));
      expect(urls).to.have.length(1);
      expect(urls[0]).to.include('breakdown=flows');
      expect(element['inventoryFlowRows']).to.have.length(1);
      expect(element['inventoryFlowRows'][0]).to.include({
        id: 'flow-1',
        cost: 2.5,
      });
      expect(element['inventoryFlowRows'][0].tokenUsage?.total_tokens).to.equal(
        100
      );
      expect(element['gatewaySummary']?.estimated_cost).to.equal(
        gatewaySummaryResponse.estimated_cost
      );
    });

    it('counts flow runs in the range the $ est. column already covers', async () => {
      // Two runs of the same flow: one this morning, one last quarter. The
      // spend column is range-scoped, so the run counts beside it must be.
      flowExecutionsResponse = [
        {
          id: 'execution-1',
          flow_id: 'flow-1',
          flow_name: 'Refund Assistant',
          status: 'FAILED',
          start_time: new Date(Date.now() - 3600 * 1000).toISOString(),
          end_time: null,
          error_message: 'Provider timeout',
        },
        {
          id: 'execution-old',
          flow_id: 'flow-1',
          flow_name: 'Refund Assistant',
          status: 'FAILED',
          start_time: new Date(Date.now() - 120 * 86400000).toISOString(),
          end_time: null,
          error_message: 'Ancient history',
        },
      ];
      const element = await mountLoaded();

      const flows = element['inventoryFlowRows'];
      expect(flows[0].runs).to.equal(1);
      expect(flows[0].failed).to.equal(1);
      expect(flows[0].lastRun.id).to.equal('execution-1');
      expect(element['flowRunsCapped']).to.be.false;
      const inventory = element.shadowRoot?.querySelector(
        'inventory-card'
      ) as any;
      expect(inventory.flowRunsCapped).to.be.false;
    });

    it('leaves a flow whose runs all predate the range at zero', async () => {
      flowExecutionsResponse = [
        {
          id: 'execution-old',
          flow_id: 'flow-1',
          flow_name: 'Refund Assistant',
          status: 'SUCCEEDED',
          start_time: new Date(Date.now() - 120 * 86400000).toISOString(),
          end_time: null,
          error_message: null,
        },
      ];
      const element = await mountLoaded();

      const flows = element['inventoryFlowRows'];
      expect(flows.length).to.equal(1);
      expect(flows[0].runs).to.equal(0);
      expect(flows[0].lastRun).to.equal(null);
    });

    it('flags the 100-run cap when the page never reached the range floor', async () => {
      flowExecutionsResponse = Array.from({ length: 100 }, (_, index) => ({
        id: `execution-${index}`,
        flow_id: 'flow-1',
        flow_name: 'Refund Assistant',
        status: index === 0 ? 'FAILED' : 'SUCCEEDED',
        start_time: new Date(Date.now() - (index + 1) * 60000).toISOString(),
        end_time: null,
        error_message: null,
      }));
      const element = await mountLoaded();

      expect(element['flowRunsCapped']).to.be.true;
      const inventory = element.shadowRoot?.querySelector(
        'inventory-card'
      ) as any;
      expect(inventory.flowRunsCapped).to.be.true;
    });

    it('lists the teammates without waiting for the tools request', async () => {
      // Users used to share one Promise.all with MCP servers, tools, models
      // and API keys, so a slow models call held back names that had already
      // arrived. Hold the models and the Users tab must still fill.
      let releaseModels = () => {};
      aiModelsGate = new Promise<void>((resolve) => {
        releaseModels = resolve;
      });

      const element = await mountDashboard();
      element['userManagementEnabled'] = true;
      await waitUntil(
        () => element['accountUsers'].length > 0,
        'users did not arrive on their own'
      );

      expect(element['fetchingUsers'], 'users request finished').to.be.false;
      expect(element['fetchingModels'], 'models still in flight').to.be.true;
      expect(element['inventoryUserRows'][0].name).to.exist;

      releaseModels();
      await waitUntil(
        () => !element['fetchingModels'],
        'models list did not finish'
      );
    });

    it('fills Flow and Tool usage while agent attribution is pending', async () => {
      let releaseAgents = () => {};
      agentUsageGate = new Promise<void>((resolve) => {
        releaseAgents = resolve;
      });
      try {
        const element = await mountDashboard();
        const inventory = element.shadowRoot!.querySelector('inventory-card')!;
        await waitUntil(
          () =>
            element['fetchingAgentUsage'] &&
            inventory.flowToolUsageAvailable === true
        );
        expect(inventory.usageAvailable).to.be.false;
        expect(inventory.usageLoading).to.be.true;
        expect(inventory.usageLoadingFlowCost).to.be.false;
        expect(inventory.usageLoadingTools).to.be.false;
        releaseAgents();
        await waitUntil(() => inventory.usageAvailable);
        expect(inventory.usageLoading).to.be.false;
      } finally {
        releaseAgents();
      }
    });

    it('skeletons the usage columns until the breakdown lands', async () => {
      let releaseBreakdown = () => {};
      breakdownGate = new Promise<void>((resolve) => {
        releaseBreakdown = resolve;
      });
      // No breakdown in hand from an earlier pass: the columns have nothing
      // true to show, which is what the skeleton says.
      gatewaySummaryResponse.usage_by_session = [];
      gatewaySummaryResponse.usage_by_model = [];

      const element = await mountDashboard();
      await waitUntil(() => !element['loading'], 'first pass did not finish');
      await element.updateComplete;

      const inventory = element.shadowRoot?.querySelector(
        'inventory-card'
      ) as any;
      expect(element['fetchingUsageBreakdown']).to.be.true;
      expect(inventory.usageLoading, 'card waiting on usage').to.be.true;

      releaseBreakdown();
      await waitUntil(
        () => !element['fetchingUsageBreakdown'],
        'breakdown did not land'
      );
      await element.updateComplete;
      await inventory.updateComplete;
      expect(inventory.usageLoading).to.be.false;
    });

    it('renders inventory rows before usage arrives and fills cells without re-skeletoning rows', async () => {
      let releaseBreakdown = () => {};
      breakdownGate = new Promise<void>((resolve) => {
        releaseBreakdown = resolve;
      });
      let releaseOverview = () => {};
      overviewGate = new Promise<void>((resolve) => {
        releaseOverview = resolve;
      });
      let releaseExecutions = () => {};
      executionsGate = new Promise<void>((resolve) => {
        releaseExecutions = resolve;
      });
      gatewaySummaryResponse.usage_by_session = [];
      gatewaySummaryResponse.usage_by_model = [];
      gatewaySummaryResponse.usage_by_tool = [];
      gatewaySummaryResponse.usage_by_flow = [];

      const element = await mountDashboard();
      await waitUntil(() => !element['loading'], 'fold never finished');
      await waitUntil(
        () =>
          !element['fetchingAgents'] &&
          !element['fetchingFlows'] &&
          !element['fetchingModels'] &&
          !element['fetchingTools'],
        'identity lists never landed'
      );
      await element.updateComplete;

      const inventory = element.shadowRoot?.querySelector(
        'inventory-card'
      ) as any;
      await inventory.updateComplete;

      expect(element['inventoryAgentRows'][0].name).to.equal('Ops Agent');
      expect(element['inventoryFlowRows'][0].name).to.equal('Refund Assistant');
      expect(element['inventoryModelRows'][0].alias).to.equal('OpenAI GPT-5.4');
      expect(
        element['inventoryToolRows'].map((row: any) => row.name)
      ).to.include('verify_refund_eligibility');

      expect(inventory.usageLoading, 'agents usage still pending').to.be.true;
      expect(inventory.usageLoadingFlows, 'flows usage still pending').to.be
        .true;
      expect(inventory.usageLoadingModels, 'models usage still pending').to.be
        .true;

      const agentRow = inventory.shadowRoot?.querySelector('tbody tr');
      expect(agentRow?.textContent).to.contain('Ops Agent');
      expect(agentRow?.querySelector('.skeleton-row')).to.not.exist;
      expect(
        agentRow?.querySelectorAll('sl-skeleton').length
      ).to.be.greaterThan(0);

      releaseExecutions();
      releaseOverview();
      releaseBreakdown();
      await waitUntil(
        () =>
          !element['fetchingUsageBreakdown'] &&
          !element['fetchingModelUsage'] &&
          !element['fetchingFlowUsage'],
        'usage never landed'
      );
      await element.updateComplete;
      await inventory.updateComplete;

      expect(inventory.usageLoading).to.be.false;
      expect(inventory.usageLoadingFlows).to.be.false;
      expect(inventory.usageLoadingModels).to.be.false;
      const filled = inventory.shadowRoot?.querySelector('tbody tr');
      expect(filled?.textContent).to.contain('Ops Agent');
      expect(filled?.querySelector('sl-skeleton')).to.not.exist;
      expect(
        inventory.shadowRoot?.querySelectorAll('.skeleton-row').length
      ).to.equal(0);
    });

    it('shows next steps only after a resolved empty inventory', async () => {
      agentsResponse = { ...agentsResponse, total: 0, items: [] };
      budgetPoliciesResponse = [];
      toolsResponse = toolsResponse.map((tool: any) => ({
        ...tool,
        is_enabled: true,
        approval_workflow_id: null,
      }));
      let releaseTools = () => {};
      toolsGate = new Promise<void>((resolve) => {
        releaseTools = resolve;
      });

      const element = await mountDashboard();
      await waitUntil(() => !element['loading'], 'fold never finished');
      await element.updateComplete;
      expect(hasNextSteps(element), 'hidden while the tools list is unanswered')
        .to.be.false;

      releaseTools();
      await settleNextSteps(element);
      const card = nextStepsOf(element);
      expect(card, 'checklist after a resolved empty inventory').to.exist;
      expect(card.shadowRoot.textContent).to.contain('Onboard an agent');
    });

    it('keeps the first-paint budget with one shared extension read', async () => {
      deliveryReportsResponse = [
        {
          id: 'report-1',
          started_at: new Date().toISOString(),
          projects: ['Example Project'],
          proposals: [
            {
              key: 'follow_up:0',
              kind: 'follow_up',
              title: 'Review tests',
              reason: 'Missing coverage',
              stale_reason: null,
              unconfirmed: false,
            },
          ],
          fingerprint: 'pending-proposal-1',
        },
      ];
      const element = await mountDashboard();
      await waitUntil(
        () =>
          element['attentionInputs'] != null &&
          !element['fetchingMCPAndTools'] &&
          !element['fetchingTools'] &&
          !element['fetchingModels'] &&
          !element['fetchingFlows'],
        'cold load never finished'
      );

      // Same filter the report quotes next to the 30 from code reading.
      // Exclude the feed's audit reads and the invite dialog's team and
      // role reads. Overview owns /users, counted separately in the
      // realtime subscription test. The 30 includes three page audit-logs this
      // filter drops, so the measured set is 27. /ai-models is the
      // Inventory list once; preloop-deploy-wizard does not mount on
      // an onboarded account. The Attention inputs also read
      // /policies/notices/summary once (#959) and spend outlier
      // findings once (#960), so the set is 29. The Usage card's chart
      // reads /cost/timeseries once (#1610): 30. Generic plugin Attention
      // adds one shared /attention/extension-items read (#1821): 31.
      // Pending delivery reports ride in that same response.
      // Fleet activity and Delivery share one /overview/pulse read, and
      // Compliance reuses the extension state counts and discovered
      // agents routes of Settings > Compliance and Agents: 34. Next steps
      // reads the user's guide state once (GET /guide/me): 35. The
      // classifier-unavailable cards read /policies/classifiers/status
      // once (#2760): 36. Independent agent attribution adds one: 37.
      // The flow governor's active holds feed one attention rule (#2542):
      // 38. Policy managers also read the pending proposal queue once: 39.
      // Summaries that turned themselves off are one attention rule, read
      // from /runtime-sessions/settings/summaries: 40.
      const pageUrls = fetchStub
        .getCalls()
        .map((call) => String(call.args[0]))
        .filter(
          (url) =>
            !url.startsWith('/api/v1/audit-logs') &&
            !url.startsWith('/api/v1/teams') &&
            !url.startsWith('/api/v1/roles') &&
            !url.startsWith('/api/v1/users')
        );
      const proposals = '/api/v1/policies/proposals?offset=0&decidable=true';
      expect(pageUrls.filter((url) => url === proposals)).to.have.length(1);
      expect(pageUrls.length, pageUrls.join('\n')).to.equal(40);
      // AC 17: one guide read, and a cold load with an empty browser writes
      // nothing.
      expect(
        pageUrls.filter((url) => url === '/api/v1/guide/me').length
      ).to.equal(1);
      expect(
        fetchStub
          .getCalls()
          .filter((call) => (call.args[1] as RequestInit)?.method === 'PATCH')
          .length
      ).to.equal(0);
      expect(
        pageUrls.filter((url) =>
          url.startsWith('/api/v1/attention/extension-items')
        ).length
      ).to.equal(1);
      expect(
        pageUrls.filter((url) =>
          url.startsWith('/api/v1/delivery-reports/attention')
        )
      ).to.have.length(0);
      expect(
        element['attentionItems'].some(
          (item) =>
            item.kind === 'delivery_report' && item.title === 'Example Project'
        )
      ).to.be.true;
      expect(
        pageUrls.filter((url) => url.startsWith('/api/v1/cost/timeseries'))
          .length
      ).to.equal(1);
      expect(
        pageUrls.filter((url) =>
          url.startsWith('/api/v1/policies/notices/summary')
        ).length
      ).to.equal(1);
      expect(
        pageUrls.filter((url) =>
          url.startsWith('/api/v1/attention/spend-outliers')
        ).length
      ).to.equal(1);
      expect(
        pageUrls.filter(
          (url) => url === '/api/v1/flows' || url === '/api/v1/flows/summary'
        ).length
      ).to.equal(1);
      expect(
        pageUrls.filter(
          (url) => url === '/api/v1/tools' || url === '/api/v1/tools/summary'
        ).length
      ).to.equal(1);
      expect(
        pageUrls.filter((url) => url === '/api/v1/ai-models').length
      ).to.equal(1);
      expect(
        pageUrls.filter((url) =>
          url.startsWith('/api/v1/ai-models/overview/usage')
        ).length
      ).to.equal(1);
      // One agents list; the other two are Compliance's discovered agents
      // and extension state counts.
      expect(
        pageUrls.filter(
          (url) =>
            url.startsWith('/api/v1/agents') &&
            !url.startsWith('/api/v1/agents/discovery-')
        ).length
      ).to.equal(1);
      expect(
        element.shadowRoot?.querySelector('preloop-deploy-wizard'),
        'wizard stays unmounted on an onboarded account'
      ).to.not.exist;
    });

    it('does not clear inventory list flags when the fold fails', async () => {
      let releaseModels = () => {};
      aiModelsGate = new Promise<void>((resolve) => {
        releaseModels = resolve;
      });
      const proto = customElements.get('dashboard-view')!
        .prototype as unknown as Record<string, unknown>;
      const apply = sinon
        .stub(proto, 'applyAgentsList')
        .throws(new Error('fold boom'));
      try {
        const element = await mountDashboard();
        await waitUntil(() => element['error'] != null, 'fold never failed');
        expect(element['fetchingModels'], 'models list still in flight').to.be
          .true;
      } finally {
        apply.restore();
        releaseModels();
      }
    });

    it('shows the updating state over a range change until the new range lands', async () => {
      const element = await mountLoaded();

      const usage = element.shadowRoot?.querySelector('usage-card') as any;
      expect(usage.summary, 'a summary on screen before the change').to.exist;

      let releaseSummary = () => {};
      summaryGate = new Promise<void>((resolve) => {
        releaseSummary = resolve;
      });
      usage.dispatchEvent(
        new CustomEvent('range-change', {
          detail: { value: 'year' },
          bubbles: true,
          composed: true,
        })
      );
      await element.updateComplete;
      await usage.updateComplete;

      expect(usage.updating, 'card told it is updating').to.be.true;
      // The label names the new range at once; the old numbers give way.
      expect(usage.shadowRoot.textContent).to.contain('tokens · 1y');
      expect(usage.shadowRoot.querySelector('.primary-value')).to.not.exist;
      expect(
        usage.shadowRoot.querySelector('[data-testid="usage-value-skeleton"]')
      ).to.exist;

      summaryGate = null;
      releaseSummary();
      await waitUntil(
        () => !element['updatingUsage'],
        'the range change never settled'
      );
      await element.updateComplete;
      await usage.updateComplete;
      expect(usage.updating).to.be.false;
      expect(usage.shadowRoot.querySelector('.primary-value')).to.exist;
      localStorage.removeItem('overview_usage_range');
    });

    it('shows 30d totals while the old fold and new comparison are pending', async () => {
      const element = await mountLoaded();
      await waitUntil(() => !element['refreshInFlight']);
      const usage = element.shadowRoot!.querySelector('usage-card')!;
      const currentTotals = () =>
        usage.shadowRoot!.querySelector('.primary-value');

      let releaseOldFold = () => {};
      summaryGate = new Promise<void>((resolve) => {
        releaseOldFold = resolve;
      });
      const oldFold = element['fetchDashboardData']({
        preserveLoadingState: true,
      });
      summaryGate = null;

      let releasePrior = () => {};
      priorSummaryGate = new Promise<void>((resolve) => {
        releasePrior = resolve;
      });
      fetchStub.resetHistory();
      try {
        usage.dispatchEvent(
          new CustomEvent('range-change', {
            detail: { value: 'last-30' },
            bubbles: true,
            composed: true,
          })
        );
        await waitUntil(
          () => !element['updatingUsage'],
          '30d totals and chart should finish before either held read'
        );
        await element.updateComplete;
        await usage.updateComplete;
        expect(currentTotals()).to.exist;
        expect(usage.priorSummary).to.equal(null);
        expect(element['refreshInFlight']).to.be.true;

        releaseOldFold();
        await oldFold;
        await waitUntil(() => !element['refreshInFlight']);
        const summaryQueries = fetchStub
          .getCalls()
          .map((call) => String(call.args[0]))
          .filter((url) =>
            url.startsWith('/api/v1/account/gateway-usage/summary')
          )
          .map((url) => new URL(url, location.href).searchParams);
        expect(
          summaryQueries.filter(
            (query) => query.get('include_breakdown') === 'false'
          )
        ).to.have.length(2);
        expect(
          summaryQueries
            .find((query) => query.get('include_breakdown') === 'true')
            ?.getAll('breakdown')
        ).to.deep.equal(['models', 'tool_invocations', 'days']);
        expect(
          summaryQueries.filter(
            (query) => query.getAll('breakdown').join(',') === 'agents'
          )
        ).to.have.length(1);

        releasePrior();
        await waitUntil(() => usage.priorSummary != null);
      } finally {
        releaseOldFold();
        releasePrior();
      }
    });

    it('settles the new range when a gateway event supersedes its headline', async () => {
      const element = await mountLoaded();
      await waitUntil(() => !element['refreshInFlight']);
      const usage = element.shadowRoot!.querySelector('usage-card')!;
      let releaseHeadline = () => {};
      summaryGate = new Promise<void>((resolve) => {
        releaseHeadline = resolve;
      });
      element['topicRefreshesInFlight'].add('fleet');
      try {
        usage.dispatchEvent(
          new CustomEvent('range-change', {
            detail: { value: 'last-30' },
            bubbles: true,
            composed: true,
          })
        );
        await waitUntil(() => element['usageSeriesRange'] === 'last-30');
        expect(element['updatingUsage']).to.be.true;
        summaryGate = null;
        await element['refreshGatewayFold']();
        expect(element['updatingUsage']).to.be.false;
      } finally {
        element['topicRefreshesInFlight'].delete('fleet');
        summaryGate = null;
        releaseHeadline();
      }
    });

    it('ends three quick range changes on the last one, indicator on throughout', async () => {
      const element = await mountLoaded();
      const usage = element.shadowRoot?.querySelector('usage-card') as any;

      // A page refresh is in flight and held, as on a slow server.
      let releaseSummary = () => {};
      summaryGate = new Promise<void>((resolve) => {
        releaseSummary = resolve;
      });
      let releaseSeries = () => {};
      seriesGate = new Promise<void>((resolve) => {
        releaseSeries = resolve;
      });
      const inFlight = element['fetchDashboardData']({
        preserveLoadingState: true,
      });
      expect(element['refreshInFlight']).to.be.true;

      const pick = async (value: string) => {
        usage.dispatchEvent(
          new CustomEvent('range-change', {
            detail: { value },
            bubbles: true,
            composed: true,
          })
        );
        await element.updateComplete;
        expect(element['updatingUsage'], `updating after ${value}`).to.be.true;
      };
      await pick('this-week');
      await pick('today');
      await pick('last-7');

      // Every held response lands now. The older ranges' answers must not
      // switch the indicator off or show under the new label.
      summaryGate = null;
      releaseSummary();
      await new Promise((resolve) => setTimeout(resolve, 20));
      expect(element['updatingUsage'], 'still waiting on the 7d chart').to.be
        .true;

      seriesGate = null;
      releaseSeries();
      await inFlight;
      await waitUntil(
        () => !element['updatingUsage'],
        'the last range never settled'
      );
      await element.updateComplete;
      await usage.updateComplete;
      expect(element['gatewayTimeRange']).to.equal('last-7');
      expect(element['usageSummaryRange']).to.equal('last-7');
      expect(element['usageSeriesRange']).to.equal('last-7');
      expect(usage.timeRange).to.equal('last-7');
      expect(usage.shadowRoot.textContent).to.contain('tokens · 7d');
      expect(usage.shadowRoot.querySelector('.primary-value')).to.exist;
      const seriesUrls = fetchStub
        .getCalls()
        .map((call) => String(call.args[0]))
        .filter((url) => url.startsWith('/api/v1/cost/timeseries'));
      expect(
        seriesUrls.some((url) => url.includes('granularity=hour')),
        'Today asked for hour buckets'
      ).to.be.true;
      localStorage.removeItem('overview_usage_range');
    });

    it('opens on This month and keeps a stored range', async () => {
      localStorage.removeItem('overview_usage_range');
      const fresh = await mountDashboard();
      expect(fresh['gatewayTimeRange']).to.equal('this-month');
      fresh.remove();
      localStorage.setItem('overview_usage_range', 'last-30');
      try {
        const stored = await mountDashboard();
        expect(stored['gatewayTimeRange']).to.equal('last-30');
      } finally {
        localStorage.removeItem('overview_usage_range');
      }
    });

    it('saves a calendar range and compares it with the whole prior period', async () => {
      localStorage.removeItem('overview_usage_range');
      const element = await mountDashboard();
      await waitUntil(
        () => element['attentionInputs'] != null,
        'first pass did not finish'
      );

      fetchStub.resetHistory();
      const usage = element.shadowRoot?.querySelector('usage-card') as any;
      usage.dispatchEvent(
        new CustomEvent('range-change', {
          detail: { value: 'this-month' },
          bubbles: true,
          composed: true,
        })
      );
      await waitUntil(
        () => !element['updatingUsage'],
        'the range change never settled'
      );

      try {
        expect(element['gatewayTimeRange']).to.equal('this-month');
        expect(localStorage.getItem('overview_usage_range')).to.equal(
          'this-month'
        );
        const monthStart = new Date();
        monthStart.setDate(1);
        monthStart.setHours(0, 0, 0, 0);
        const priorStart = new Date(monthStart.getTime());
        priorStart.setMonth(priorStart.getMonth() - 1, 1);
        const summaryUrls = fetchStub
          .getCalls()
          .map((call) => String(call.args[0]))
          .filter((url) =>
            url.startsWith('/api/v1/account/gateway-usage/summary')
          )
          .map((url) => new URL(url, 'http://x').searchParams);
        expect(
          summaryUrls.some(
            (params) =>
              params.get('start_date') === priorStart.toISOString() &&
              params.get('end_date') === monthStart.toISOString()
          ),
          'prior summary asks for the whole previous month'
        ).to.be.true;
      } finally {
        localStorage.removeItem('overview_usage_range');
      }
    });

    it('reloads what the range changes and nothing else', async () => {
      const element = await mountDashboard();
      await waitUntil(
        () => element['attentionInputs'] != null,
        'first pass did not finish'
      );

      fetchStub.resetHistory();
      const usage = element.shadowRoot?.querySelector('usage-card') as any;
      usage.dispatchEvent(
        new CustomEvent('range-change', {
          detail: { value: 'year' },
          bubbles: true,
          composed: true,
        })
      );
      await waitUntil(
        () => !element['updatingUsage'] && !element['fetchingUsageBreakdown'],
        'the range change never settled'
      );
      await new Promise((resolve) => setTimeout(resolve, 50));

      const urls = fetchStub.getCalls().map((call) => String(call.args[0]));
      // The flows, the people and the tool catalogue read the same at any
      // range, so a range change does not ask for them again.
      expect(
        urls.some(
          (url) => url === '/api/v1/flows' || url === '/api/v1/flows/summary'
        )
      ).to.be.false;
      expect(
        urls.some(
          (url) => url === '/api/v1/tools' || url === '/api/v1/tools/summary'
        )
      ).to.be.false;
      expect(urls.some((url) => url.startsWith('/api/v1/users'))).to.be.false;
      // The gateway call log is scoped to the range, so it does.
      expect(
        urls.some((url) =>
          url.startsWith('/api/v1/account/gateway-usage/search')
        )
      ).to.be.true;
      expect(urls.some((url) => url.includes('include_breakdown=true'))).to.be
        .true;
    });

    it('keeps the Models tab on a skeleton until the second pass lands', async () => {
      // The models list is its own request. Hold it open after the fold
      // has cleared and the tab must still be waiting, not telling a
      // stocked account it has no models.
      let releaseModels = () => {};
      aiModelsGate = new Promise<void>((resolve) => {
        releaseModels = resolve;
      });
      // Nothing in the gateway breakdown either, so the tab has only the
      // models list to draw from.
      gatewaySummaryResponse.usage_by_model = [];

      const element = await mountDashboard();
      await waitUntil(() => !element['loading'], 'first pass did not finish');
      await element.updateComplete;

      const inventory = element.shadowRoot?.querySelector(
        'inventory-card'
      ) as any;
      expect(inventory.loadingModels, 'models tab still loading').to.be.true;
      expect(element['inventoryModelRows'].length).to.equal(0);
      inventory.shadowRoot
        ?.querySelector('sl-tab[panel="models"]')
        ?.dispatchEvent(
          new CustomEvent('sl-tab-show', {
            detail: { name: 'models' },
            bubbles: true,
            composed: true,
          })
        );
      await inventory.updateComplete;
      const midFlight = (inventory.shadowRoot?.textContent || '').replace(
        /\s+/g,
        ' '
      );
      expect(midFlight).to.not.contain('No models yet');
      expect(
        inventory.shadowRoot?.querySelectorAll('sl-skeleton').length
      ).to.be.greaterThan(0);

      releaseModels();
      await waitUntil(
        () => !element['fetchingModels'],
        'models list did not finish'
      );
      await element.updateComplete;
      await inventory.updateComplete;
      expect(inventory.loadingModels).to.be.false;
      expect(element['inventoryModelRows'][0].alias).to.equal('OpenAI GPT-5.4');
    });

    it('restores Inventory and Pulse while their live reads are held', async () => {
      const first = await mountLoaded();
      await waitUntil(() => first['currentPulse'] !== null);
      first.remove();

      let release!: () => void;
      const gate = new Promise<void>((resolve) => (release = resolve));
      aiModelsGate = overviewGate = breakdownGate = pulseGate = gate;
      try {
        const restored = await mountDashboard();
        await waitUntil(() => restored['snapshots'].pulse !== undefined);
        const inventory = restored.shadowRoot!.querySelector('inventory-card')!;
        await restored.updateComplete;
        expect(inventory.loadingModels).to.be.false;
        expect(inventory.usageLoadingModels).to.be.false;
        expect(inventory.refreshing).to.be.true;
        expect(restored['snapshots'].agentUsage).to.exist;
        const activity = restored.shadowRoot!.querySelector(
          'fleet-activity-card'
        )!;
        const delivery = restored.shadowRoot!.querySelector('delivery-card')!;
        expect(activity.refreshing).to.be.true;
        expect(delivery.refreshing).to.be.true;
        expect(restored['inventoryModelRows'][0]).to.include({
          alias: 'OpenAI GPT-5.4',
          requests: 10,
        });
        expect(restored['currentPulse']?.activity.activity_total).to.equal(3);
        expect(restored['pulseInFlight']).to.exist;

        pulseStatus = 403;
        release();
        await waitUntil(() => restored['pulseFailed']);
        await restored.updateComplete;
        expect(activity.refreshing).to.be.false;
        expect(delivery.refreshing).to.be.false;
        expect(restored['currentPulse']).to.be.null;
        expect(restored['snapshots'].pulse).to.be.undefined;
      } finally {
        release();
      }
    });

    it('drops saved agent usage when analytics history is refused', async () => {
      const first = await mountLoaded();
      expect(first['inventoryAgentUsage']).to.exist;
      first.remove();

      let release!: () => void;
      const gate = new Promise<void>((resolve) => (release = resolve));
      fetchStub
        .withArgs(
          sinon.match((url: string) => url.includes('breakdown=agents'))
        )
        .callsFake(async () => {
          await gate;
          return new Response(
            JSON.stringify({
              detail: { code: 'analytics_history_unavailable' },
            }),
            { status: 403 }
          );
        });
      try {
        const restored = await mountDashboard();
        await waitUntil(
          () =>
            restored['snapshots'].agentUsage !== undefined &&
            restored['fetchingAgentUsage']
        );
        release();
        await waitUntil(() => !restored['fetchingAgentUsage']);
        expect(restored['inventoryAgentUsage']).to.be.undefined;
      } finally {
        release();
      }
    });

    it('does not restore Overview data for a different verified account', async () => {
      const first = await mountLoaded();
      await waitUntil(() => first['currentPulse'] !== null);
      first.remove();

      profileAccount = 'another-overview-account';
      localStorage.setItem('accessToken', 'another-test-access-token');
      invalidateApiCaches();
      let release!: () => void;
      const gate = new Promise<void>((resolve) => (release = resolve));
      aiModelsGate = pulseGate = gate;
      try {
        const restored = await mountDashboard();
        await restored['snapshotScope'];
        await restored['profileReady'];
        expect(restored['inventoryModelRows']).to.be.empty;
        expect(restored['currentPulse']).to.be.null;
      } finally {
        release();
      }
    });

    it('hands the feed the context it needs to name things', async () => {
      const element = await mountLoaded();

      const feed = feedOf(element) as any;
      expect(feed.flows[0].name).to.equal('Refund Assistant');
      expect(feed.executions[0].id).to.equal('execution-1');
      expect(feed.agents[0].display_name).to.equal('Ops Agent');
      expect(feed.budgetPolicies.length).to.equal(3);
    });

    it('scrolls the side column with the page on a wide viewport', async () => {
      await setViewport({ width: 1440, height: 900 });
      try {
        const element = await mountLoaded();
        const side = element.shadowRoot?.querySelector(
          '.side-stack'
        ) as HTMLElement;
        const feed = feedOf(element) as HTMLElement & {
          updateComplete: Promise<unknown>;
        };
        await feed.updateComplete;
        const column = getComputedStyle(side);
        // A sticky, viewport-capped rail hid Activity under Usage and did
        // not move with the page scroll.
        expect(column.position).to.equal('static');
        expect(column.maxHeight).to.equal('none');
        expect(column.overflowY).to.equal('visible');
        const list = feed.shadowRoot?.querySelector('.rows') as HTMLElement;
        expect(getComputedStyle(list).maxHeight).to.equal('none');
      } finally {
        await setViewport({ width: 800, height: 600 });
      }
    });

    it('keeps Activity in the page scroll on a short wide window', async () => {
      // 1280x720 at 110% zoom, the window where a rail used to clip the feed.
      await setViewport({ width: 1164, height: 655 });
      try {
        const element = await mountLoaded();
        const side = element.shadowRoot?.querySelector(
          '.side-stack'
        ) as HTMLElement;
        const feed = feedOf(element) as HTMLElement & {
          updateComplete: Promise<unknown>;
        };
        await feed.updateComplete;
        expect(getComputedStyle(side).position).to.equal('static');
        expect(getComputedStyle(side).maxHeight).to.equal('none');
        const list = feed.shadowRoot?.querySelector('.rows') as HTMLElement;
        expect(getComputedStyle(list).maxHeight).to.equal('none');
      } finally {
        await setViewport({ width: 800, height: 600 });
      }
    });

    it('ages the Updated label instead of freezing it at "just now"', async () => {
      const element = await mountLoaded();
      const label = () =>
        (
          element.shadowRoot?.querySelector('view-header .updated-at')
            ?.textContent || ''
        )
          .replace(/\s+/g, ' ')
          .trim();
      expect(label()).to.equal('Updated just now');

      // The page has been open for four minutes and nothing has changed.
      element['lastUpdatedAt'] = new Date(Date.now() - 4 * 60000).toISOString();
      await element.updateComplete;
      const stamp = element.shadowRoot?.querySelector('relative-time-label');
      await (stamp as unknown as { updateComplete: Promise<unknown> })
        .updateComplete;
      expect(label()).to.equal('Updated 4m ago');
      expect(
        element.shadowRoot
          ?.querySelector('view-header .updated-at')
          ?.getAttribute('title')
      ).to.not.equal('Not loaded yet');
    });

    it('takes its turn when an event lands during a refresh', async () => {
      const element = await mountLoaded();
      // Hold an actual refresh so the event is guaranteed to land during
      // it, rather than depending on which initial requests are still pending.
      let releaseSummary = () => {};
      summaryGate = new Promise<void>((resolve) => {
        releaseSummary = resolve;
      });
      const refresh = element['fetchDashboardData']({
        preserveLoadingState: true,
      });
      let ran = 0;
      try {
        expect(element['refreshInFlight']).to.be.true;
        element['scheduleTopicRefresh']('gateway', async () => {
          ran += 1;
        });
        expect(element['pendingTopicRefreshes'].has('gateway')).to.be.true;
        expect(ran, 'event must wait for the current refresh').to.equal(0);
      } finally {
        // A load that has already outlasted the topic floor. The queued
        // refresh is kept, and it does not run on the debounce: that
        // second wave is the cold-load duplicate.
        element['lastFetchStartedAt'] = Date.now() - 23000;
        summaryGate = null;
        releaseSummary();
        await refresh;
      }
      expect(element['pendingTopicRefreshes'].has('gateway')).to.be.false;
      expect(element['refreshTimers']['gateway']).to.not.equal(undefined);
      expect(ran, 'trailing refresh waits out the topic floor').to.equal(0);
      window.clearTimeout(element['refreshTimers']['gateway']);
      delete element['refreshTimers']['gateway'];
    });

    it('does not repeat cold-load GETs when realtime events arrive during a slow audit read', async () => {
      // Prod shape from #1646: audit overview holds the load open, and
      // gateway_activity / budget_health / runtime_sessions land while it
      // is in flight. The queued refresh used to start the moment the
      // load ended, after each first GET had already finished.
      let releaseAudit = () => {};
      auditCountGate = new Promise<void>((resolve) => {
        releaseAudit = resolve;
      });
      const element = await mountDashboard();
      const duplicatePrefixes = [
        '/api/v1/account/gateway-usage/summary',
        '/api/v1/account/gateway-usage/rate-limits',
        '/api/v1/cost/timeseries',
        '/api/v1/agents',
        '/api/v1/runtime-sessions',
        '/api/v1/budget/policies',
      ];
      const counts = () => {
        const urls = fetchStub.getCalls().map((call) => String(call.args[0]));
        return Object.fromEntries(
          duplicatePrefixes.map((prefix) => [
            prefix,
            urls.filter((url) => url.startsWith(prefix)).length,
          ])
        );
      };
      try {
        await waitUntil(
          () => !element['fetchingAgents'] && element['refreshInFlight'],
          'fold never started'
        );
        const fire = (topic: string) => {
          const handler = subscribeStub
            .getCalls()
            .find((call) => call.args[0] === topic)?.args[1] as
            ((message: unknown) => void) | undefined;
          expect(handler, topic).to.be.a('function');
          handler?.({ type: topic });
        };
        fire('gateway_activity');
        fire('gateway_activity');
        fire('runtime_sessions');
        fire('budget_health');
        expect(element['pendingTopicRefreshes'].size).to.equal(3);
        element['lastFetchStartedAt'] = Date.now() - 23000;
      } finally {
        auditCountGate = null;
        releaseAudit();
      }

      await waitUntil(
        () => !element['refreshInFlight'],
        'slow load never finished'
      );
      const atIdle = counts();
      for (const [prefix, count] of Object.entries(atIdle)) {
        expect(count, `${prefix} was read during the load`).to.be.greaterThan(
          0
        );
      }
      await new Promise((resolve) => setTimeout(resolve, 500));
      expect(counts(), 'no second GET in the debounce after the load').to.eql(
        atIdle
      );
      expect(element['refreshTimers']['gateway']).to.not.equal(undefined);
      expect(element['refreshTimers']['fleet']).to.not.equal(undefined);
      expect(element['refreshTimers']['budget']).to.not.equal(undefined);
      for (const timer of Object.values(element['refreshTimers'])) {
        window.clearTimeout(timer);
      }
      element['refreshTimers'] = {};
    });

    it('ignores the first-wave response after disconnect and skips deferred work', async () => {
      let release!: () => void;
      summaryGate = new Promise<void>((resolve) => {
        release = resolve;
      });
      const el = await mountDashboard();
      await waitUntil(() => !el['fetchingAgents']);
      const summaryBefore = el['gatewaySummary'];
      const deferred = sinon.spy(el as any, 'fetchDeferredData');
      el.remove();
      summaryGate = null;
      release();
      await waitUntil(() => !el['refreshInFlight']);
      expect(el['gatewaySummary']).to.equal(summaryBefore);
      expect(deferred.called).to.equal(false);
      deferred.restore();
    });

    it('renders agents and approvals while gateway totals are still pending', async () => {
      let release!: () => void;
      summaryGate = new Promise<void>((resolve) => {
        release = resolve;
      });
      const el = await mountDashboard();
      try {
        await waitUntil(
          () => !el['fetchingAgents'] && !el['fetchingApprovals']
        );
        await el.updateComplete;
        expect(el['managedAgents']).to.have.length(agentsResponse.items.length);
        const inventory = el.shadowRoot!.querySelector('inventory-card') as any;
        expect(inventory.agentRows).to.have.length(agentsResponse.items.length);
        expect(el['fetchingGatewaySummary']).to.equal(true);
        const urls = fetchStub
          .getCalls()
          .map((call) => call.args[0].toString());
        expect(urls).to.include('/api/v1/flows/summary');
        expect(urls).to.include('/api/v1/tools/summary');
        expect(urls).not.to.include('/api/v1/flows');
        expect(urls).not.to.include('/api/v1/tools');
      } finally {
        summaryGate = null;
        release();
      }
      await waitUntil(() => !el['refreshInFlight']);
    });

    it('loads the fold without asking for the same thing twice', async () => {
      // Hold the deferred pass so what is counted is exactly what the reader
      // waits for before the page is usable.
      const proto = customElements.get('dashboard-view')!
        .prototype as unknown as Record<string, unknown>;
      const deferred = sinon.stub(proto, 'fetchDeferredData').resolves();
      let element: DashboardView;
      try {
        element = await mountDashboard();
        await waitUntil(() => !element['loading'], 'fold never finished');
        await waitUntil(() => deferred.called, 'deferred pass never started');
      } finally {
        deferred.restore();
      }

      const foldUrls = fetchStub
        .getCalls()
        .map((call) => String(call.args[0]))
        // The feed and the dialogs in the template are separate elements that
        // fetch their own reference data on connect; this counts the page.
        .filter(
          (url) =>
            !url.startsWith('/api/v1/audit-logs') &&
            !url.startsWith('/api/v1/teams') &&
            !url.startsWith('/api/v1/roles') &&
            !url.startsWith('/api/v1/ai-models') &&
            // Identity lists start with the fold but do not block it.
            !url.startsWith('/api/v1/flows/summary') &&
            url !== '/api/v1/flows' &&
            url !== '/api/v1/tools/summary' &&
            url !== '/api/v1/tools' &&
            // Fleet activity, Delivery and Compliance start with the fold
            // so each paints when its own read lands; they do not hold it.
            !url.startsWith('/api/v1/overview/pulse') &&
            !url.startsWith('/api/v1/agents/discovery-')
        );
      const duplicates = foldUrls.filter(
        (url, index) => foldUrls.indexOf(url) !== index
      );
      expect(duplicates, 'a URL was fetched twice before the fold').to.eql([]);
      // Eight above the fold plus the two assignment reads behind the
      // approvals card. The wave before this one took twenty three.
      expect(foldUrls.length, foldUrls.join('\n')).to.be.at.most(12);
    });

    it('answers a gateway event with five requests, not the page', async () => {
      const element = await mountLoaded();
      await waitUntil(
        () => element['attentionInputs'] != null,
        'deferred pass never finished'
      );
      const handler = subscribeStub
        .getCalls()
        .find(
          (call) =>
            call.args[0] === 'gateway_activity' &&
            call.thisValue === unifiedWebSocketManager
        )?.args[1] as (message: unknown) => void;
      expect(handler, 'nothing listens to gateway_activity').to.be.a(
        'function'
      );

      // The load's own five second grace period is what the gate reads.
      element['lastFetchStartedAt'] = Date.now() - 30000;
      fetchStub.resetHistory();
      handler({ type: 'gateway_activity' });
      // A busy agent publishes one of these per model call.
      handler({ type: 'gateway_activity' });
      handler({ type: 'gateway_activity' });
      await waitUntil(
        () => fetchStub.callCount > 0,
        'the event was never served'
      );
      await new Promise((resolve) => setTimeout(resolve, 300));

      const urls = fetchStub
        .getCalls()
        .map((call) => String(call.args[0]))
        .filter(
          (url) =>
            // The child widgets' own startup reads, which no gateway event
            // triggers: the feed fills once from audit (and asks the history
            // for a quiet account), and looks the people list up.
            !url.startsWith('/api/v1/users') &&
            !url.startsWith('/api/v1/audit-logs')
        );
      // The fold's four plus the Usage chart's series.
      expect(urls.length, urls.join('\n')).to.be.at.most(5);
      expect(urls.some((url) => url.startsWith('/api/v1/flows'))).to.be.false;
      expect(urls.some((url) => url.includes('include_breakdown=true'))).to.be
        .false;
    });

    it('derives the attention list once per set of inputs', async () => {
      const element = await mountLoaded();
      await waitUntil(
        () => element['attentionInputs'] != null,
        'deferred pass never finished'
      );

      const first = element['attentionItems'];
      // Something unrelated changes and the page renders again.
      element['showBudgetDialog'] = true;
      await element.updateComplete;
      expect(element['attentionItems']).to.equal(first);

      element['attentionInputs'] = {
        ...element['attentionInputs']!,
      };
      await element.updateComplete;
      expect(element['attentionItems']).to.not.equal(first);
    });

    it('opens the budget dialog when the feed asks for it', async () => {
      const element = await mountLoaded();

      const feed = feedOf(element)!;
      feed.dispatchEvent(
        new CustomEvent('open-budget-limits', { bubbles: true, composed: true })
      );
      await element.updateComplete;
      expect(element['showBudgetDialog']).to.be.true;
    });
  });

  describe('guide', () => {
    async function mountSettled(): Promise<DashboardView> {
      const element = await mountDashboard();
      await waitUntil(
        () => !element['loading'] && element['onboardingResolved'],
        'dashboard did not finish loading'
      );
      await settleNextSteps(element);
      return element;
    }

    function homeSession(permissions: string[]): ConsoleReadCache {
      const cache = new ConsoleReadCache({
        account: profileAccount,
        person: 'overview-user',
        effectivePerson: 'overview-user',
        scope: 'home',
        accessRevision: 'one',
      });
      setConsoleSession({ enabled: true, cache, permissions });
      return cache;
    }

    async function mountHome(): Promise<DashboardView> {
      const element = await fixture<DashboardView>(
        html`<dashboard-view briefing steps-only></dashboard-view>`
      );
      await settleNextSteps(element);
      await new Promise((resolve) => requestAnimationFrame(resolve));
      return element;
    }

    it('skips checklist reads and realtime subscriptions when Home steps are hidden', async () => {
      guideResponse = { ...guideResponse!, next_steps_hidden: true };
      mePermissions = ['view_agents', 'manage_agents', 'view_cost'];
      homeSession(mePermissions);
      const element = await fixture<DashboardView>(
        html`<dashboard-view briefing steps-only></dashboard-view>`
      );
      await waitUntil(() => element['guideResolved'] && !element['loading']);
      await element.updateComplete;
      expect(hasNextSteps(element)).to.be.false;
      expect(element['canOpenFleetMap']).to.be.true;
      const paths = fetchStub
        .getCalls()
        .map((call) => new URL(String(call.args[0]), location.origin).pathname);
      for (const path of [
        'agents',
        'flows/summary',
        'flows/executions',
        'tools/summary',
        'mcp-servers',
        'budget/policies',
        'users',
      ]) {
        expect(paths, path).not.to.include('/api/v1/' + path);
      }
      expect(
        subscribeStub.getCalls().map((call) => call.args[0])
      ).not.to.include('managed_agents');
    });

    it('loads only checklist inputs at /console and keeps guide topics live', async () => {
      const url = location.href;
      history.replaceState(history.state, '', '/console');
      mePermissions = ['manage_agents', 'view_cost'];
      homeSession(mePermissions);
      try {
        const element = await mountHome();
        expect(stepIdsOf(element)).to.include('grow-second-agent');
        const paths = fetchStub
          .getCalls()
          .map(
            (call) => new URL(String(call.args[0]), location.origin).pathname
          );
        expect(
          paths.filter((path) => path === '/api/v1/agents')
        ).to.have.length(1);
        for (const prefix of [
          'overview/',
          'account/gateway-usage/',
          'runtime-sessions',
          'audit-logs/',
          'ai-models',
          'approval-requests',
        ]) {
          expect(paths.filter((path) => path.startsWith('/api/v1/' + prefix)))
            .to.be.empty;
        }
        const topics = subscribeStub.getCalls().map((call) => call.args[0]);
        expect(topics).to.include.members([
          'managed_agents',
          'runtime_sessions',
          'flow_executions',
          'budget_health',
        ]);
        expect(topics).not.to.include('gateway_activity');
        expect(element['backgroundTimer']).to.equal(null);
      } finally {
        history.replaceState(history.state, '', url);
      }
    });

    it('skips hidden Inventory breakdowns on Home load and refresh', async () => {
      mePermissions = ['manage_agents', 'view_cost'];
      homeSession(mePermissions);
      const element = await mountHome();
      await element['refreshUsageBreakdown'](element['getGatewayStartDate']());
      const urls = fetchStub.getCalls().map((call) => String(call.args[0]));
      expect(urls.some((url) => url.includes('breakdown=agents'))).to.be.false;
      expect(urls.some((url) => url.includes('breakdown=flows'))).to.be.false;
    });

    it('keeps other Home steps when the budget list is forbidden', async () => {
      mePermissions = ['manage_agents', 'manage_budgets'];
      homeSession(mePermissions);
      budgetPoliciesDenied = true;
      const element = await mountHome();
      expect(stepIdsOf(element)).to.include('grow-second-agent');
      expect(stepIdsOf(element)).not.to.include('setup-budget');
    });

    it('drops a pinned Home budget step when management access ends', async () => {
      budgetPoliciesResponse = [];
      mePermissions = ['manage_agents', 'manage_budgets', 'view_cost'];
      homeSession(mePermissions);
      const element = await mountHome();
      expect(element['pinnedSteps'].has('setup-budget')).to.be.true;
      element['permissions'] = ['manage_agents', 'view_cost'];
      await element.updateComplete;
      await nextStepsOf(element).updateComplete;
      expect(stepIdsOf(element)).to.include('grow-second-agent');
      expect(stepIdsOf(element)).not.to.include('setup-budget');
      expect(element['pinnedSteps'].has('setup-budget')).to.be.false;
    });

    for (const change of ['refusal', 'scope', 'grant', 'profile', 'login']) {
      it(`rejects stale Home budget actions after a ${change} change`, async () => {
        mePermissions = ['view_agents', 'manage_budgets', 'view_cost'];
        const cache = homeSession(mePermissions);
        budgetPoliciesResponse.find(
          (p) => p.subject_type === 'managed_agent'
        ).current_spend_usd = 30;
        guideResponse!.delivery_report_enabled = false;
        const element = await mountHome();
        const card = nextStepsOf(element);
        card.expanded = true;
        await card.updateComplete;
        const pins = element['pinnedSteps'];
        expect(pins.has('fix-budget')).to.be.true;
        if (change === 'refusal') {
          budgetPoliciesDenied = true;
          await element['fetchBudgetSummary']();
        } else if (change === 'login') {
          localStorage.setItem('accessToken', 'other-inert');
        } else if (change === 'profile') {
          mePermissions = ['view_agents', 'view_cost'];
          invalidateUserProfileCache();
          await getUserProfile();
        } else if (change === 'grant') {
          setConsoleSession({
            enabled: true,
            cache,
            permissions: ['view_agents', 'manage_budgets'],
          });
        } else {
          homeSession(mePermissions);
        }
        element['openGuideTarget']({ action: 'open-budget-limits' });
        expect(element['showBudgetDialog']).to.be.false;
        element.requestUpdate();
        await element.updateComplete;
        await card.updateComplete;
        expect(nextStepsOf(element) === card && card.expanded).to.be.true;
        expect(pins.has('fix-budget')).to.be.false;
        expect(stepIdsOf(element)).not.to.include('fix-budget');
        expect(stepIdsOf(element)).to.include('grow-delivery-report');
        expect(guidePatches).to.be.empty;
      });
    }

    /** An account with nothing yet, so the get-started takeover shows. */
    function emptyAccount(): void {
      agentsResponse = { ...agentsResponse, total: 0, items: [] };
      flowsResponse = [];
      flowExecutionsResponse = [];
      runtimeSessionsResponse = { items: [], total: 0 };
    }

    async function mountTakeover(): Promise<{
      element: DashboardView;
      wizard: any;
    }> {
      emptyAccount();
      const element = await mountDashboard();
      await waitUntil(
        () => element.shadowRoot?.querySelector('preloop-deploy-wizard'),
        'get-started wizard never rendered'
      );
      const wizard = element.shadowRoot!.querySelector(
        'preloop-deploy-wizard'
      ) as any;
      await wizard.updateComplete;
      return { element, wizard };
    }

    function wizardOption(wizard: any, text: string): HTMLElement {
      return [
        ...wizard.shadowRoot.querySelectorAll('.wizard-option-button'),
      ].find((b: HTMLElement) => b.textContent?.includes(text)) as HTMLElement;
    }

    it('never suggests budget setup after a refused policy read', async () => {
      mePermissions = ['view_agents', 'manage_agents', 'manage_budgets'];
      budgetPoliciesDenied = true;
      const element = await mountSettled();
      expect(element['guideSteps'].map((step) => step.id)).not.to.include(
        'setup-budget'
      );
      expect(element['guideSteps'].map((step) => step.id)).not.to.include(
        'fix-budget'
      );
      expect(element['unansweredInputs'].has('budget')).to.be.false;
      expect(guidePatches).to.be.empty;
    });

    it('holds the initial checklist on a policy veto despite a cost grant', async () => {
      mePermissions = [
        'view_agents',
        'manage_agents',
        'manage_budgets',
        'view_cost',
      ];
      budgetPoliciesDenied = true;
      const element = await mountDashboard();
      await waitUntil(
        () =>
          element['unansweredInputs'].has('budget') &&
          !element['fetchingBudget'] &&
          element['onboardingResolved']
      );
      await element.updateComplete;
      expect(hasNextSteps(element)).to.be.false;
      expect(element['guideSteps'].map((step) => step.id)).not.to.include(
        'setup-budget'
      );
      expect(guidePatches).to.be.empty;
    });

    it('removes a pinned over-budget row when cost access is lost', async () => {
      budgetPoliciesResponse.find(
        (p) => p.subject_type === 'managed_agent'
      ).current_spend_usd = 30;
      mePermissions = ['view_agents', 'manage_budgets', 'view_cost'];
      guideResponse!.delivery_report_enabled = false;
      const element = await mountSettled();
      const pins = element['pinnedSteps'];
      await waitUntil(
        () => pins.has('fix-budget') && pins.has('grow-delivery-report')
      );
      expect(stepIdsOf(element)).to.include('fix-budget');
      element['permissions'] = ['view_agents', 'manage_budgets'];
      await element.updateComplete;
      await nextStepsOf(element).updateComplete;
      expect(stepIdsOf(element)).not.to.include('fix-budget');
      expect(pins.has('fix-budget')).to.be.false;
      expect(stepIdsOf(element)).to.include('grow-delivery-report');
      expect(pins.has('grow-delivery-report')).to.be.true;
      expect(guidePatches).to.be.empty;
    });

    it('retires only the budget pins after losing access', async () => {
      const policies = budgetPoliciesResponse;
      budgetPoliciesResponse = [];
      mePermissions = [
        'view_agents',
        'manage_agents',
        'manage_budgets',
        'view_cost',
      ];
      const element = await mountSettled();
      const card = nextStepsOf(element);
      await new Promise((resolve) => requestAnimationFrame(resolve));
      const pins = element['pinnedSteps'];
      expect(pins.has('setup-budget')).to.be.true;
      const others = [...pins.keys()].filter((id) => id !== 'setup-budget');
      expect(others.length).to.be.greaterThan(0);
      const toggle = card.shadowRoot.querySelector('.next-steps-toggle');
      toggle.click();
      await card.updateComplete;
      toggle.focus();
      expect(card.expanded).to.be.true;
      expect(card.shadowRoot.activeElement === toggle).to.be.true;

      // The account can refuse independently of the grants in the profile.
      budgetPoliciesDenied = true;
      await element['fetchBudgetSummary']();
      await element.updateComplete;
      await card.updateComplete;
      expect(nextStepsOf(element) === card).to.be.true;
      expect(card.expanded).to.be.true;
      expect(card.shadowRoot.activeElement === toggle).to.be.true;
      expect(stepIdsOf(element)).not.to.include('setup-budget');
      expect(pins.has('setup-budget')).to.be.false;
      expect(others.every((id) => pins.has(id))).to.be.true;
      element['openGuideTarget']({ action: 'open-budget-limits' });
      expect(element['showBudgetDialog']).to.be.false;

      budgetPoliciesDenied = false;
      budgetPoliciesResponse = policies;
      await element['fetchBudgetSummary']();
      await settleNextSteps(element);
      const budget = () =>
        element['guideSteps'].find((step) => step.id === 'setup-budget');
      expect(budget()?.done).to.be.true;
      budgetPoliciesResponse = [];
      await element['fetchBudgetSummary']();
      await settleNextSteps(element);
      await new Promise((resolve) => requestAnimationFrame(resolve));
      expect(budget()?.done).to.be.false;
      expect(pins.has('setup-budget')).to.be.true;
      element['permissions'] = ['view_agents', 'manage_agents', 'view_cost'];
      await element.updateComplete;
      await card.updateComplete;
      expect(stepIdsOf(element)).not.to.include('setup-budget');
      expect(pins.has('setup-budget')).to.be.false;
      expect(others.every((id) => pins.has(id))).to.be.true;
      expect(guidePatches).to.be.empty;
    });

    it('keeps the expanded Next steps card mounted across budget refreshes', async () => {
      budgetPoliciesResponse = [];
      const element = await mountSettled();
      const card = nextStepsOf(element);
      card.expanded = true;
      await card.updateComplete;
      await new Promise((resolve) => requestAnimationFrame(resolve));

      failNext.set('/api/v1/budget/policies', 1);
      const refresh = element['fetchBudgetSummary']();
      await element.updateComplete;
      expect(element['fetchingBudget']).to.be.true;
      expect(nextStepsOf(element) === card, 'during a budget event').to.be.true;
      await refresh;
      await element.updateComplete;
      expect(nextStepsOf(element) === card, 'after a failed refresh').to.be
        .true;
      expect(stepIdsOf(element)).to.include('setup-budget');

      await element['fetchBudgetSummary']();
      await settleNextSteps(element);
      expect(nextStepsOf(element) === card, 'after recovery').to.be.true;
      expect(card.expanded).to.be.true;
    });

    // Protects AC 16: the card waits for its own read. Rejects a card drawn
    // from defaults while the server may still say it is hidden.
    it('draws no card while the guide read is in flight', async () => {
      budgetPoliciesResponse = [];
      let release = () => {};
      guideGate = new Promise<void>((resolve) => (release = resolve));
      const element = await mountDashboard();
      await waitUntil(
        () => element['nextStepsInputsResolved'],
        'lists never resolved'
      );
      await element.updateComplete;
      expect(element['guideResolved']).to.be.false;
      expect(hasNextSteps(element), 'held for the guide read').to.be.false;

      release();
      await settleNextSteps(element);
      expect(hasNextSteps(element)).to.be.true;
    });

    // Protects AC 16: a compliance count still loading holds the card, so
    // a fix step never pops in above rows the reader is already reading.
    it('draws no card while a compliance count is loading', async () => {
      budgetPoliciesResponse = [];
      const element = await mountSettled();
      expect(hasNextSteps(element)).to.be.true;
      element.remove();

      const again = await mountDashboard();
      again['loadCompliance'] = async () => undefined;
      await waitUntil(
        () => again['nextStepsInputsResolved'] && again['guideResolved']
      );
      again['discoveredNotOnboarded'] = null;
      await again.updateComplete;
      expect(hasNextSteps(again)).to.be.false;
    });

    // Protects AC 18: Skip writes one PATCH carrying the step and its
    // fingerprint, and the row leaves at once. Rejects a skip that waits for
    // the server, or one that loses the skips already stored.
    it('skips a step with one PATCH and drops it from the list', async () => {
      budgetPoliciesResponse = [];
      guideResponse!.skipped_steps = { 'grow-second-agent': '1' };
      const element = await mountSettled();
      expect(stepIdsOf(element)).to.deep.equal(['setup-budget']);
      discoveredTotal = 0;
      const card = nextStepsOf(element);
      card.shadowRoot
        .querySelector('[data-step="setup-budget"] .next-step-skip')
        .click();
      await waitUntil(() => guidePatches.length === 1, 'no PATCH');
      expect(guidePatches[0]).to.deep.equal({
        skipped_steps: { 'grow-second-agent': '1', 'setup-budget': '1' },
      });
      await element.updateComplete;
      await card.updateComplete;
      expect(stepIdsOf(element)).to.not.include('setup-budget');
    });

    // Two skips in quick succession must both survive. Each PATCH replaces
    // the whole map, so a write built when it was queued could land last and
    // drop the other skip. Rejects unserialised, stale-map writes.
    it('keeps both of two quick skips', async () => {
      budgetPoliciesResponse = [];
      const element = await mountSettled();
      const card = nextStepsOf(element);
      const skip = (id: string) =>
        card.shadowRoot
          .querySelector(`[data-step="${id}"] .next-step-skip`)
          .click();
      skip('setup-budget');
      await card.updateComplete;
      skip('grow-second-agent');
      await waitUntil(() => guidePatches.length === 2, 'two PATCHes');
      await waitUntil(() => element['guideWritesPending'] === 0);
      expect(guideResponse!.skipped_steps).to.deep.equal({
        'setup-budget': '1',
        'grow-second-agent': '1',
      });
      expect(element['guidePreference'].skipped_steps).to.deep.equal(
        guideResponse!.skipped_steps
      );
    });

    // An older server keeps no skips: no Skip control that does nothing.
    it('offers no Skip when the server has no guide', async () => {
      guideResponse = null;
      budgetPoliciesResponse = [];
      const element = await mountSettled();
      expect(hasNextSteps(element)).to.be.true;
      expect(
        nextStepsOf(element).shadowRoot.querySelector('.next-step-skip')
      ).to.equal(null);
    });

    // "Add an approval" means a person signs off: a require-approval rule
    // or a workflow. Rejects a conditional allow rule ticking the step.
    it('ticks the approval step only for a real approval', async () => {
      const element = await mountSettled();
      const done = () =>
        element['guideSteps'].find(
          (step: any) => step.id === 'grow-tool-approval'
        )?.done;
      const base = {
        ...toolsResponse[0],
        name: 'example_tool',
        source: 'mcp',
        is_enabled: true,
        approval_workflow_id: null,
        config_id: 'config-x',
      };
      element['tools'] = [
        {
          ...base,
          has_approval_condition: true,
          access_rules: [{ id: 'r1', action: 'allow', is_enabled: true }],
        },
      ];
      expect(done(), 'conditional allow').to.be.false;
      element['tools'] = [
        {
          ...base,
          has_approval_condition: false,
          access_rules: [
            { id: 'r2', action: 'require_approval', is_enabled: true },
          ],
        },
      ];
      expect(done(), 'require approval').to.be.true;
    });

    // Protects AC 18's second half: a skipped fix comes back after the next
    // load once its count moves. Rejects a skip keyed by id alone.
    it('brings a skipped fix back when its count changes', async () => {
      discoveredTotal = 2;
      guideResponse!.skipped_steps = {
        'fix-discovered': '2',
        'grow-second-agent': '1',
      };
      const first = await mountSettled();
      expect(stepIdsOf(first)).to.not.include('fix-discovered');
      first.remove();

      discoveredTotal = 3;
      const second = await mountSettled();
      expect(stepIdsOf(second)[0]).to.equal('fix-discovered');
      expect(
        nextStepsOf(second).shadowRoot.querySelector('.next-step-label')
          .textContent
      ).to.equal('Onboard 3 discovered agents');
    });

    // Protects AC 21: the old browser-only flag moves to the server once,
    // in one PATCH, and is gone from the browser after. Rejects a migration
    // that repeats on every load or loses the user's dismissal.
    it('moves a dismissal stored in the browser to the server once', async () => {
      budgetPoliciesResponse = [];
      localStorage.setItem('dashboard_next_steps_dismissed', 'true');
      const first = await mountSettled();
      expect(hasNextSteps(first), 'still hidden').to.be.false;
      await waitUntil(() => guidePatches.length === 1, 'no migration PATCH');
      expect(guidePatches[0]).to.deep.equal({
        legacy_migrated: true,
        next_steps_hidden: true,
      });
      await waitUntil(
        () => localStorage.getItem('dashboard_next_steps_dismissed') === null,
        'key not removed'
      );
      first.remove();

      const second = await mountSettled();
      expect(hasNextSteps(second)).to.be.false;
      expect(guidePatches, 'no second migration').to.have.length(1);
    });

    // Protects AC 24: against a server without the endpoint the page keeps
    // today's behaviour: the browser keys count, the X hides without a
    // dialog (there is no switch to name), and nothing is written.
    it('falls back to the browser when the server has no guide', async () => {
      guideResponse = null;
      budgetPoliciesResponse = [];
      const element = await mountSettled();
      expect(hasNextSteps(element)).to.be.true;
      nextStepsOf(element)
        .shadowRoot.querySelector('sl-icon-button[label="Hide Next steps"]')
        .click();
      await element.updateComplete;
      expect(hasNextSteps(element)).to.be.false;
      expect(document.querySelector('confirm-dialog')).to.not.exist;
      expect(localStorage.getItem('dashboard_next_steps_dismissed')).to.equal(
        'true'
      );
      element.remove();

      const again = await mountSettled();
      expect(hasNextSteps(again)).to.be.false;
      expect(
        fetchStub
          .getCalls()
          .filter((call) => (call.args[1] as RequestInit)?.method === 'PATCH')
      ).to.have.length(0);
    });

    it('honours a stored get-started dismissal when the server has no guide', async () => {
      guideResponse = null;
      emptyAccount();
      localStorage.setItem('dashboard_welcome_dismissed', 'true');
      const element = await mountSettled();
      expect(element.shadowRoot?.querySelector('.welcome-container')).to.not
        .exist;
    });

    // Protects AC 22: each first choice in the Overview's wizard is
    // recorded. Rejects a takeover that forgets what the reader came for.
    for (const [path, intent] of [
      [['Govern Existing Agents'], 'govern'],
      [['Deploy New Agents', 'Deploy Persistent Agent'], 'govern'],
      [['Deploy New Agents', 'Configure Event-Driven Flow'], 'flows'],
    ] as const) {
      it(`records ${intent} for ${path[path.length - 1]}`, async () => {
        const { wizard } = await mountTakeover();
        for (const label of path) {
          wizardOption(wizard, label).click();
          await wizard.updateComplete;
        }
        await waitUntil(() => guidePatches.length === 1, 'no PATCH');
        expect(guidePatches).to.deep.equal([{ intent }]);
      });
    }

    // Protects AC 22 and AC 28: "Look around first" records explore,
    // closes the takeover, and says nothing (no deploy happened).
    it('records explore and closes the takeover for "Look around first"', async () => {
      const { element, wizard } = await mountTakeover();
      const toasts: string[] = [];
      element.addEventListener('show-toast', (e) =>
        toasts.push((e as CustomEvent).detail.message)
      );
      wizard.shadowRoot.querySelector('.wizard-explore').click();
      await waitUntil(() => guidePatches.length === 2, 'two PATCHes');
      expect(guidePatches).to.deep.equal([
        { intent: 'explore' },
        { welcome_dismissed: true },
      ]);
      await element.updateComplete;
      expect(element.shadowRoot?.querySelector('.welcome-container')).to.not
        .exist;
      expect(toasts).to.deep.equal([]);
    });

    // Protects AC 28: after a deploy from the takeover, one toast names the
    // next step. Rejects a hand-over that says nothing, or names a step the
    // deploy just finished.
    it('names the next step in one toast after a deploy', async () => {
      budgetPoliciesResponse = [];
      const { element, wizard } = await mountTakeover();
      const toasts: string[] = [];
      element.addEventListener('show-toast', (e) =>
        toasts.push((e as CustomEvent).detail.message)
      );
      wizard.dispatchEvent(
        new CustomEvent('deploy-agent-success', {
          bubbles: true,
          composed: true,
          detail: {
            agent: { id: 'agent-new', onboarding_state: 'fully_onboarded' },
          },
        })
      );
      wizard.dispatchEvent(
        new CustomEvent('deploy-wizard-done', { bubbles: true, composed: true })
      );
      expect(toasts).to.deep.equal(['Connected. Next: Set a spending limit.']);
    });

    it('says nothing when the takeover is dismissed with its X', async () => {
      const { element } = await mountTakeover();
      const toasts: string[] = [];
      element.addEventListener('show-toast', (e) =>
        toasts.push((e as CustomEvent).detail.message)
      );
      element
        .shadowRoot!.querySelector<HTMLElement>(
          '.welcome-container sl-button[aria-label="Dismiss get started"]'
        )!
        .click();
      expect(toasts).to.deep.equal([]);
    });

    // Protects AC 23 (addendum D): on a phone Next steps stays last unless
    // it holds something to fix, and then it leads. Rejects a phone order
    // that moves the DOM or puts setup chores above the summaries.
    it('keeps Next steps last on a phone without a fix step', async () => {
      await setViewport({ width: 390, height: 844 });
      try {
        budgetPoliciesResponse = [];
        const element = await mountSettled();
        expect(hasNextSteps(element)).to.be.true;
        const root = element.shadowRoot!;
        const order = [
          '.slot-fleet',
          '.slot-delivery',
          '.slot-usage',
          '.slot-compliance',
          '.slot-inventory',
          '.slot-gateway',
          '.slot-next',
        ].map(
          (sel) =>
            (root.querySelector(sel) as HTMLElement).getBoundingClientRect().top
        );
        expect([...order].sort((a, b) => a - b)).to.deep.equal(order);
      } finally {
        await setViewport({ width: 800, height: 600 });
      }
    });

    it('keeps Next steps on the new Home only while no plan step shows', async () => {
      budgetPoliciesResponse = [];
      const element = await mountSettled();
      expect(hasNextSteps(element)).to.be.true;
      const headers: unknown[] = [];
      element.addEventListener('briefing-header', (e) =>
        headers.push((e as CustomEvent).detail)
      );
      element.briefing = true;
      element.planShown = false;
      await element.updateComplete;
      expect(hasNextSteps(element)).to.be.true;
      element.planShown = true;
      await element.updateComplete;
      expect(hasNextSteps(element)).to.be.false;
      element['lastUpdatedAt'] = '2026-01-01T00:00:00Z';
      await element.updateComplete;
      expect(headers.at(-1)).to.deep.include({
        updatedAt: '2026-01-01T00:00:00Z',
      });
    });

    it('puts Next steps first on a phone when it holds a fix step', async () => {
      await setViewport({ width: 390, height: 844 });
      try {
        discoveredTotal = 2;
        const element = await mountSettled();
        expect(stepIdsOf(element)[0]).to.equal('fix-discovered');
        const root = element.shadowRoot!;
        const top = (sel: string) =>
          (root.querySelector(sel) as HTMLElement).getBoundingClientRect().top;
        expect(top('.slot-next')).to.be.below(top('.slot-fleet'));
      } finally {
        await setViewport({ width: 800, height: 600 });
      }
    });
  });
});
