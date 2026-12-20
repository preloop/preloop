import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import { invalidateApiCaches } from '../../api';
import '../../components/view-header.ts';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import { readAttentionSummary } from '../../utils/attention-summary';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import './attention-view';
import './dashboard-control-plane-view';
import type { AttentionView } from './attention-view';
import type { DashboardView } from './dashboard-control-plane-view';

/**
 * The Overview hero used to say "3 need attention" while /console/attention
 * listed nine items, because the two fetched their inputs differently: the
 * Overview dropped expired approvals and derived flows from its five most
 * recent executions, and the page asked for 200 agents, which the API rejects
 * with a 422. The fixture below reproduces all three traps.
 */
describe('attention count parity', () => {
  let fetchStub: sinon.SinonStub;
  let connectStub: sinon.SinonStub;
  let subscribeStub: sinon.SinonStub;
  let agentsRequests: string[] = [];

  const ago = (ms: number) => new Date(Date.now() - ms).toISOString();

  const json = (data: unknown) =>
    new Response(JSON.stringify(data), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });

  // The API reports both of these as pending. The first one's expiry has
  // passed, so nobody can act on it: both views must hide it, and neither may
  // count it (backend issue #335 tracks flipping those rows to `expired`).
  const pendingApprovals = [
    {
      id: 'approval-expired',
      tool_name: 'Bash',
      status: 'pending',
      requested_at: ago(49 * 24 * 3600_000),
      expires_at: ago(48 * 24 * 3600_000),
      managed_agent_name: 'Claude Code',
    },
    {
      id: 'approval-1',
      tool_name: 'Write',
      status: 'pending',
      requested_at: ago(49 * 24 * 3600_000),
      managed_agent_name: 'Claude Code',
    },
  ];

  const agents = [
    {
      id: 'agent-1',
      display_name: 'Analyst',
      onboarding_state: 'incomplete',
      lifecycle_state: 'active',
      last_seen_at: ago(3600_000),
    },
  ];

  const failedExecutions = [
    {
      id: 'execution-1',
      flow_id: 'flow-1',
      flow_name: 'Pull Request Reviewer',
      status: 'FAILED',
      start_time: ago(2 * 24 * 3600_000),
      end_time: ago(2 * 24 * 3600_000 - 31_000),
    },
    {
      id: 'execution-2',
      flow_id: 'flow-1',
      flow_name: 'Pull Request Reviewer',
      status: 'FAILED',
      start_time: ago(3 * 24 * 3600_000),
      end_time: ago(3 * 24 * 3600_000 - 12_000),
    },
    {
      id: 'execution-3',
      flow_id: 'flow-2',
      flow_name: 'Merge Request Reviewer',
      status: 'FAILED',
      start_time: ago(24 * 3600_000),
      end_time: ago(24 * 3600_000 - 5_000),
    },
  ];

  // What the Overview's own "Recent Flow Executions" card asks for: the ten
  // most recent runs of any status, which here contain no failures at all.
  const recentExecutions = [
    {
      id: 'execution-9',
      flow_id: 'flow-1',
      flow_name: 'Pull Request Reviewer',
      status: 'SUCCEEDED',
      start_time: ago(1800_000),
      end_time: ago(1700_000),
    },
  ];

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    agentsRequests = [];

    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();

        if (url.startsWith('/api/v1/attention/extension-items'))
          return json([
            {
              id: 'report-1',
              source: 'core:delivery_report',
              title: 'Delivery report needs you',
              detail: '1 pending proposal',
              href: '/console/delivery-reports/report-1#needs-you',
              severity: 'action',
              opened_at: ago(3600_000),
              delivery_report: {
                id: 'report-1',
                projects: ['example/app'],
                started_at: ago(3600_000),
                fingerprint: 'pending',
                proposals: [
                  {
                    key: 'follow_up:0',
                    kind: 'follow_up',
                    title: 'Add a measurement',
                  },
                ],
              },
            },
          ]);
        if (url.startsWith('/api/v1/agents')) {
          agentsRequests.push(url);
          const limit = Number(
            new URLSearchParams(url.split('?')[1] || '').get('limit') || '20'
          );
          // Mirrors the backend: limit is Query(20, ge=1, le=100).
          if (limit > 100) {
            return new Response('{"detail":"too large"}', { status: 422 });
          }
          return json({ items: agents, total: agents.length });
        }
        if (url.startsWith('/api/v1/approval-requests')) {
          return json(url.includes('status=pending') ? pendingApprovals : []);
        }
        if (url.startsWith('/api/v1/flows/executions')) {
          return json(
            url.includes('status=FAILED') ? failedExecutions : recentExecutions
          );
        }
        if (url.startsWith('/api/v1/flows')) {
          return json([]);
        }
        if (url.startsWith('/api/v1/runtime-sessions')) {
          return json({ items: [], total: 0 });
        }
        if (url.startsWith('/api/v1/account/gateway-usage/search')) {
          return json({ items: [] });
        }
        if (url.startsWith('/api/v1/account/gateway-usage/summary')) {
          return json({
            total_requests: 0,
            successful_requests: 0,
            failed_requests: 0,
            token_usage: {
              prompt_tokens: 0,
              completion_tokens: 0,
              total_tokens: 0,
            },
            estimated_cost: 0,
            requests_by_day: [],
            usage_by_model: [],
            usage_by_flow: [],
            usage_by_session: [],
          });
        }
        if (url.startsWith('/api/v1/budget/policies')) {
          return json([]);
        }
        if (url === '/api/v1/features') {
          return json({ features: { billing: true } });
        }
        if (url.startsWith('/api/v1/audit-logs/grouped')) {
          return json({ groups: [], total: 0 });
        }
        if (url.startsWith('/api/v1/audit-logs/overview')) {
          return json({
            exceptions: { groups: [], total: 0 },
            events_total: 41,
            tool_calls_total: 0,
            tool_calls_failed: 0,
          });
        }
        if (url.startsWith('/api/v1/overview/pulse')) {
          const query = new URL(url, location.href).searchParams;
          return json({
            since: query.get('start_date'),
            until: query.get('end_date'),
            granularity: query.get('granularity'),
            buckets: [],
            activity: {
              activity: [],
              errors: [],
              activity_total: 0,
              errors_total: 0,
            },
            delivery: {
              total: 0,
              pull_requests: 0,
              merge_requests: 0,
              issues: 0,
              artifacts: 0,
              buckets: [],
              items: [],
              truncated: false,
            },
            governance: { policy_blocks: 0, redactions: 0 },
          });
        }
        if (url === '/api/v1/auth/users/me') {
          return json({
            username: 'tester',
            email: 'tester@example.com',
            email_verified: true,
            is_superuser: false,
            permissions: null,
          });
        }
        if (url === '/api/v1/issue-count') {
          return json({ count: 0 });
        }
        if (url.startsWith('/api/v1/trackers')) {
          return json([]);
        }
        if (url.startsWith('/api/v1/mcp-servers')) {
          return json([]);
        }
        if (url.startsWith('/api/v1/tools')) {
          return json([]);
        }
        if (url === '/api/v1/auth/api-keys') {
          return json([]);
        }
        if (url === '/api/v1/ai-models') {
          return json([]);
        }
        return json({});
      });

    connectStub = sinon.stub(unifiedWebSocketManager, 'connect').resolves();
    subscribeStub = sinon
      .stub(unifiedWebSocketManager, 'subscribe')
      .callsFake(() => () => undefined);
  });

  afterEach(() => {
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    fetchStub.restore();
    connectStub.restore();
    subscribeStub.restore();
    localStorage.clear();
    sessionStorage.clear();
  });

  function holdRead(path: string | RegExp): {
    read: sinon.SinonStub;
    release: (response: Response) => void;
  } {
    let release!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => (release = resolve));
    const read = fetchStub
      .withArgs(typeof path === 'string' ? path : sinon.match(path))
      .returns(pending);
    return { read, release };
  }

  const mount = (): Promise<DashboardView> =>
    fixture(html`<dashboard-view></dashboard-view>`);

  for (const first of ['budget', 'inventory'] as const) {
    it(`uses the fold and dismissals when ${first} finishes first`, async () => {
      if (first === 'inventory') setNewConsoleForTest(false);
      const budget = holdRead('/api/v1/budget/policies');
      const decisions = holdRead(
        '/api/v1/approval-requests?limit=100&include_total=false'
      );
      const runs = holdRead(/\/flows\/executions\?.*limit=100/);
      const search = holdRead(/gateway-usage\/search\?.*limit=100/);
      const dismissals = holdRead('/api/v1/attention/dismissals');
      const releaseInventory = (): void => {
        decisions.release(
          json([{ status: 'approved', resolved_at: ago(1000) }])
        );
        runs.release(json(recentExecutions));
        search.release(json({ items: [] }));
      };
      const dashboard = await mount();
      try {
        await waitUntil(() => budget.read.called && decisions.read.called);
        expect(dashboard['loading']).to.be.false;
        expect(dashboard['fetchingBudget']).to.be.true;
        expect(runs.read.calledOnce && search.read.calledOnce).to.be.true;
        if (first === 'inventory') {
          releaseInventory();
          await waitUntil(() => !dashboard['fetchingRecentExecutions']);
        }
        expect(dismissals.read.called).to.be.false;
        budget.release(
          json([
            {
              id: 'monthly',
              period: 'monthly',
              subject_type: 'global',
              soft_limit_usd: 10,
              current_spend_usd: 11,
            },
          ])
        );
        await waitUntil(
          () => dismissals.read.called,
          'Attention blocked on Inventory'
        );
        expect(dashboard['attentionInputs']).to.be.null;
        expect(readAttentionSummary()).to.be.null;
        dismissals.release(
          json({
            items: [{ item_id: 'flow:flow-2', fingerprint: 'run:execution-3' }],
          })
        );
        await waitUntil(() => dashboard['attentionInputs'] !== null);
        await dashboard.updateComplete;
        const ids = (): string[] =>
          dashboard['attentionItems'].map((item) => item.id);
        const expected = [
          'approval:approval-1',
          'delivery_report:report-1',
          'agent:agent-1',
          'flow:flow-1',
          'budget:monthly',
        ];
        expect(ids()).to.eql(expected);
        const root = dashboard.shadowRoot!;
        expect(
          root.querySelector('.attention-strip-count')?.textContent?.trim()
        ).to.equal('5 need attention');
        expect(
          root.querySelector('.attention-chip-link')?.getAttribute('href')
        ).to.equal('/console/attention#item-approval%3Aapproval-1');
        expect(readAttentionSummary()?.total).to.equal(5);
        if (first === 'budget') {
          expect(dashboard['refreshInFlight']).to.be.true;
          expect(dashboard['fetchingRecentExecutions']).to.be.true;
          releaseInventory();
        }
        await waitUntil(() => !dashboard['refreshInFlight']);
        expect(ids()).to.eql(expected);
        expect(dashboard['decidedApprovalTimes']).to.have.length(1);
        expect(dashboard['flowExecutionsCount']).to.equal(1);
        expect(dashboard['auditEventCount']).to.equal(41);
        expect(budget.read.calledOnce && dismissals.read.calledOnce).to.be.true;
        const urls = fetchStub.getCalls().map((call) => String(call.args[0]));
        expect(
          urls.filter((url) => url.includes('/approval-requests?'))
        ).to.eql([
          '/api/v1/approval-requests?limit=100&include_total=false&status=pending',
          '/api/v1/approval-requests?limit=100&include_total=false',
        ]);
        expect(urls.filter((url) => url.includes('/agents?'))).to.have.length(
          1
        );
        const sessions = urls
          .filter((url) => url.includes('/runtime-sessions?'))
          .map((url) => new URL(url, location.href).searchParams);
        expect(sessions.map((query) => query.get('limit'))).to.eql([
          '1',
          '100',
        ]);
        expect(urls.filter((url) => url.includes('/flows/executions?'))).to.eql(
          [
            '/api/v1/flows/executions?part=page&limit=100',
            '/api/v1/flows/executions?part=page&limit=25&status=FAILED',
          ]
        );
        expect(urls.some((url) => url.includes('/mcp-findings'))).to.be.false;
        expect(
          fetchStub
            .getCalls()
            .every(({ args }) => (args[1]?.method ?? 'GET') === 'GET')
        ).to.be.true;
      } finally {
        budget.release(json([]));
        dismissals.release(json({ items: [] }));
        releaseInventory();
      }
    });

    it(`keeps independent answers on failed and empty pages with ${first} first`, async () => {
      const budget = holdRead('/api/v1/budget/policies');
      const inventory = holdRead(
        '/api/v1/approval-requests?limit=100&include_total=false'
      );
      fetchStub
        .withArgs(
          '/api/v1/approval-requests?limit=100&include_total=false&status=pending'
        )
        .rejects(new Error('403'));
      fetchStub
        .withArgs(sinon.match(/\/flows\/executions\?/))
        .callsFake(async () => json([]));
      fetchStub
        .withArgs(sinon.match(/\/policies\/notices\/summary/))
        .resolves(new Response(null, { status: 403 }));
      const dashboard = await mount();
      try {
        await waitUntil(() => budget.read.called && inventory.read.called);
        if (first === 'inventory') {
          inventory.release(new Response(null, { status: 503 }));
          await waitUntil(() => !dashboard['fetchingRecentExecutions']);
          expect(dashboard['attentionInputs']).to.be.null;
        }
        budget.release(new Response(null, { status: 503 }));
        await waitUntil(() => dashboard['attentionInputs'] !== null);
        expect(dashboard['unansweredInputs'].has('budget')).to.be.true;
        expect(dashboard['attentionItems'].map((item) => item.id)).to.eql([
          'delivery_report:report-1',
          'agent:agent-1',
        ]);
        if (first === 'budget')
          inventory.release(new Response(null, { status: 503 }));
        await waitUntil(() => !dashboard['refreshInFlight']);
        expect(readAttentionSummary()?.total).to.equal(2);
        expect(dashboard['auditEventCount']).to.equal(41);
        expect(dashboard['fetchingFlowUsage']).to.be.false;
        expect(dashboard['error']).to.be.null;
      } finally {
        budget.release(json([]));
        inventory.release(json([]));
      }
    });
  }

  const session = (accessRevision: string): void =>
    setConsoleSession({
      enabled: false,
      permissions: [],
      cache: new ConsoleReadCache({
        account: 'account',
        person: 'reader',
        effectivePerson: 'reader',
        scope: 'self',
        accessRevision,
      }),
    });

  it('revokes an already visible strip if access changes before Inventory finishes', async () => {
    session('first');
    const inventory = holdRead(
      '/api/v1/approval-requests?limit=100&include_total=false'
    );
    const dashboard = await mount();
    try {
      await waitUntil(() => dashboard['attentionInputs'] !== null);
      await dashboard.updateComplete;
      expect(dashboard.shadowRoot!.querySelector('.attention-strip')).to.exist;
      expect(readAttentionSummary()?.total).to.equal(5);
      session('second');
      await dashboard.updateComplete;
      expect(!!dashboard.shadowRoot!.querySelector('.attention-strip')).to.be
        .false;
      expect(readAttentionSummary()).to.be.null;
    } finally {
      inventory.release(json([]));
    }
    await waitUntil(() => !dashboard['refreshInFlight']);
    expect(dashboard['attentionInputs']).to.be.null;
    expect(readAttentionSummary()).to.be.null;
  });

  it('keeps the load open after a section rejects until Attention settles', async () => {
    const pending = holdRead(
      '/api/v1/approval-requests?limit=100&include_total=false&status=pending'
    );
    const dismissals = holdRead('/api/v1/attention/dismissals');
    const dashboard = await mount();
    let fail!: (error: Error) => void;
    const breakdown = sinon
      .stub(dashboard as any, 'refreshUsageBreakdown')
      .returns(new Promise<void>((_, reject) => (fail = reject)));
    try {
      expect(dashboard['loading']).to.be.true;
      expect(dismissals.read.called).to.be.false;
      pending.release(json(pendingApprovals));
      await waitUntil(() => dismissals.read.called);
      fail(new Error('section unavailable'));
      await waitUntil(() => !dashboard['fetchingRecentExecutions']);
      expect(dashboard['refreshInFlight']).to.be.true;
      dismissals.release(json({ items: [] }));
      await waitUntil(() => !dashboard['refreshInFlight']);
      expect(dashboard['error']).to.equal(
        'Failed to load some overview dashboard data.'
      );
      expect(readAttentionSummary()?.total).to.equal(5);
      expect(dashboard['auditEventCount']).to.equal(41);
    } finally {
      breakdown.restore();
      dismissals.release(json({ items: [] }));
    }
  });

  for (const stage of ['budget', 'dismissals'] as const) {
    for (const change of ['disconnect', 'scope', 'reset'] as const) {
      it(`drops Attention on ${change} during ${stage}`, async () => {
        if (change === 'scope') session('first');
        const path =
          stage === 'budget' ? 'budget/policies' : 'attention/dismissals';
        const gate = holdRead('/api/v1/' + path);
        const dashboard = await mount();
        await waitUntil(() => gate.read.called);
        if (change === 'disconnect') dashboard.remove();
        if (change === 'scope') session('second');
        if (change === 'reset') invalidateApiCaches();
        gate.release(json(stage === 'budget' ? [] : { items: [] }));
        await waitUntil(() => !dashboard['refreshInFlight']);
        expect(dashboard['attentionInputs']).to.be.null;
        expect(readAttentionSummary()).to.be.null;
        if (stage === 'budget') {
          expect(fetchStub.calledWith('/api/v1/attention/dismissals')).to.be
            .false;
        }
      });
    }
  }

  it('shows the same count on the Overview strip and the Attention page', async () => {
    const dashboard = (await fixture(
      html`<dashboard-view></dashboard-view>`
    )) as DashboardView;
    await waitUntil(
      () => !dashboard['loading'] && dashboard['attentionInputs'] !== null,
      'dashboard did not finish loading'
    );
    await dashboard.updateComplete;

    // Wave 6 removed the hero counter; the amber strip is the only place
    // the Overview states the count, so parity is measured there. Wave 8
    // added low-tone items, which the strip holds back while anything louder
    // is open; this fixture has none, so the two counts still match exactly.
    const stripCount = dashboard
      .shadowRoot!.querySelector('.attention-strip-count')!
      .textContent!.replace(/\s+/g, ' ')
      .trim()
      .replace(' need attention', '');

    const page = (await fixture(
      html`<attention-view></attention-view>`
    )) as AttentionView;
    await waitUntil(
      () => !page.shadowRoot!.querySelector('sl-spinner'),
      'attention page did not finish loading'
    );
    await page.updateComplete;

    const pageRows = page.shadowRoot!.querySelectorAll('.attention-row').length;

    // 1 live approval + 1 report + 1 agent + 2 flows.
    // The expired-but-still-pending request is on neither side.
    expect(pageRows).to.equal(5);
    expect(stripCount).to.equal(String(pageRows));
    expect(page['items'].map((item) => item.id)).to.not.contain(
      'approval:approval-expired'
    );
    expect(dashboard['attentionItems'].map((item) => item.id)).to.eql(
      page['items'].map((item) => item.id)
    );
  });

  it('never asks the agents endpoint for more than it accepts', async () => {
    const page = (await fixture(
      html`<attention-view></attention-view>`
    )) as AttentionView;
    await waitUntil(
      () => !page.shadowRoot!.querySelector('sl-spinner'),
      'attention page did not finish loading'
    );

    expect(agentsRequests).to.have.length.greaterThan(0);
    for (const url of agentsRequests) {
      const limit = Number(
        new URLSearchParams(url.split('?')[1] || '').get('limit') || '20'
      );
      expect(limit, url).to.be.at.most(100);
    }
    expect(page.shadowRoot!.querySelector('#agents'), 'agents section').to
      .exist;
  });
});
