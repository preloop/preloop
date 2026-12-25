import { expect } from '@open-wc/testing';
import sinon from 'sinon';

import { invalidateApiCaches } from '../api';
import { ATTENTION_QUERY, loadAttentionInputs } from './attention-data';

describe('loadAttentionInputs', () => {
  let fetchStub: sinon.SinonStub;
  let failing: string[] = [];
  let gated: string[] = [];
  let dismissalsStatus = 200;

  const json = (data: unknown) =>
    new Response(JSON.stringify(data), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });

  const requestedUrls = () =>
    fetchStub.getCalls().map((call) => String(call.args[0]));

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    failing = [];
    gated = [];
    dismissalsStatus = 200;
    invalidateApiCaches();
    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (failing.some((fragment) => url.includes(fragment))) {
          return new Response('{"detail":"forbidden"}', { status: 403 });
        }
        if (gated.some((fragment) => url.includes(fragment))) {
          // What a plan gate answers: the 402 upgrade contract.
          return new Response(
            JSON.stringify({
              detail: { code: 'upgrade_required', feature: 'price_overrides' },
            }),
            { status: 402, headers: { 'Content-Type': 'application/json' } }
          );
        }
        if (url.startsWith('/api/v1/attention/dismissals')) {
          if (dismissalsStatus !== 200) {
            return new Response('{"detail":"Not Found"}', {
              status: dismissalsStatus,
            });
          }
          return json({
            items: [
              {
                id: 'dismissal-1',
                item_id: 'flow:flow-1',
                fingerprint: 'run:run-9',
                reason: 'expected',
                snooze_until: null,
                dismissed_by_user_id: null,
                dismissed_by_username: 'tester',
                created_at: new Date().toISOString(),
              },
            ],
          });
        }
        if (url.startsWith('/api/v1/approval-requests')) {
          return json([
            { id: 'approval-1', status: 'pending' },
            {
              id: 'approval-expired',
              status: 'pending',
              expires_at: new Date(Date.now() - 3600_000).toISOString(),
            },
          ]);
        }
        if (url.startsWith('/api/v1/agents')) {
          return json({ items: [{ id: 'agent-1' }], total: 1 });
        }
        if (url.startsWith('/api/v1/runtime-sessions')) {
          return json({ items: [{ id: 'session-1' }], total: 1 });
        }
        if (url.startsWith('/api/v1/flows/executions')) {
          return json([{ id: 'execution-1', status: 'FAILED' }]);
        }
        if (url.startsWith('/api/v1/account/gateway-usage/search')) {
          return json({
            items: [
              { id: 'ok', outcome: 'success' },
              { id: 'bad', outcome: 'error' },
            ],
          });
        }
        if (url.startsWith('/api/v1/budget/policies')) {
          return json([{ id: 'policy-1' }]);
        }
        if (url.startsWith('/api/v1/attention/spend-outliers')) {
          return json({
            items: [
              {
                id: 'finding-1',
                item_id: 'spend:daily_spend:user-1',
                fingerprint: 'daily_spend|user-1|2026-09-01',
                rule: 'daily_spend',
              },
            ],
          });
        }
        if (url.startsWith('/api/v1/flow-governor')) {
          return json({
            enabled: true,
            escalate_after_hours: 6,
            rules: [],
            revision: 2,
            updated_at: null,
            active_holds: [
              {
                flow_id: 'flow-1',
                flow_name: 'Nightly triage',
                held_by: 'bot_pr_cap',
                held_since: '2026-09-02T03:00:00Z',
                governor: null,
              },
            ],
          });
        }
        if (url.startsWith('/api/v1/account/gateway-usage/summary')) {
          return json({ total_requests: 3 });
        }
        if (url.startsWith('/api/v1/billing/cost/pricing-overrides')) {
          return json([
            { id: 'override-1', model_alias: 'ox-alpha', is_active: true },
          ]);
        }
        return json({ detail: `Unhandled ${url}` });
      });
  });

  afterEach(() => {
    fetchStub.restore();
    localStorage.clear();
  });

  it('requests every input with the parameters both views share', async () => {
    await loadAttentionInputs();
    const urls = requestedUrls();

    expect(
      urls.some((url) =>
        url.includes(
          `/api/v1/approval-requests?status=pending&limit=${ATTENTION_QUERY.approvalsLimit}`
        )
      ),
      'pending approvals'
    ).to.be.true;
    // 100 is the maximum the agents endpoint accepts; 200 is a 422 that used
    // to empty the Agents section of the Attention page.
    expect(
      urls.some(
        (url) =>
          url.startsWith('/api/v1/agents') &&
          url.includes(`limit=${ATTENTION_QUERY.agentsLimit}`)
      ),
      'agents limit'
    ).to.be.true;
    expect(ATTENTION_QUERY.agentsLimit).to.be.at.most(100);
    expect(
      urls.some(
        (url) =>
          url.startsWith('/api/v1/flows/executions') &&
          url.includes('status=FAILED') &&
          url.includes(`limit=${ATTENTION_QUERY.executionsLimit}`)
      ),
      'failed executions'
    ).to.be.true;
    expect(
      urls.some(
        (url) =>
          url.startsWith('/api/v1/runtime-sessions') &&
          url.includes(`limit=${ATTENTION_QUERY.sessionsLimit}`) &&
          url.includes('start_date')
      ),
      'runtime sessions'
    ).to.be.true;
    expect(
      urls.some((url) =>
        url.startsWith('/api/v1/account/gateway-usage/search')
      ),
      'gateway failures'
    ).to.be.true;
    expect(
      urls.some((url) => url.startsWith('/api/v1/budget/policies')),
      'budget rules'
    ).to.be.true;
    expect(
      urls.some((url) =>
        url.startsWith('/api/v1/account/gateway-usage/summary')
      ),
      'usage summary'
    ).to.be.true;
  });

  it('returns every input and keeps only failed gateway interactions', async () => {
    const inputs = await loadAttentionInputs();

    expect(inputs.approvals).to.have.length(1);
    expect(inputs.agents).to.have.length(1);
    expect(inputs.sessions).to.have.length(1);
    expect(inputs.executions).to.have.length(1);
    expect(inputs.gatewayFailures).to.have.length(1);
    expect(inputs.gatewayFailures?.[0].id).to.equal('bad');
    expect(inputs.budgetPolicies).to.have.length(1);
    expect(inputs.usageSummary?.total_requests).to.equal(3);
  });

  it('reads the governor holds, and fails soft without them (#2542)', async () => {
    const inputs = await loadAttentionInputs();
    expect(inputs.flowGovernor?.escalate_after_hours).to.equal(6);
    expect(inputs.flowGovernor?.active_holds?.[0].flow_id).to.equal('flow-1');

    invalidateApiCaches();
    failing = ['/api/v1/flow-governor'];
    const without = await loadAttentionInputs();
    expect(without.flowGovernor).to.equal(null);
    expect(without.approvals).to.have.length(1);
  });

  it('hides approvals whose expiry has passed, whatever the API calls them', async () => {
    const inputs = await loadAttentionInputs();

    // The API keeps reporting expired requests as pending (backend issue
    // #335). Nobody can act on one, so neither view may count it.
    expect(inputs.approvals?.map((approval) => approval.id)).to.eql([
      'approval-1',
    ]);
  });

  it('drops only the input whose request fails', async () => {
    failing = ['/api/v1/budget/policies'];
    const inputs = await loadAttentionInputs();

    expect(inputs.budgetPolicies).to.eql([]);
    expect(inputs.approvals).to.have.length(1);
    expect(inputs.agents).to.have.length(1);
  });

  it('asks the summary for the per-model breakdown', async () => {
    await loadAttentionInputs();
    // Without the breakdown the pricing item can only say "336 requests
    // unpriced" and never which models have no price.
    expect(
      requestedUrls().some(
        (url) =>
          url.startsWith('/api/v1/account/gateway-usage/summary') &&
          url.includes('include_breakdown=true')
      )
    ).to.be.true;
  });

  it('asks the summary for the per-model breakdown only', async () => {
    await loadAttentionInputs();
    // The rules read usage_by_model and nothing else; sessions, flows, tools
    // and days made this the slowest Overview call (#1582).
    const summaryUrl = requestedUrls().find((url) =>
      url.startsWith('/api/v1/account/gateway-usage/summary')
    );
    const params = new URL(summaryUrl!, 'http://x').searchParams;
    expect(params.getAll('breakdown')).to.eql(['models']);
  });

  it('loads the active dismissals alongside the rest', async () => {
    const inputs = await loadAttentionInputs();

    expect(inputs.dismissalsSupported).to.be.true;
    expect(inputs.dismissals?.map((dismissal) => dismissal.item_id)).to.eql([
      'flow:flow-1',
    ]);
  });

  // An older server has no such endpoint. Nothing is hidden and the page hides
  // its dismiss controls instead of showing buttons that cannot work.
  it('degrades quietly when the dismissals endpoint 404s', async () => {
    dismissalsStatus = 404;
    const inputs = await loadAttentionInputs();

    expect(inputs.dismissalsSupported).to.be.false;
    expect(inputs.dismissals).to.eql([]);
    expect(inputs.approvals).to.have.length(1);
  });

  it('reads the price overrides, so an override counts as a price', async () => {
    const inputs = await loadAttentionInputs();

    expect(
      requestedUrls().some((url) =>
        url.startsWith('/api/v1/billing/cost/pricing-overrides')
      ),
      'overrides requested'
    ).to.be.true;
    expect(
      inputs.priceOverrides?.map((override) => override.model_alias)
    ).to.eql(['ox-alpha']);
  });

  it('reads the open spend outliers the server evaluated', async () => {
    const inputs = await loadAttentionInputs();

    expect(inputs.spendOutliers?.map((finding) => finding.item_id)).to.eql([
      'spend:daily_spend:user-1',
    ]);
  });

  it('drops spend outliers for an operator without cost access', async () => {
    failing = ['/api/v1/attention/spend-outliers'];
    const inputs = await loadAttentionInputs();

    expect(inputs.spendOutliers).to.eql([]);
    expect(inputs.usageSummary?.total_requests).to.equal(3);
  });

  it('carries on without overrides when the account cannot read them', async () => {
    // A 403 on an account without the feature, or a 404 on an older server.
    failing = ['/api/v1/billing/cost/pricing-overrides'];
    const inputs = await loadAttentionInputs();

    expect(inputs.priceOverrides).to.eql([]);
    expect(inputs.usageSummary?.total_requests).to.equal(3);
  });

  it('opens no upgrade dialog when a plan gate refuses an input', async () => {
    // Founder decision of 2026-09-16: the paywall modal appears only on a
    // user action. Nobody asked for this list: it loads with the dashboard.
    gated = ['/api/v1/billing/cost/pricing-overrides'];
    const seen: Event[] = [];
    const listener = (event: Event) => seen.push(event);
    window.addEventListener('show-upgrade-modal', listener);
    try {
      const inputs = await loadAttentionInputs();
      expect(seen, 'no upgrade dialog from a background load').to.have.length(
        0
      );
      expect(inputs.priceOverrides).to.eql([]);
      // The rest of the page still loads: one refused input is not an outage.
      expect(inputs.usageSummary?.total_requests).to.equal(3);
      expect(inputs.approvals).to.have.length(1);
    } finally {
      window.removeEventListener('show-upgrade-modal', listener);
    }
  });

  it('skips the budget call when billing is off', async () => {
    await loadAttentionInputs({ includeBudgetPolicies: false });
    expect(
      requestedUrls().some((url) => url.startsWith('/api/v1/budget/policies'))
    ).to.be.false;
  });

  it('fetches answered requests for the Needs you lane unless told not to', async () => {
    await loadAttentionInputs();
    expect(
      requestedUrls().some(
        (url) =>
          url.startsWith('/api/v1/approval-requests') &&
          url.includes('status=approved') &&
          url.includes('uncollected_human_items=true')
      )
    ).to.be.true;
    expect(
      requestedUrls().some(
        (url) =>
          url.includes('status=pending') &&
          url.includes('uncollected_human_items')
      )
    ).to.be.false;
    // A skipped to-do is declined, and is an answer too.
    expect(
      requestedUrls().some(
        (url) =>
          url.startsWith('/api/v1/approval-requests') &&
          url.includes('status=declined') &&
          url.includes('uncollected_human_items=true')
      )
    ).to.be.true;
  });

  it('does not fetch an input the caller passed', async () => {
    const inputs = await loadAttentionInputs({
      // The Overview strip does not draw the answered lane.
      includeAnsweredItems: false,
      prefetched: {
        approvals: [{ id: 'shared-approval', status: 'pending' } as any],
        agents: [{ id: 'shared-agent' } as any],
        sessions: [{ id: 'shared-session' } as any],
        executions: [{ id: 'shared-execution', status: 'FAILED' } as any],
        budgetPolicies: [{ id: 'shared-policy' } as any],
        usageSummary: { total_requests: 99 } as any,
      },
    });
    const urls = requestedUrls();

    expect(urls.some((url) => url.startsWith('/api/v1/approval-requests'))).to
      .be.false;
    expect(urls.some((url) => url.startsWith('/api/v1/agents'))).to.be.false;
    // The list, not the summary setting under the same prefix.
    expect(urls.some((url) => /^\/api\/v1\/runtime-sessions(\?|$)/.test(url)))
      .to.be.false;
    expect(urls.some((url) => url.startsWith('/api/v1/flows/executions'))).to.be
      .false;
    expect(urls.some((url) => url.startsWith('/api/v1/budget/policies'))).to.be
      .false;
    expect(
      urls.some((url) =>
        url.startsWith('/api/v1/account/gateway-usage/summary')
      )
    ).to.be.false;

    // The two inputs nobody shared are still fetched.
    expect(
      urls.some((url) =>
        url.startsWith('/api/v1/account/gateway-usage/search')
      ),
      'gateway failures still fetched'
    ).to.be.true;
    expect(urls.some((url) => url.startsWith('/api/v1/attention/dismissals')))
      .to.be.true;

    expect(inputs.approvals?.map((approval) => approval.id)).to.eql([
      'shared-approval',
    ]);
    expect(inputs.agents?.[0].id).to.equal('shared-agent');
    expect(inputs.sessions?.[0].id).to.equal('shared-session');
    expect(inputs.executions?.[0].id).to.equal('shared-execution');
    expect(inputs.budgetPolicies?.[0].id).to.equal('shared-policy');
    expect(inputs.usageSummary?.total_requests).to.equal(99);
  });

  it('still filters expired approvals the caller passed', async () => {
    const inputs = await loadAttentionInputs({
      prefetched: {
        approvals: [
          { id: 'live', status: 'pending' } as any,
          {
            id: 'expired',
            status: 'pending',
            expires_at: new Date(Date.now() - 3600_000).toISOString(),
          } as any,
        ],
      },
    });

    expect(inputs.approvals?.map((approval) => approval.id)).to.eql(['live']);
  });

  it('fetches the inputs the caller did not pass', async () => {
    await loadAttentionInputs({ prefetched: { agents: [] } });
    const urls = requestedUrls();

    expect(urls.some((url) => url.startsWith('/api/v1/agents'))).to.be.false;
    expect(urls.some((url) => url.startsWith('/api/v1/approval-requests'))).to
      .be.true;
    expect(urls.some((url) => url.startsWith('/api/v1/runtime-sessions'))).to.be
      .true;
    expect(
      urls.some((url) =>
        url.startsWith('/api/v1/account/gateway-usage/summary')
      )
    ).to.be.true;
  });
});
