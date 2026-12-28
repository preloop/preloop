import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import {
  setNewConsoleForTest,
  resetConsolePreferencesForTest,
} from '../../utils/console-preferences';
import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import type { LitElement } from 'lit';
import sinon from 'sinon';
import { loadShoelaceTokens } from '../../utils/test-shoelace-theme';
import '../../components/view-header.ts';
import './cost-view.ts';
import { CostView, ceilToMinute, sortColumnsToList } from './cost-view';
import { RepriceJobStatusElement } from '../../components/reprice-job-status';
import { invalidateApiCaches } from '../../api';
import { resolveTimeRange, type TimeRangeKey } from '../../utils/time-range';

/** Pages that load on demand can need longer than the default second. */
const SLOW = 5000;

describe('CostView', () => {
  let fetchStub: sinon.SinonStub;
  let accountPayload: Record<string, unknown>;
  let originalUrl: string;
  let accountStatus = 200;
  let profilePayload: Record<string, unknown> | null;
  let summaryStatus: number;
  let membershipsPayload: unknown[] = [];
  // Per-test copy of the payload so a test can add fields (e.g. the imported
  // usage block) without leaking into the others.
  let summaryPayload: Record<string, unknown>;
  let holdDetail: Promise<void> | null = null;
  // Per-test accounting self-check answer (GET /cost/health).
  let healthPayload: Record<string, unknown>;
  // Per-test feature flags; banner tests enable the override UI.
  let featuresPayload: Record<string, unknown>;
  // Per-test reprice POST response; set by banner tests.
  let jobStatus: Record<string, unknown>;
  let repriceResult: Record<string, unknown>;
  let onReprice: (() => void) | null;
  // Per-test plan gate: 402 is what an account without the capability gets.
  let overridesGated = false;
  // The override list the endpoint answers with, the writes it received, and
  // an optional refusal for the write tests.
  let overridePayload: Record<string, unknown>[];
  let overrideWrites: { url: string; method: string; body: unknown }[];
  let overrideWriteFailure: { status: number; detail: string } | null;
  // Holds the list GET open, so a test can choose when an in-flight re-read
  // lands relative to what the reader does next.
  let holdOverrideList: Promise<void> | null = null;
  // Holds the headline summary open, to see what paints before it lands.
  let holdHealth: Promise<void> | null = null;
  let holdSummary: Promise<void> | null = null;

  // One override per shape worth reading: a live negotiated rate on a model
  // the console knows, and a switched-off interim $0 row on one it does not.
  const activeOverride = {
    id: 'override-active-1',
    account_id: 'account-1',
    ai_model_id: 'model-1',
    provider_name: 'openai',
    model_alias: 'gpt-test',
    currency: 'USD',
    fx_rate_to_usd: null,
    input_price_per_1k: 0.002,
    output_price_per_1k: 0.008,
    cache_read_input_price_per_1k: 0.0002,
    cache_creation_input_price_per_1k: 0.00025,
    price_per_1k: null,
    request_price: 0.01,
    discount_percent: null,
    prepaid_token_balance: null,
    prepaid_credit_balance_usd: null,
    effective_from: '2026-03-01T00:00:00Z',
    effective_until: null,
    is_active: true,
    notes: 'Negotiated with vendor.example.com until the contract is renewed.',
    created_at: '2026-02-20T09:00:00Z',
    updated_at: '2026-02-20T09:00:00Z',
  };
  const inactiveOverride = {
    ...activeOverride,
    id: 'override-inactive-1',
    ai_model_id: null,
    provider_name: 'example-provider',
    model_alias: 'example-provider/muse-spark',
    input_price_per_1k: 0,
    output_price_per_1k: 0,
    cache_read_input_price_per_1k: null,
    cache_creation_input_price_per_1k: null,
    request_price: null,
    effective_from: '2026-01-05T00:00:00Z',
    effective_until: '2026-02-01T00:00:00Z',
    is_active: false,
    notes: null,
    created_at: '2026-01-05T09:00:00Z',
  };

  const formatDay = (value: string) =>
    new Intl.DateTimeFormat(undefined, {
      month: 'short',
      day: 'numeric',
      year: 'numeric',
    }).format(new Date(value));

  const summary = {
    period_start: '2026-03-01T00:00:00Z',
    period_end: '2026-03-31T00:00:00Z',
    total_requests: 12,
    successful_requests: 11,
    failed_requests: 1,
    token_usage: {
      prompt_tokens: 200,
      completion_tokens: 100,
      total_tokens: 300,
    },
    estimated_cost: 8.5,
    budget: {
      monthly_limit_usd: 100,
      soft_limit_usd: 80,
      current_spend_usd: 8.5,
      soft_limit_exceeded: false,
      hard_limit_exceeded: false,
    },
    requests_by_day: [],
    usage_by_model: [
      {
        ai_model_id: 'model-1',
        model_alias: 'gpt-test',
        provider_name: 'openai',
        request_count: 5,
        token_usage: {
          prompt_tokens: 100,
          completion_tokens: 50,
          total_tokens: 150,
        },
        estimated_cost: 8.5,
      },
    ],
    usage_by_flow: [],
    usage_by_session: [
      {
        runtime_session_id: 'runtime-session-1',
        session_source_type: 'managed_agent',
        session_source_id: 'agent-1',
        agent_id: 'agent-1',
        agent_name: 'Ops Agent',
        title: 'Agent Session',
        flow_execution_id: null,
        flow_id: null,
        flow_name: null,
        session_reference: 'Agent Session',
        model_alias: 'gpt-test',
        provider_name: 'openai',
        request_count: 5,
        token_usage: {
          prompt_tokens: 100,
          completion_tokens: 50,
          total_tokens: 150,
        },
        estimated_cost: 8.5,
        last_request_at: '2026-03-07T10:00:00Z',
      },
    ],
  };

  beforeEach(() => {
    accountStatus = 200;
    profilePayload = null;
    summaryStatus = 200;
    membershipsPayload = [];
    originalUrl =
      window.location.pathname + window.location.search + window.location.hash;
    accountPayload = {
      id: '00000000-0000-4000-8000-000000000001',
      organization_name: 'Example account',
    };
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    summaryPayload = { ...summary };
    healthPayload = { window_hours: 24, checks: [], status: 'skip' };
    featuresPayload = { billing: true };
    overridesGated = false;
    overridePayload = [];
    overrideWrites = [];
    overrideWriteFailure = null;
    holdOverrideList = null;
    holdSummary = null;
    onReprice = null;
    jobStatus = {
      id: 'job-1',
      status: 'succeeded',
      rows_examined: 2,
      rows_updated: 1,
      rows_skipped: 1,
    };
    repriceResult = {
      submitted_async: false,
      rows_examined: 0,
      rows_updated: 0,
      rows_skipped: 0,
      cost_before: null,
      cost_after: null,
      dry_run: false,
    };
    fetchStub = sinon.stub(window, 'fetch');
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.endsWith('/api/v1/auth/users/me')) {
          return new Response(JSON.stringify(profilePayload ?? {}), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        if (url.includes('/api/v1/account/details'))
          return new Response(JSON.stringify(accountPayload), {
            status: accountStatus,
          });
        if (url.includes('/api/v1/billing/cost/reprice/')) {
          return new Response(JSON.stringify(jobStatus));
        }
        if (url.includes('/api/v1/billing/cost/reprice')) {
          onReprice?.();
          return new Response(JSON.stringify(repriceResult), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (url.includes('/api/v1/billing/cost/pricing-overrides')) {
          const method = (init?.method || 'GET').toUpperCase();
          if (method !== 'GET') {
            overrideWrites.push({
              url,
              method,
              body: init?.body ? JSON.parse(String(init.body)) : null,
            });
            if (overrideWriteFailure) {
              return new Response(
                JSON.stringify({ detail: overrideWriteFailure.detail }),
                {
                  status: overrideWriteFailure.status,
                  headers: { 'Content-Type': 'application/json' },
                }
              );
            }
            if (method === 'DELETE') {
              // The account really loses the row, so the reload that follows
              // shows what a reader would see after a successful removal.
              const id = url.split('/').pop();
              overridePayload = overridePayload.filter(
                (row) => row.id !== decodeURIComponent(String(id))
              );
            }
            if (method === 'DELETE') {
              return new Response(null, { status: 204 });
            }
            return new Response(JSON.stringify(overridePayload[0] ?? {}), {
              status: 200,
              headers: { 'Content-Type': 'application/json' },
            });
          }
          if (holdOverrideList) await holdOverrideList;
          return new Response(
            JSON.stringify(
              overridesGated
                ? {
                    detail: {
                      code: 'upgrade_required',
                      feature: 'price_overrides',
                    },
                  }
                : overridePayload
            ),
            {
              status: overridesGated ? 402 : 200,
              headers: { 'Content-Type': 'application/json' },
            }
          );
        }
        if (url.includes('/api/v1/cost/health')) {
          if (holdHealth) await holdHealth;
          return new Response(JSON.stringify(healthPayload), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (url.includes('/api/v1/cost/work-items')) {
          return new Response(
            JSON.stringify({
              period_start: '2026-03-01T00:00:00Z',
              period_end: '2026-03-31T00:00:00Z',
              groups: [],
              total_groups: 0,
              estimated_cost: 0,
              total_tokens: 0,
              truncated: false,
              split_rule: 'equal',
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        if (url.includes('/api/v1/cost/summary')) {
          if (holdSummary) await holdSummary;
          if (holdDetail && !url.includes('include_breakdown=false'))
            await holdDetail;
          return new Response(JSON.stringify(summaryPayload), {
            status: summaryStatus,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (url.includes('/api/v1/agents'))
          return new Response(JSON.stringify({ items: [] }));
        if (url.includes('/api/v1/users'))
          return new Response(JSON.stringify({ users: [] }));
        if (url.includes('/api/v1/ai-models')) {
          return new Response(JSON.stringify([]), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (url.includes('/api/v1/me/memberships')) {
          return new Response(JSON.stringify(membershipsPayload), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (url.includes('/api/v1/auth/switch-account')) {
          return new Response(
            JSON.stringify({
              access_token: 'switched-access-token',
              refresh_token: 'switched-refresh-token',
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        if (url.includes('/api/v1/features')) {
          return new Response(JSON.stringify({ features: featuresPayload }), {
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
        return new Response('{}', { status: 200 });
      }
    );
  });

  afterEach(() => {
    holdDetail = null;
    window.history.replaceState({}, '', originalUrl);
    fetchStub.restore();
    localStorage.clear();
    sessionStorage.clear();
    invalidateApiCaches();
  });

  it('gives pricing its own page without a spend chart', async () => {
    history.replaceState({}, '', '/console/spend?panel=pricing');
    featuresPayload = { billing: true, model_price_overrides: true };
    setNewConsoleForTest(true);
    try {
      const element = await fixture<CostView>(html`<cost-view></cost-view>`);
      await waitUntil(() =>
        element.shadowRoot!.querySelector('#panel-pricing')
      );
      const root = element.shadowRoot!;
      expect(location.pathname).to.equal('/console/spend/pricing');
      expect(root.querySelector('spend-pricing-models') !== null).to.equal(
        true
      );
      expect(root.querySelector('spend-chart') === null).to.equal(true);
      expect(
        [...root.querySelectorAll('sl-button')].some(
          (b) => b.textContent!.trim() === 'Apply to past usage'
        )
      ).to.equal(true);
    } finally {
      resetConsolePreferencesForTest();
    }
  });

  describe('expensive tool definitions on a direct link to Tools', () => {
    const NONE = 'No expensive tool definitions flagged';

    async function open(features: Record<string, boolean>, status = 200) {
      history.replaceState({}, '', '/console/cost?tab=tools');
      featuresPayload = features;
      const asked: ((response: Response) => void)[] = [];
      fetchStub
        .withArgs(sinon.match(/billing\/cost\/tool-flags/))
        .callsFake(() => new Promise((resolve) => asked.push(resolve)));
      const element = await fixture<CostView>(html`<cost-view></cost-view>`);
      await waitUntil(
        () => element['pricingContextReady'] && element['summary']
      );
      return {
        element,
        asked,
        reply: (flags: object[]) =>
          asked[0](new Response(JSON.stringify({ flags }), { status })),
        said: () => element.shadowRoot!.textContent!.includes(NONE),
      };
    }

    it('asks once the features are known and says nothing before the answer', async () => {
      const view = await open({
        billing: true,
        provider_billing_reconciliation: true,
      });
      await waitUntil(() => view.asked.length > 0, 'the analysis is read');
      expect(view.said()).to.equal(false);
      view.reply([]);
      await waitUntil(view.said);
      expect(view.asked).to.have.length(1);
    });

    it('says nothing when the analysis cannot be read', async () => {
      const failed = await open(
        { billing: true, provider_billing_reconciliation: true },
        500
      );
      await waitUntil(() => failed.asked.length > 0);
      failed.reply([]);
      await new Promise((resolve) => setTimeout(resolve, 50));
      expect(failed.said()).to.equal(false);
    });

    it('asks again on Retry after a failed read', async () => {
      const view = await open({
        billing: true,
        provider_billing_reconciliation: true,
      });
      await waitUntil(() => view.asked.length === 1);
      view.reply([]);
      await waitUntil(view.said);
      // Opened with the features known, the read belongs to the tab.
      const { element, asked } = view;
      element['toolFlagCount'] = null;
      element['toolFlagsAsked'] = undefined;
      element['loadedTabs'] = new Set();
      void element['loadTab']('tools');
      await waitUntil(() => asked.length === 2);
      asked[1](new Response('{}', { status: 500 }));
      await waitUntil(() => element['sectionStates'].tools === 'error');
      expect(view.said()).to.equal(false);
      void element['loadTab']('tools');
      await waitUntil(() => asked.length === 3, 'Retry reads it again');
      asked[2](new Response(JSON.stringify({ flags: [] })));
      await waitUntil(view.said);
    });

    it('asks for nothing where the server has no such analysis', async () => {
      const view = await open({ billing: true });
      await new Promise((resolve) => setTimeout(resolve, 50));
      expect(view.asked).to.have.length(0);
      expect(view.said()).to.equal(false);
    });
  });

  it('shows prices before the totals answer', async () => {
    history.replaceState({}, '', '/console/spend/pricing');
    featuresPayload = { billing: true, model_price_overrides: true };
    let release!: () => void;
    holdSummary = new Promise<void>((resolve) => (release = resolve));
    setNewConsoleForTest(true);
    try {
      const element = await fixture<CostView>(html`<cost-view></cost-view>`);
      await waitUntil(() =>
        element.shadowRoot!.querySelector('#panel-pricing')
      );
      expect(element['loading']).to.equal(true);
    } finally {
      release();
      holdSummary = null;
      resetConsolePreferencesForTest();
    }
  });

  it('puts the breakdown before the totals and leaves imports to their page', async () => {
    history.replaceState({}, '', '/console/spend/breakdowns?tab=models');
    featuresPayload = { billing: true, provider_billing_reconciliation: true };
    setNewConsoleForTest(true);
    try {
      const element = await fixture<CostView>(html`<cost-view></cost-view>`);
      const root = element.shadowRoot!;
      await waitUntil(() => root.querySelector('budget-health-card'));
      const tabs = [...root.querySelectorAll('sl-tab')].map((t) => t.panel);
      expect(tabs).to.eql([
        'agents',
        'models',
        'tools',
        'sessions',
        'users',
        'work-items',
        'issues',
      ]);
      const order = root
        .querySelector('sl-tab-group')!
        .compareDocumentPosition(root.querySelector('spend-chart')!);
      expect(Boolean(order & Node.DOCUMENT_POSITION_FOLLOWING)).to.equal(true);
      expect(root.querySelector('#panel-pricing') === null).to.equal(true);
    } finally {
      resetConsolePreferencesForTest();
    }
  });

  it('gives imports and reconciliation their own page', async () => {
    history.replaceState({}, '', '/console/spend/imports');
    featuresPayload = { billing: true, provider_billing_reconciliation: true };
    setNewConsoleForTest(true);
    try {
      const element = await fixture<CostView>(html`<cost-view></cost-view>`);
      const root = element.shadowRoot!;
      await waitUntil(
        () =>
          root.querySelector('copilot-usage-panel') &&
          root.textContent!.includes('Connect provider')
      );
      expect(root.querySelector('sl-tab-group') === null).to.equal(true);
      expect(root.querySelector('spend-chart') === null).to.equal(true);
      // The button is as wide as its words, not as the form.
      const form = root.querySelector<HTMLElement>('.connection-form')!;
      expect(form.querySelector('sl-button')!.offsetWidth).to.be.below(
        form.offsetWidth / 2
      );
    } finally {
      resetConsolePreferencesForTest();
    }
  });

  it('opens only the selected run from Open Spend', async () => {
    history.replaceState({}, '', '/console/spend?flow_execution_id=RUN-1');
    const cache = new ConsoleReadCache({
      person: 'self',
      effectivePerson: 'self',
      scope: 'scope',
      accessRevision: '1',
      account: 'account',
    });
    setConsoleSession({ enabled: true, permissions: null, cache });
    setNewConsoleForTest(true);
    try {
      fetchStub.withArgs(sinon.match(/cases\/run\/RUN-1$/)).resolves(
        new Response(
          JSON.stringify({
            id: 'run-1',
            flow_name: 'Review',
            status: 'FAILED',
            cost: {
              estimated_cost: 106.061393,
              metered: true,
              api_requests: 42,
              total_tokens: 12000,
            },
            publications: [
              { repository: 'example/project', pull_request: '42' },
            ],
          })
        )
      );
      const element = await fixture<CostView>(html`<cost-view></cost-view>`);
      await waitUntil(() =>
        element.shadowRoot!.textContent?.includes('$106.06')
      );
      expect(element.shadowRoot!.textContent).to.include('example/project');
      expect(element.shadowRoot!.querySelector('spend-console')).to.equal(null);
      expect(
        fetchStub
          .getCalls()
          .filter((c) => String(c.args[0]).endsWith('/cases/run/RUN-1'))
      ).to.have.length(1);
    } finally {
      cache.dispose();
      setConsoleSession(null);
      resetConsolePreferencesForTest();
    }
  });

  it('opens no upgrade dialog when the override list is gated', async () => {
    // This list decorates the page on load. Founder decision of 2026-09-16:
    // the paywall modal appears only on a user action.
    featuresPayload = { billing: true, model_price_overrides: true };
    overridesGated = true;
    const seen: Event[] = [];
    const listener = (event: Event) => seen.push(event);
    window.addEventListener('show-upgrade-modal', listener);
    try {
      const element = (await fixture(
        html`<cost-view></cost-view>`
      )) as CostView;
      await waitUntil(
        () => (element as unknown as { loading: boolean }).loading === false
      );
      await element.updateComplete;
      expect(seen, 'no dialog on page load').to.have.length(0);
      expect(
        (element as unknown as { pricingOverrides: unknown[] }).pricingOverrides
      ).to.eql([]);
    } finally {
      window.removeEventListener('show-upgrade-modal', listener);
    }
  });

  it('focuses Issues and changes the selected breakdown while the headline is pending', async () => {
    history.replaceState(
      {},
      '',
      '/console/cost/spend?tab=issues&range=last-7&as_of=2026-03-08T15:00:00.000Z'
    );
    let release!: () => void;
    holdSummary = new Promise<void>((resolve) => (release = resolve));
    const el = await fixture<CostView>(html`<cost-view></cost-view>`);
    const root = el.shadowRoot!;
    try {
      const heading = root.querySelector('[data-breakdown]')!;
      expect(heading.getAttribute('aria-label')).to.equal('Spend by Issues');
      expect(root.activeElement).to.equal(heading);
      const picker = heading.querySelector('sl-select')!;
      await picker.updateComplete;
      picker.value = 'models';
      picker.dispatchEvent(new CustomEvent('sl-change'));
      await waitUntil(() => el['activeTab'] === 'models');
      expect(el['loading']).to.equal(true);
      expect(new URLSearchParams(location.search).get('tab')).to.equal(
        'models'
      );
    } finally {
      release();
    }
    await waitUntil(() => el['loadedTabs'].has('models'));
    const link = root.querySelector(
      'sl-tab-panel[name=models] a.investigation'
    ) as HTMLAnchorElement;
    const url = new URL(link.href);
    expect(url.pathname).to.equal('/console/cost/gateway');
    expect(url.searchParams.get('model')).to.equal('gpt-test');
    expect(url.searchParams.get('provider')).to.equal('openai');
    expect(url.searchParams.get('as_of')).to.equal('2026-03-08T15:00:00.000Z');
  });

  it('puts every breakdown in one choice, without a second row of tabs', async () => {
    setNewConsoleForTest(true);
    history.replaceState({}, '', '/console/spend/breakdowns');
    try {
      const el = await fixture<CostView>(html`<cost-view></cost-view>`);
      const root = el.shadowRoot!;
      await waitUntil(() => el['loadedTabs'].has('agents'));
      const group = root.querySelector('sl-tab-group')!;
      await group.updateComplete;
      const nav = group.shadowRoot!.querySelector('[part~="nav"]')!;
      expect(nav.getClientRects().length).to.equal(0);
      const choices = [
        ...root.querySelectorAll('[data-breakdown] sl-option'),
      ].map((option) => option.getAttribute('value'));
      const tabs = [...group.querySelectorAll('sl-tab')].map((tab) =>
        tab.getAttribute('panel')
      );
      expect(choices).to.include.members(tabs);
    } finally {
      resetConsolePreferencesForTest();
    }
  });

  it('exports only the disjoint estimate fields and gates agent drilldown', async () => {
    profilePayload = { permissions: ['view_cost'] };
    summaryPayload = {
      ...summary,
      attribution: [
        {
          key: 'agent:1',
          agent_id: '1',
          name: 'Worker',
          request_count: 2,
          estimated_cost: 3,
          token_usage: summary.token_usage,
          excerpt: 'excluded',
        },
        ...['a', 'b'].map((id) => ({
          key: 'principal:' + JSON.stringify(['runtime', id]),
          name: 'Worker',
          agent_id: null,
          flow_id: null,
          request_count: 1,
          estimated_cost: 1,
          token_usage: summary.token_usage,
        })),
      ],
    };
    const el = await fixture<CostView>(html`<cost-view></cost-view>`);
    await waitUntil(() => el['loadedTabs'].has('agents'));
    expect(el.shadowRoot!.querySelector('a[href*="agent="]')).not.to.exist;
    const blob = sinon.stub(URL, 'createObjectURL').returns('blob:test');
    const click = sinon.stub(HTMLAnchorElement.prototype, 'click');
    try {
      el.shadowRoot!.querySelector<HTMLElement>(
        '[data-export-attribution]'
      )!.click();
      const report = JSON.parse(await (blob.firstCall.args[0] as Blob).text());
      expect(
        report.attribution.map((row: { key: string }) => row.key)
      ).to.deep.equal([
        'agent:1',
        'principal:["runtime","a"]',
        'principal:["runtime","b"]',
      ]);
      expect(report.attribution[0].estimated_cost_usd).to.equal(3);
      expect(report.attribution[0]).not.to.have.property('excerpt');
      expect(report).not.to.have.property('budget');
      expect(click.calledOnce).to.equal(true);
    } finally {
      click.restore();
      blob.restore();
    }
  });

  it('renders accessible cost metrics and tables after load', async () => {
    const element = (await fixture(html`<cost-view></cost-view>`)) as CostView;
    // The agent breakdown renders separately from the headline summary.
    await waitUntil(
      () =>
        element.shadowRoot?.querySelector('table[aria-label="Spend by agent"]'),
      'Spend by agent table did not render'
    );

    const metrics = element.shadowRoot?.querySelector(
      '[aria-label="Cost summary metrics"]'
    );
    expect(metrics).to.exist;

    const agentTable = element.shadowRoot?.querySelector(
      'table[aria-label="Spend by agent"]'
    );
    expect(agentTable).to.exist;
    expect(agentTable?.querySelector('th[scope="col"]')).to.exist;
  });

  it('uses complete flow totals when the recent session breakdown is capped', async () => {
    const flow = {
      flow_id: 'flow-review',
      flow_name: 'Review Flow',
      request_count: 1000,
      token_usage: {
        prompt_tokens: 4000,
        completion_tokens: 1000,
        total_tokens: 5000,
      },
      estimated_cost: 42,
    };
    summaryPayload = {
      ...summary,
      usage_by_flow: [
        flow,
        {
          ...flow,
          flow_id: 'flow-older',
          flow_name: 'Older Flow',
          estimated_cost: 6,
        },
        { ...flow, flow_id: null, flow_name: null, estimated_cost: 8.5 },
      ],
      // The backend returns only the newest 250 session/model slices. The
      // flow aggregate includes older requests and flows outside that page.
      usage_by_session: [
        ...Array.from({ length: 249 }, (_, index) => ({
          ...summary.usage_by_session[0],
          runtime_session_id: `flow-session-${index}`,
          agent_id: null,
          agent_name: null,
          flow_id: flow.flow_id,
          flow_name: flow.flow_name,
          request_count: 1,
          estimated_cost: 0.02,
        })),
        summary.usage_by_session[0],
      ],
    };
    const element = await fixture<CostView>(html`<cost-view></cost-view>`);
    await waitUntil(() => !element['loading']);
    await element.updateComplete;
    const groups = element['buildAgentGroups']();
    const review = groups.find((row) => row.flowId === flow.flow_id)!;
    expect(review.cost).to.equal(42);
    expect(review.requests).to.equal(1000);
    expect(review.totalTokens).to.equal(5000);
    expect(review.tokenUsage).to.deep.equal(flow.token_usage);
    expect(groups.find((row) => row.flowId === 'flow-older')?.cost).to.equal(6);
    expect(groups.find((row) => row.agentId === 'agent-1')?.cost).to.equal(8.5);
    expect(groups).to.have.length(3);
    // Summary loading completes before the lazy Agents tab has rendered.
    await waitUntil(
      () =>
        !!element.shadowRoot!.querySelector(
          'a[href="/console/flows/flow-review"]'
        ),
      'the complete flow total row did not render',
      { timeout: 5000 }
    );
    const flowLink = element.shadowRoot!.querySelector(
      'a[href="/console/flows/flow-review"]'
    )!;
    expect(flowLink.closest('tr')!.textContent).to.contain('$42.00');
    // Flows stand under their own heading, never in the list of agents.
    const table = (label: string) =>
      element.shadowRoot!.querySelector(`table[aria-label="${label}"]`)!;
    expect(flowLink.closest('table')).to.equal(table('Spend by flow'));
    expect(table('Spend by agent').textContent).not.to.contain('Review Flow');
    expect(table('Spend by agent').querySelectorAll('tbody tr')).to.have.length(
      1
    );
    expect(
      [...element.shadowRoot!.querySelectorAll('.breakdown-part')].map(
        (h) => h.textContent
      )
    ).to.deep.equal(['Agents', 'Flows']);
  });

  it('counts a flow request only once when its session also names an agent', async () => {
    summaryPayload = {
      ...summary,
      usage_by_flow: [
        {
          flow_id: 'flow-review',
          flow_name: 'Review Flow',
          request_count: 5,
          token_usage: summary.token_usage,
          estimated_cost: 8.5,
        },
      ],
      usage_by_session: [
        {
          ...summary.usage_by_session[0],
          flow_id: 'flow-review',
          flow_name: 'Review Flow',
        },
      ],
    };
    const element = await fixture<CostView>(html`<cost-view></cost-view>`);
    await waitUntil(() => !element['loading']);
    const groups = element['buildAgentGroups']();
    expect(groups).to.have.length(1);
    expect(groups[0].flowId).to.equal('flow-review');
    expect(groups[0].cost).to.equal(8.5);
  });

  it('does not replace an empty flow aggregate with a partial session total', async () => {
    summaryPayload = {
      ...summary,
      usage_by_flow: [],
      usage_by_session: [
        {
          ...summary.usage_by_session[0],
          agent_id: null,
          agent_name: null,
          flow_id: 'flow-review',
          flow_name: 'Review Flow',
        },
      ],
    };
    const element = await fixture<CostView>(html`<cost-view></cost-view>`);
    await waitUntil(() => !element['loading']);
    expect(element['buildAgentGroups']()).to.have.length(0);
  });

  it('puts the token split ahead of the money in the agent table', async () => {
    summaryPayload = {
      ...summary,
      usage_by_session: [
        {
          ...summary.usage_by_session[0],
          token_usage: {
            prompt_tokens: 12400,
            completion_tokens: 3100,
            total_tokens: 15500,
            input_tokens: 12400,
            output_tokens: 3100,
            cache_read_tokens: 8200,
            cache_write_tokens: 0,
            uncached_input_tokens: 3900,
            cache_hit_ratio: 0.6777,
          },
        },
      ],
    };
    const element = (await fixture(html`<cost-view></cost-view>`)) as CostView;
    const agentTable = () =>
      element.shadowRoot?.querySelector('table[aria-label="Spend by agent"]');
    await waitUntil(agentTable, 'Spend by agent table did not render');

    const table = agentTable()!;
    const headers = Array.from(table.querySelectorAll('th')).map((th) =>
      (th.textContent || '').replace(/\s+/g, ' ').trim()
    );
    const tokenIndex = headers.findIndex((header) =>
      header.startsWith('Tokens')
    );
    const costIndex = headers.findIndex((header) => header.startsWith('Cost'));
    expect(tokenIndex).to.be.greaterThan(-1);
    expect(costIndex).to.be.greaterThan(-1);
    expect(tokenIndex).to.be.lessThan(costIndex);

    const figures = table.querySelector('token-figures') as HTMLElement & {
      updateComplete: Promise<unknown>;
    };
    expect(figures).to.exist;
    await figures.updateComplete;
    const text = (figures.shadowRoot?.textContent || '').replace(/\s+/g, ' ');
    expect(text).to.contain('12.4K in');
    expect(text).to.contain('3.1K out');
    // Expanded on this page: the hit and miss counts, not just the rate.
    expect(text).to.contain('8.2K hit');
    expect(text).to.contain('3.9K miss');
  });

  it('states tokens before cost per user, summed across their sessions', async () => {
    summaryPayload = {
      ...summary,
      usage_by_session: [
        {
          ...summary.usage_by_session[0],
          token_usage: {
            prompt_tokens: 1000,
            completion_tokens: 200,
            total_tokens: 1200,
            input_tokens: 1000,
            output_tokens: 200,
            cache_read_tokens: 600,
            cache_write_tokens: 0,
            uncached_input_tokens: 400,
            cache_hit_ratio: 0.6,
          },
        },
        {
          ...summary.usage_by_session[0],
          runtime_session_id: 'runtime-session-2',
          token_usage: {
            prompt_tokens: 1000,
            completion_tokens: 200,
            total_tokens: 1200,
            input_tokens: 1000,
            output_tokens: 200,
            cache_read_tokens: 400,
            cache_write_tokens: 0,
            uncached_input_tokens: 600,
            cache_hit_ratio: 0.4,
          },
        },
      ],
    };
    const element = (await fixture(html`<cost-view></cost-view>`)) as CostView;
    await waitUntil(
      () => (element as unknown as { loading: boolean }).loading === false
    );
    await element['handleTabShow'](
      new CustomEvent('sl-tab-show', { detail: { name: 'users' } })
    );
    await element.updateComplete;

    const table = element.shadowRoot!.querySelector(
      'table[aria-label="Spend by user"]'
    )!;
    const headers = Array.from(table.querySelectorAll('th')).map((th) =>
      (th.textContent || '').replace(/\s+/g, ' ').trim()
    );
    const tokenIndex = headers.findIndex((header) =>
      header.startsWith('Tokens')
    );
    const costIndex = headers.findIndex((header) => header.startsWith('Cost'));
    expect(tokenIndex).to.be.greaterThan(-1);
    expect(tokenIndex).to.be.lessThan(costIndex);

    const figures = table.querySelector('token-figures') as HTMLElement & {
      updateComplete: Promise<unknown>;
    };
    await figures.updateComplete;
    const text = (figures.shadowRoot?.textContent || '').replace(/\s+/g, ' ');
    expect(text).to.contain('2K in');
    expect(text).to.contain('400 out');
    // Two sessions at 60% and 40%: the merged rate is read off the merged
    // counts, not averaged.
    expect(text).to.contain('1K hit');
    expect(text).to.contain('1K miss');
    // The tab groups the recent-session window and says how much of the
    // range that covers.
    const coverage = element.shadowRoot!.querySelector(
      '[data-testid="users-coverage"]'
    )!;
    expect(coverage.textContent).to.match(
      /Grouped from the 2 most recent sessions/
    );
    // The split wraps under the figure instead of pushing Cost out of a
    // 588px card at 1280 (cost-settings-2).
    expect(figures.hasAttribute('wrap')).to.be.true;
  });

  it('keeps two members with one name apart in the users tab', async () => {
    const element = (await fixture(html`<cost-view></cost-view>`)) as CostView;
    await waitUntil(
      () => (element as unknown as { loading: boolean }).loading === false
    );
    const session = summary.usage_by_session[0];
    summaryPayload = summary;
    element['agentOwnerMap'] = new Map([
      ['agent-a', { key: 'user-a', name: 'Jane Doe' }],
      ['agent-b', { key: 'user-b', name: 'Jane Doe' }],
    ]);
    element['summary'] = {
      ...summary,
      usage_by_session: ['agent-a', 'agent-b', 'agent-a'].map(
        (agent_id, index) => ({
          ...session,
          runtime_session_id: `session-${index}`,
          agent_id,
          estimated_cost: index + 1,
        })
      ),
      subscription_fees: {
        total: 7,
        currency: 'USD',
        other_currencies: [],
        unassigned: 0,
        by_user: [{ user_id: 'user-b', name: 'Jane Doe', amount: 7 }],
        by_subscription: [],
        unpriced: [],
      },
    } as unknown as (typeof element)['summary'];
    const rows = element['buildUserGroups']().map(
      ({ key, name, cost, fees }) => ({ key, name, cost, fees })
    );
    expect(rows).to.have.deep.members([
      { key: 'user-a', name: 'Jane Doe', cost: 4, fees: undefined },
      { key: 'user-b', name: 'Jane Doe', cost: 2, fees: 7 },
    ]);
  });

  it('carries the shared range control, restates the window and drops Refresh', async () => {
    const element = (await fixture(html`<cost-view></cost-view>`)) as CostView;
    await waitUntil(
      () => (element as unknown as { loading: boolean }).loading === false
    );
    await element.updateComplete;

    // One range vocabulary per page: the shared control, not a bare select.
    const range = element.shadowRoot?.querySelector('time-range-select');
    expect(range).to.exist;
    expect(
      element.shadowRoot?.querySelector('sl-select[label="Date range"]')
    ).to.equal(null);

    // The window the numbers cover is restated beside the control, and the
    // page says how fresh it is instead of offering a manual poll.
    const window = element.shadowRoot
      ?.querySelector('.range-window')
      ?.textContent?.replace(/\s+/g, ' ')
      .trim();
    expect(window).to.contain(' to ');
    // The read time is a clock time, not "just now": the page neither polls
    // nor subscribes, so a relative phrase painted once goes stale in place.
    expect(window).to.match(/read \d/);
    expect(window).to.not.contain('just now');
    expect(
      element.shadowRoot?.querySelector('.range-window')?.getAttribute('title')
    ).to.contain('Loaded');

    const buttons = Array.from(
      element.shadowRoot?.querySelectorAll('sl-button') || []
    ).map((button) => (button.textContent || '').trim());
    expect(buttons).to.not.include('Refresh');
  });

  it('labels stats with the window and prints counts compact', async () => {
    summaryPayload = {
      ...summary,
      total_requests: 32969,
      successful_requests: 32519,
      token_usage: {
        prompt_tokens: 810_400_000,
        completion_tokens: 13_700_000,
        total_tokens: 824_100_000,
      },
    };
    const element = (await fixture(html`<cost-view></cost-view>`)) as CostView;
    await waitUntil(
      () => (element as unknown as { loading: boolean }).loading === false
    );
    await element.updateComplete;

    const metrics = element.shadowRoot
      ?.querySelector('[aria-label="Cost summary metrics"]')
      ?.textContent?.replace(/\s+/g, ' ');
    expect(metrics).to.contain('$ est. · 30d');
    expect(metrics).to.contain('Requests · 30d');
    expect(metrics).to.contain('Tokens · 30d');
    expect(metrics).to.contain('33K');
    expect(metrics).to.contain('824.1M');
    expect(metrics).to.not.contain('824,100,000');

    // A delta is an arrow and a percentage, as on the Overview.
    const delta = (
      element as unknown as {
        percentDelta: (current: number, previous: number) => string;
      }
    ).percentDelta(24, 10);
    expect(delta).to.equal('▲ 140% vs prior 30d');
  });

  it('states the catalog age and offers the action that fixes a price', async () => {
    summaryPayload = {
      ...summary,
      price_catalog: {
        fetched_at: new Date(
          Date.now() - 55 * 24 * 60 * 60 * 1000
        ).toISOString(),
        model_count: 868,
      },
    };
    featuresPayload = { billing: true, model_price_overrides: true };
    const element = (await fixture(html`<cost-view></cost-view>`)) as CostView;
    await waitUntil(
      () => (element as unknown as { loading: boolean }).loading === false
    );
    await element.updateComplete;

    const line = Array.from(
      element.shadowRoot?.querySelectorAll('.metric-detail') || []
    )
      .map((node) => (node.textContent || '').replace(/\s+/g, ' ').trim())
      .find((text) => text.startsWith('Price catalog from'));
    expect(line, 'catalog provenance line').to.exist;
    expect(line).to.contain('(868 models), 55 days old.');
    // "Update recommended" with nothing to click became something to click.
    expect(line).to.not.contain('update recommended');
    // It opens a dialog, so it is a button: an anchor to "#panel-pricing"
    // could never resolve inside a shadow root.
    expect(element.shadowRoot?.querySelector('a.catalog-action')).to.equal(
      null
    );
    const action = element.shadowRoot?.querySelector(
      'button.catalog-action'
    ) as HTMLButtonElement | null;
    expect(action?.textContent?.trim()).to.equal('Override a price');
    action?.click();
    await element.updateComplete;
    expect(
      (element as unknown as { priceDialogOpen: boolean }).priceDialogOpen
    ).to.equal(true);
  });

  it('rounds the page clock up to the minute so reloads share a window', () => {
    expect(
      ceilToMinute(new Date('2026-11-07T21:53:12.345Z')).toISOString()
    ).to.equal('2026-11-07T21:54:00.000Z');
    expect(
      ceilToMinute(new Date('2026-11-07T21:53:00.000Z')).toISOString()
    ).to.equal('2026-11-07T21:53:00.000Z');
  });

  it('paints the totals before the comparison and breakdown reads finish', async () => {
    summaryPayload = { ...summary, estimated_cost: 4.25 };
    let release!: () => void;
    // Hold every breakdown read: the totals must paint without them.
    holdDetail = new Promise<void>((resolve) => (release = resolve));
    const element = (await fixture(html`<cost-view></cost-view>`)) as CostView;
    await waitUntil(
      () => (element as unknown as { loading: boolean }).loading === false
    );
    const summaryCalls = () =>
      fetchStub
        .getCalls()
        .map((call) => String(call.args[0]))
        .filter((url) => url.includes('/api/v1/cost/summary'))
        .map((url) => new URL(url, window.location.origin).searchParams);
    // The headline asks for totals only and carries no comparison window.
    const headline = summaryCalls()[0];
    expect(headline.get('include_breakdown')).to.equal('false');
    expect(headline.has('compare_start_date')).to.equal(false);
    expect(headline.getAll('breakdown')).to.deep.equal([]);
    // The comparison window is its own totals-only read.
    expect(
      summaryCalls().some(
        (params) =>
          params.get('include_breakdown') === 'false' &&
          params.get('start_date') !== headline.get('start_date')
      )
    ).to.equal(true);
    await waitUntil(
      () =>
        (
          element as unknown as {
            previousRangeSummary: { estimated_cost: number } | null;
          }
        ).previousRangeSummary?.estimated_cost === 4.25
    );
    release();
  });

  it('exposes loading status while analytics are fetched', async () => {
    const element = (await fixture(html`<cost-view></cost-view>`)) as CostView;
    await element.updateComplete;

    const loading = element.shadowRoot?.querySelector(
      '[role="status"][aria-busy="true"]'
    );
    expect(loading).to.exist;
  });

  it('lets the first tab selection steer the breakdown while totals load', async () => {
    let release!: () => void;
    holdSummary = new Promise<void>((resolve) => (release = resolve));
    const element = await fixture<CostView>(html`<cost-view></cost-view>`);
    const root = element.shadowRoot!;
    const tabs = root.querySelector('sl-tab-group');
    const healthCalls = () =>
      fetchStub
        .getCalls()
        .filter(({ args }) => String(args[0]).includes('/cost/health'));
    try {
      expect(tabs).to.exist;
      await waitUntil(() => healthCalls().length === 1);
      root
        .querySelector('sl-tab[panel=models]')!
        .dispatchEvent(
          new MouseEvent('click', { bubbles: true, composed: true })
        );
      await waitUntil(
        () => new URLSearchParams(location.search).get('tab') === 'models'
      );
      expect(costUrls()).to.have.length(1);
      expect(root.querySelector('[aria-label="Cost summary metrics"]')).not.to
        .exist;
      expect(root.querySelector('[data-section="models"][aria-busy=true]')).to
        .exist;
    } finally {
      release();
    }
    await waitUntil(() => element['loadedTabs'].has('models'));
    expect(root.querySelector('sl-tab-group')).to.equal(tabs);
    expect(healthCalls()).to.have.length(1);
    expect(costUrls().some((url) => url.includes('breakdown=models'))).to.be
      .true;
    expect(costUrls().some((url) => url.includes('projection=attribution'))).to
      .be.false;
  });

  it('shares only pending account health across range changes without holding totals', async () => {
    let release!: () => void;
    holdHealth = new Promise<void>((resolve) => (release = resolve));
    healthPayload = {
      checks: [
        {
          key: 'token_details_normalized',
          status: 'warn',
          detail: 'Check totals',
        },
      ],
    };
    const element = await fixture<CostView>(html`<cost-view></cost-view>`);
    const changeRange = async (value: string) => {
      element
        .shadowRoot!.querySelector('time-range-select')!
        .dispatchEvent(new CustomEvent('range-change', { detail: { value } }));
      await settled(element);
    };
    const healthCalls = () =>
      fetchStub
        .getCalls()
        .filter(({ args }) => String(args[0]).includes('/cost/health'));
    try {
      await settled(element);
      await changeRange('last-7');
      expect(healthCalls()).to.have.length(1);
      expect(
        element.shadowRoot!.querySelector('[aria-label="Cost summary metrics"]')
      ).to.exist;
    } finally {
      holdHealth = null;
      release();
    }
    await waitUntil(() =>
      element.shadowRoot!.querySelector('[aria-label="Accounting health"]')
    );
    await changeRange('last-30');
    expect(healthCalls()).to.have.length(2);
  });

  it('keeps pending and displayed accounting findings through token refresh', async () => {
    let release!: () => void;
    holdHealth = new Promise<void>((resolve) => (release = resolve));
    healthPayload = {
      checks: [
        {
          key: 'token_details_normalized',
          status: 'warn',
          detail: 'Check totals',
        },
      ],
    };
    const element = await fixture<CostView>(html`<cost-view></cost-view>`);
    const finding = () =>
      element.shadowRoot!.querySelector('[aria-label="Accounting health"]');
    try {
      await settled(element);
      invalidateApiCaches();
    } finally {
      holdHealth = null;
      release();
    }
    await waitUntil(finding);
    invalidateApiCaches();
    await element.updateComplete;
    expect(finding()).to.exist;
  });

  it('paints the spend chart while the headline summary is still loading', async () => {
    let release!: () => void;
    holdSummary = new Promise<void>((resolve) => (release = resolve));
    const element = (await fixture(html`<cost-view></cost-view>`)) as CostView;
    // The chart asks its own endpoint for the page window; it does not wait
    // behind the slowest request on the page.
    await waitUntil(
      () =>
        fetchStub
          .getCalls()
          .some((call) => String(call.args[0]).includes('/cost/timeseries')),
      'the chart never asked for its series'
    );
    const chart = element.shadowRoot!.querySelector('spend-chart');
    expect(chart, 'the chart is on the page before the summary').to.exist;
    expect(
      element.shadowRoot!.querySelector('[role="status"][aria-busy="true"]'),
      'the metrics say they are still loading'
    ).to.exist;
    release();
    await waitUntil(
      () => (element as unknown as { loading: boolean }).loading === false
    );
    await element.updateComplete;
    // Same element, not a second one that asks again.
    expect(element.shadowRoot!.querySelector('spend-chart')).to.equal(chart);
    expect(
      element.shadowRoot!.querySelector('[aria-label="Cost summary metrics"]')
    ).to.exist;
  });

  it('paints saved Spend totals while revalidating and drops them on access loss', async () => {
    profilePayload = {
      id: 'cost-reader',
      account_id: accountPayload.id,
      permissions: ['view_cost'],
    };
    const metric = (view: CostView) =>
      view.shadowRoot!.querySelector('[aria-label="Cost summary metrics"]');
    const first = await fixture<CostView>(html`<cost-view></cost-view>`);
    await waitUntil(() => metric(first)?.textContent?.includes('$8.50'));
    await waitUntil(() =>
      Object.keys(localStorage).some((key) => key.includes('cost-headline:v1:'))
    );
    first.remove();
    invalidateApiCaches();

    // Hold each network refresh to prove the saved figures paint first.
    let release!: () => void;
    try {
      holdSummary = new Promise((resolve) => (release = resolve));
      summaryPayload = { ...summary, estimated_cost: 19.25 };
      const reopened = await fixture<CostView>(html`<cost-view></cost-view>`);
      await waitUntil(() => metric(reopened)?.textContent?.includes('$8.50'));
      expect(metric(reopened)?.textContent).to.contain('Saved totals');
      expect(
        reopened.shadowRoot!.querySelector('[role="status"]')?.textContent
      ).to.contain('Showing saved totals while refreshing');
      release();
      await waitUntil(() => metric(reopened)?.textContent?.includes('$19.25'));
      reopened.remove();
      invalidateApiCaches();

      holdSummary = new Promise((resolve) => (release = resolve));
      summaryStatus = 403;
      const denied = await fixture<CostView>(html`<cost-view></cost-view>`);
      await waitUntil(() => metric(denied)?.textContent?.includes('$19.25'));
      release();
      await waitUntil(() => denied.shadowRoot!.querySelector('[role="alert"]'));
      expect(metric(denied)).to.equal(null);
      expect(
        Object.keys(localStorage).some((key) =>
          key.includes('cost-headline:v1:')
        )
      ).to.be.false;
    } finally {
      holdSummary = null;
      release();
    }
  });

  it('clears a mounted Spend snapshot when authentication changes', async () => {
    profilePayload = {
      id: 'cost-reader',
      account_id: accountPayload.id,
      permissions: ['view_cost'],
    };
    const first = await fixture<CostView>(html`<cost-view></cost-view>`);
    const metric = (view: CostView) =>
      view.shadowRoot!.querySelector('[aria-label="Cost summary metrics"]');
    await waitUntil(() => metric(first)?.textContent?.includes('$8.50'));
    await waitUntil(() =>
      Object.keys(localStorage).some((key) => key.includes('cost-headline:v1:'))
    );
    first.remove();
    invalidateApiCaches();

    let release!: () => void;
    holdSummary = new Promise((resolve) => (release = resolve));
    try {
      const reopened = await fixture<CostView>(html`<cost-view></cost-view>`);
      await waitUntil(() => metric(reopened)?.textContent?.includes('$8.50'));
      invalidateApiCaches();
      await reopened.updateComplete;
      expect(metric(reopened)).to.equal(null);
      reopened.remove();
    } finally {
      holdSummary = null;
      release();
    }
  });

  it('keeps the previous numbers on screen while a range change loads', async () => {
    const element = (await fixture(html`<cost-view></cost-view>`)) as CostView;
    await waitUntil(
      () => (element as unknown as { loading: boolean }).loading === false
    );
    await element.updateComplete;

    const spendBefore = element.shadowRoot?.querySelector(
      '[aria-label="Cost summary metrics"]'
    )?.textContent;
    expect(spendBefore).to.contain('$8.50');

    // The in-flight state of a range change: loading is true and an answer
    // from the previous range is already on screen.
    (element as unknown as { loading: boolean }).loading = true;
    await element.updateComplete;

    const metrics = element.shadowRoot?.querySelector(
      '[aria-label="Cost summary metrics"]'
    );
    expect(metrics, 'the metrics stay in the DOM while loading').to.exist;
    expect(metrics?.textContent).to.contain('$8.50');
    expect(
      element.shadowRoot?.querySelector('.results[aria-busy="true"]'),
      'the results region is marked busy'
    ).to.exist;
    expect(
      element.shadowRoot?.querySelector('.results.is-updating'),
      'the results region is dimmed rather than replaced'
    ).to.exist;
    expect(element.shadowRoot?.textContent).to.not.contain(
      'Loading cost analytics'
    );

    // The stale answers are inert, but the side column's budget and pricing
    // controls have nothing to do with the range, so they stay clickable.
    expect(getComputedStyle(metrics as Element).pointerEvents).to.equal('none');
    const sideColumn = element.shadowRoot?.querySelector(
      '.results.is-updating .side-column'
    );
    expect(sideColumn, 'the controls column is rendered').to.exist;
    expect(getComputedStyle(sideColumn as Element).pointerEvents).to.equal(
      'auto'
    );
  });

  it('restores a shared Spend selection and updates the current history entry', async () => {
    localStorage.setItem('preloop.cost.dateRange', 'last-90');
    window.history.replaceState(
      {},
      '',
      '/console/cost/spend?range=last-7&tab=models&source=shared#detail'
    );
    const summaryQueries = () =>
      fetchStub
        .getCalls()
        .map(({ args }) => new URL(String(args[0]), location.origin))
        .filter((url) => url.pathname === '/api/v1/cost/summary')
        .map((url) => url.searchParams);
    const expectWindow = (query: URLSearchParams, preset: TimeRangeKey) => {
      const end = new Date(query.get('end_date')!);
      expect(query.get('start_date')).to.equal(
        resolveTimeRange(preset, end).startDate
      );
    };
    const element = await fixture<CostView>(html`<cost-view></cost-view>`);
    const select = element.shadowRoot!.querySelector('time-range-select')!;
    await waitUntil(
      () =>
        element.shadowRoot
          ?.querySelector('sl-tab[active]')
          ?.getAttribute('panel') === 'models'
    );
    expect(select.value).to.equal('last-7');
    expectWindow(summaryQueries()[0], 'last-7');
    expect(localStorage.getItem('preloop.cost.dateRange')).to.equal('last-90');

    const historyLength = history.length;
    const initialReads = summaryQueries().length;
    select.dispatchEvent(
      new CustomEvent('range-change', { detail: { value: 'last-30' } })
    );
    await waitUntil(() => summaryQueries().length > initialReads);
    expectWindow(summaryQueries()[initialReads], 'last-30');
    let params = new URLSearchParams(location.search);
    expect(params.get('range')).to.equal('last-30');
    expect(params.get('tab')).to.equal('models');
    expect(params.get('source')).to.equal('shared');
    expect(location.hash).to.equal('#detail');
    expect(history.length).to.equal(historyLength);

    element
      .shadowRoot!.querySelector('sl-tab[panel=tools]')!
      .dispatchEvent(
        new MouseEvent('click', { bubbles: true, composed: true })
      );
    await waitUntil(
      () => new URLSearchParams(location.search).get('tab') === 'tools'
    );
    params = new URLSearchParams(location.search);
    expect(params.get('range')).to.equal('last-30');
    expect(history.length).to.equal(historyLength);

    history.replaceState({}, '', '/console/cost/spend?range=last-7&tab=models');
    window.dispatchEvent(new PopStateEvent('popstate'));
    await waitUntil(
      () =>
        element.shadowRoot
          ?.querySelector('sl-tab[active]')
          ?.getAttribute('panel') === 'models'
    );
    expect(select.value).to.equal('last-7');
  });

  it('opens the work item tab from ?tab= and passes the page window down', async () => {
    window.history.replaceState({}, '', '/console/cost/spend?tab=work-items');
    const element = (await fixture(html`<cost-view></cost-view>`)) as CostView;
    await waitUntil(
      () =>
        element.shadowRoot?.querySelector('work-item-cost-view') !== null &&
        element.shadowRoot?.querySelector('work-item-cost-view') !== undefined,
      'page loaded',
      { timeout: SLOW }
    );
    const embedded = element.shadowRoot?.querySelector(
      'work-item-cost-view'
    ) as (HTMLElement & { embedded: boolean; period: unknown }) | null;
    expect(embedded?.embedded).to.equal(true);
    expect(embedded?.period).to.deep.equal(
      (element as unknown as { currentPeriod: unknown }).currentPeriod
    );
    const active = element.shadowRoot?.querySelector('sl-tab[active]');
    expect(active?.textContent?.trim()).to.equal('Work items');
    // No page links remain for what are now tabs.
    expect(element.shadowRoot?.querySelector('a.issue-cost-link')).to.equal(
      null
    );
  });

  it('expands the main column to full screen and Escape restores it', async () => {
    const element = (await fixture(html`<cost-view></cost-view>`)) as CostView;
    await waitUntil(
      () => (element as unknown as { loading: boolean }).loading === false
    );
    await element.updateComplete;
    const button = element.shadowRoot?.querySelector(
      'sl-button.expand-main'
    ) as HTMLElement;
    expect(button.textContent?.trim()).to.equal('Full screen');
    button.click();
    await element.updateComplete;
    const column = element.shadowRoot?.querySelector('.main-column');
    expect(column?.classList.contains('expanded')).to.equal(true);
    expect(button.getAttribute('aria-pressed')).to.equal('true');
    expect(getComputedStyle(column as Element).position).to.equal('fixed');
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
    await element.updateComplete;
    expect(column?.classList.contains('expanded')).to.equal(false);
  });

  it('describes the page with the tabs it actually has', async () => {
    const element = (await fixture(html`<cost-view></cost-view>`)) as CostView;
    await waitUntil(
      () => (element as unknown as { loading: boolean }).loading === false
    );
    await element.updateComplete;

    const description = element.shadowRoot
      ?.querySelector('view-header')
      ?.getAttribute('description');
    expect(description).to.equal(
      'Estimated gateway spend by attribution. Imported GitHub Copilot and Claude Code usage is separate. Check reconciliation for billed amounts.'
    );

    const tabs = Array.from(
      element.shadowRoot?.querySelectorAll('sl-tab[slot="nav"]') || []
    ).map((tab) => tab.textContent?.trim());
    // Copilot appears only once a connection exists (none is mocked here).
    expect(tabs).to.deep.equal([
      'Agents',
      'Models',
      'Tools',
      'Sessions',
      'Users',
      'Work items',
      'Issues',
    ]);
    for (const promised of ['model', 'flow', 'API key']) {
      expect(description).to.not.contain(promised);
    }
  });

  const loadedView = async () => {
    const element = (await fixture(html`<cost-view></cost-view>`)) as CostView;
    await waitUntil(
      () => (element as unknown as { loading: boolean }).loading === false
    );
    await element.updateComplete;
    return element;
  };
  const navTabs = (element: CostView) =>
    Array.from(
      element.shadowRoot?.querySelectorAll('sl-tab[slot="nav"]') || []
    ).map((tab) => tab.textContent?.trim());

  it('lists spend by model in a sortable Models tab', async () => {
    summaryPayload = {
      ...summaryPayload,
      usage_by_model: [
        ...(summaryPayload.usage_by_model as unknown[]),
        {
          ai_model_id: 'model-2',
          model_alias: 'claude-test',
          provider_name: 'anthropic',
          request_count: 9,
          token_usage: {
            prompt_tokens: 10,
            completion_tokens: 5,
            total_tokens: 15,
          },
          estimated_cost: 1.25,
        },
      ],
    };
    const element = await loadedView();
    await element['handleTabShow'](
      new CustomEvent('sl-tab-show', { detail: { name: 'models' } })
    );
    await element.updateComplete;
    expect(
      fetchStub
        .getCalls()
        .some((call) => String(call.args[0]).includes('breakdown=models'))
    ).to.equal(true);
    const table = element.shadowRoot!.querySelector(
      'table[aria-label="Spend by model"]'
    );
    expect(table).to.exist;
    const names = () =>
      Array.from(table!.querySelectorAll('tbody tr')).map((row) =>
        row.querySelector('.model-name')?.textContent?.trim()
      );
    // Highest cost first, like the API usage breakdown.
    expect(names()).to.deep.equal(['gpt-test', 'claude-test']);
    const firstRow = table!.querySelector('tbody tr')!;
    expect(firstRow.textContent).to.contain('openai');
    expect(firstRow.textContent).to.contain('$8.50');

    const requestsHeader = Array.from(table!.querySelectorAll('th')).find(
      (th) => th.textContent?.trim().startsWith('Requests')
    ) as HTMLElement;
    (requestsHeader.querySelector('.sort-button') as HTMLElement).click();
    await element.updateComplete;
    await (
      table!.closest('data-table') as HTMLElement & {
        updateComplete: Promise<unknown>;
      }
    ).updateComplete;
    expect(names()).to.deep.equal(['claude-test', 'gpt-test']);
  });

  it('shows a full-width spend chart above the tabs and the allowance in the side column', async () => {
    const element = await loadedView();
    const chart = element.shadowRoot!.querySelector('spend-chart');
    expect(chart).to.exist;
    // Full width: a direct child of the results stack, not of a column.
    expect(chart!.parentElement!.classList.contains('results')).to.equal(true);
    const card = element.shadowRoot!.querySelector('.analytics-card')!;
    expect(
      chart!.compareDocumentPosition(card) & Node.DOCUMENT_POSITION_FOLLOWING
    ).to.not.equal(0);
    // The allowance no longer pushes the page down from the top.
    const allowance = element.shadowRoot!.querySelector('hosted-allowance')!;
    expect(allowance.hasAttribute('compact')).to.equal(true);
    expect(allowance.closest('.side-column')).to.exist;
    // A crossed line is told above everything, in the classic layout too.
    expect(element.shadowRoot!.querySelector('allowance-notice')).to.exist;
    // The old strip and its extra summary request are gone.
    expect(
      fetchStub
        .getCalls()
        .some((call) => String(call.args[0]).includes('breakdown=days'))
    ).to.equal(false);
  });

  it('offers one Spend settings control with every destination', async () => {
    const element = await loadedView();
    const dropdown = element.shadowRoot!.querySelector(
      'sl-dropdown.spend-settings'
    );
    expect(dropdown).to.exist;
    const trigger = dropdown!.querySelector('sl-button[slot="trigger"]');
    expect(trigger?.textContent).to.contain('Spend settings');
    const items = Array.from(dropdown!.querySelectorAll('sl-menu-item'));
    expect(items.map((item) => item.textContent?.trim())).to.deep.equal([
      'Budget limits',
      'Price overrides',
      'Imports',
      'Outlier alerts',
    ]);
    // Outlier alerts stay on Attention: the item links there.
    const outlier = dropdown!.querySelector('sl-menu-item[value="outliers"]')!;
    expect(outlier.getAttribute('data-href')).to.equal(
      '/console/attention#spend-outliers'
    );
    for (const item of items) {
      expect(item.getAttribute('value')).to.be.a('string');
    }

    // Imports reveals the Copilot setup even without a connection.
    expect(navTabs(element)).to.not.include('Copilot and Claude Code');
    element['openSpendSetting']('imports');
    await element.updateComplete;
    expect(navTabs(element)).to.include('Copilot and Claude Code');
    expect((element as unknown as { activeTab: string }).activeTab).to.equal(
      'copilot'
    );
    // The panel itself is selected, not only the tab indicator.
    const copilotPanel = element.shadowRoot!.querySelector(
      'sl-tab-panel[name="copilot"]'
    ) as HTMLElement & { active: boolean };
    await waitUntil(() => copilotPanel.active, 'the Copilot panel is shown');
    const agentsPanel = element.shadowRoot!.querySelector(
      'sl-tab-panel[name="agents"]'
    ) as HTMLElement & { active: boolean };
    expect(agentsPanel.active).to.equal(false);
    await waitUntil(
      () => copilotPanel.querySelector('copilot-usage-panel'),
      'the Copilot setup panel renders'
    );
  });

  it('moves focus to the section a Spend settings destination opens', async () => {
    featuresPayload = { billing: true, model_price_overrides: true };
    const element = await loadedView();
    await waitUntil(
      () => element.shadowRoot!.querySelector('#panel-pricing'),
      'the pricing card renders'
    );
    element['openSpendSetting']('pricing');
    expect(element.shadowRoot!.activeElement?.id).to.equal('panel-pricing');
    await waitUntil(() => element.shadowRoot!.querySelector('#panel-budgets'));
    element['openSpendSetting']('budgets');
    expect(element.shadowRoot!.activeElement?.id).to.equal('panel-budgets');
  });

  it('keeps paid connection discovery passive when opening Spend', async () => {
    const upgrade = sinon.spy();
    window.addEventListener('show-upgrade-modal', upgrade);
    const defaultFetch = fetchStub;
    defaultFetch
      .withArgs(
        sinon.match((input: unknown) =>
          String(input).includes('/api/v1/billing/provider-billing/connections')
        )
      )
      .resolves(
        new Response(
          JSON.stringify({
            detail: {
              code: 'upgrade_required',
              feature: 'provider_billing_reconciliation',
            },
          }),
          { status: 402 }
        )
      );
    try {
      const element = await loadedView();
      await waitUntil(() =>
        fetchStub
          .getCalls()
          .some((call) =>
            String(call.args[0]).includes(
              '/api/v1/billing/provider-billing/connections'
            )
          )
      );
      await new Promise((resolve) => setTimeout(resolve, 50));
      expect(upgrade.called).to.equal(false);
      await element['handleTabShow'](
        new CustomEvent('sl-tab-show', { detail: { name: 'users' } })
      );
      await element.updateComplete;
      expect(element['activeTab']).to.equal('users');
      expect(upgrade.called).to.equal(false);
      await element['handleTabShow'](
        new CustomEvent('sl-tab-show', { detail: { name: 'reconciliation' } })
      );
      await waitUntil(() => upgrade.called);
    } finally {
      window.removeEventListener('show-upgrade-modal', upgrade);
    }
  });

  it('shows the Copilot tab once a Copilot connection exists', async () => {
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.includes('/api/v1/cost/copilot')) {
        return new Response(
          JSON.stringify({ connection: { id: 'c-1', organization: 'acme' } }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.includes('/api/v1/cost/summary')) {
        return new Response(JSON.stringify(summaryPayload), { status: 200 });
      }
      return new Response('[]', { status: 200 });
    });
    const element = await loadedView();
    await waitUntil(() => navTabs(element).includes('Copilot and Claude Code'));
    const copilotCalls = () =>
      fetchStub
        .getCalls()
        .filter((call) => String(call.args[0]).includes('/api/v1/cost/copilot'))
        .length;
    const before = copilotCalls();
    // A range change reloads the summary but not the connection check.
    await element['load']();
    await element.updateComplete;
    expect(copilotCalls()).to.equal(before);
    expect(navTabs(element)).to.include('Copilot and Claude Code');
  });

  it('shows the Copilot tab for a Copilot provider billing connection', async () => {
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.includes('/api/v1/billing/provider-billing/connections')) {
        return new Response(
          JSON.stringify([{ id: 'p-1', provider: 'github_copilot' }]),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.includes('/api/v1/cost/summary')) {
        return new Response(JSON.stringify(summaryPayload), { status: 200 });
      }
      return new Response('[]', { status: 200 });
    });
    const element = await loadedView();
    await waitUntil(() => navTabs(element).includes('Copilot and Claude Code'));
  });

  it('renders imported Copilot spend in its own tab for the page window', async () => {
    const element = (await fixture(html`<cost-view></cost-view>`)) as CostView;
    await waitUntil(
      () => (element as unknown as { loading: boolean }).loading === false
    );
    await element['handleTabShow'](
      new CustomEvent('sl-tab-show', { detail: { name: 'copilot' } })
    );
    await element.updateComplete;

    const panel = element.shadowRoot!.querySelector('copilot-usage-panel') as
      (HTMLElement & { startDate?: string; endDate?: string }) | null;
    expect(panel).to.not.equal(null);
    const period = (
      element as unknown as {
        currentPeriod: { startDate: string; endDate: string };
      }
    ).currentPeriod;
    expect(panel!.startDate).to.equal(period.startDate);
    expect(panel!.endDate).to.equal(period.endDate);
    await waitUntil(() =>
      fetchStub
        .getCalls()
        .some((call) => String(call.args[0]).includes('/api/v1/cost/copilot'))
    );
  });

  it('mounts vendor activity only when the extension feature is enabled', async () => {
    const element = await loadedView();
    await element['handleTabShow'](
      new CustomEvent('sl-tab-show', { detail: { name: 'copilot' } })
    );
    await element.updateComplete;
    expect(
      element.shadowRoot!.querySelector('copilot-activity-panel')
    ).to.equal(null);
    element['featureFlags'] = { copilot_seat_activity: true };
    await element.updateComplete;
    const panel = element.shadowRoot!.querySelector(
      'copilot-activity-panel'
    ) as HTMLElement & { startDate?: string; endDate?: string };
    expect(panel).to.not.equal(null);
    expect(panel.startDate).to.equal(element['currentPeriod']?.startDate);
    expect(panel.endDate).to.equal(element['currentPeriod']?.endDate);
  });

  it('shows a Teams tab only with team budgets on a server with teams', async () => {
    const tabsOf = async () => {
      const element = (await fixture(
        html`<cost-view></cost-view>`
      )) as CostView;
      await waitUntil(
        () => (element as unknown as { loading: boolean }).loading === false
      );
      await waitUntil(
        () =>
          Object.keys(
            (element as unknown as { featureFlags: object }).featureFlags
          ).length > 0
      );
      await element.updateComplete;
      return Array.from(
        element.shadowRoot?.querySelectorAll('sl-tab[slot="nav"]') || []
      ).map((tab) => tab.textContent?.trim());
    };
    featuresPayload = { billing: true, team_budgets: true };
    expect(await tabsOf()).to.not.include('Teams');
    invalidateApiCaches();
    featuresPayload = { billing: true, team_management: true };
    expect(await tabsOf()).to.not.include('Teams');
    invalidateApiCaches();
    featuresPayload = {
      billing: true,
      team_budgets: true,
      team_management: true,
    };
    expect(await tabsOf()).to.include('Teams');
  });

  it('loads team spend for the page window when the Teams tab opens', async () => {
    featuresPayload = {
      billing: true,
      team_budgets: true,
      team_management: true,
    };
    const element = (await fixture(html`<cost-view></cost-view>`)) as CostView;
    await waitUntil(
      () => (element as unknown as { loading: boolean }).loading === false
    );
    await element['handleTabShow'](
      new CustomEvent('sl-tab-show', { detail: { name: 'teams' } })
    );
    await element.updateComplete;
    const panel = element.shadowRoot!.querySelector('team-budgets-panel') as
      (HTMLElement & { startDate?: string; endDate?: string }) | null;
    expect(panel).to.not.equal(null);
    const period = (
      element as unknown as {
        currentPeriod: { startDate: string; endDate: string };
      }
    ).currentPeriod;
    expect(panel!.startDate).to.equal(period.startDate);
    await waitUntil(() =>
      fetchStub
        .getCalls()
        .some((call) => String(call.args[0]).includes('/usage/teams?start='))
    );
  });

  it('never calls the team budget endpoints without the capability', async () => {
    const element = (await fixture(html`<cost-view></cost-view>`)) as CostView;
    await waitUntil(
      () => (element as unknown as { loading: boolean }).loading === false
    );
    await element.updateComplete;
    expect(
      fetchStub
        .getCalls()
        .some((call) => /team-budgets|usage\/teams/.test(String(call.args[0])))
    ).to.equal(false);
  });

  describe('imported usage section', () => {
    const importedUsage = {
      event_count: 4,
      total_tokens: 9680,
      imported_cost: 2.09,
      usage_by_model: [
        {
          model_alias: 'claude-4.5-sonnet',
          source: 'cursor',
          request_count: 2,
          total_tokens: 7090,
          imported_cost: 1.67,
          last_event_at: '2026-07-31T10:05:00Z',
        },
        {
          model_alias: 'composer',
          source: 'cursor',
          request_count: 2,
          total_tokens: 2590,
          imported_cost: 0.42,
          last_event_at: '2026-07-31T10:00:00Z',
        },
      ],
    };

    async function loadView(imported?: unknown): Promise<CostView> {
      if (imported !== undefined) {
        summaryPayload = { ...summary, imported_usage: imported };
      }
      const element = (await fixture(
        html`<cost-view></cost-view>`
      )) as CostView;
      await waitUntil(
        () => (element as unknown as { loading: boolean }).loading === false
      );
      if (
        imported &&
        typeof imported === 'object' &&
        (imported as { event_count?: number }).event_count
      ) {
        await waitUntil(
          () =>
            (element as unknown as { sectionStates: Record<string, string> })
              .sectionStates.imported === 'ready',
          'the imported breakdown must finish separately from the summary',
          { timeout: 10000 }
        );
      }
      await element.updateComplete;
      return element;
    }

    it('renders totals and a per-model table when imported usage exists', async () => {
      const element = await loadView(importedUsage);

      const totals = element.shadowRoot?.querySelector(
        '[aria-label="Imported usage totals"]'
      );
      expect(totals).to.exist;
      expect(totals?.textContent).to.contain('4');
      expect(totals?.textContent).to.contain('9,680');
      expect(totals?.textContent).to.contain('$2.09');

      const table = element.shadowRoot?.querySelector(
        'table[aria-label="Imported usage by model"]'
      );
      expect(table).to.exist;
      expect(table?.querySelector('th[scope="col"]')).to.exist;
      expect(table?.querySelectorAll('tbody tr').length).to.equal(2);

      const body = table?.querySelector('tbody')?.textContent ?? '';
      expect(body).to.contain('claude-4.5-sonnet');
      expect(body).to.contain('cursor');
      expect(body).to.contain('$1.67');
    });

    it('labels the section so imported spend reads as separate from gateway spend', async () => {
      const element = await loadView(importedUsage);

      const text = element.shadowRoot?.textContent ?? '';
      expect(text).to.contain('Imported usage');
      expect(text).to.contain('Not gateway metered');
    });

    it('keeps imported cost out of the gateway spend metric', async () => {
      const element = await loadView(importedUsage);

      const metrics = element.shadowRoot?.querySelector(
        '[aria-label="Cost summary metrics"]'
      );
      // Gateway spend stays at the summary's estimated_cost (8.50); the
      // imported 2.09 must not be added to it.
      expect(metrics?.textContent).to.contain('$8.50');
      expect(metrics?.textContent).to.not.contain('$10.59');
    });

    it('hides the section when there is no imported usage', async () => {
      const element = await loadView({
        event_count: 0,
        total_tokens: 0,
        imported_cost: 0,
        usage_by_model: [],
      });

      expect(
        element.shadowRoot?.querySelector(
          '[aria-label="Imported usage totals"]'
        )
      ).to.not.exist;
      expect(element.shadowRoot?.textContent).to.not.contain('Imported usage');
    });

    it('hides the section when the response omits the imported block', async () => {
      const element = await loadView();

      expect(
        element.shadowRoot?.querySelector(
          '[aria-label="Imported usage totals"]'
        )
      ).to.not.exist;
      expect(element.shadowRoot?.textContent).to.not.contain('Imported usage');
    });

    describe('conversation rollup', () => {
      // A parent thread with an estimated and a reconciled record, one
      // subagent worker conversation, and one unrelated conversation whose
      // costs were never reported.
      const conversations = [
        {
          conversation_id: 'conv-parent',
          parent_conversation_id: null,
          source: 'cursor',
          event_count: 2,
          total_tokens: 1200,
          estimated_cost: 2.0,
          reconciled_cost: 1.8,
          last_event_at: '2026-07-31T10:05:00Z',
        },
        {
          conversation_id: 'conv-worker',
          parent_conversation_id: 'conv-parent',
          source: 'cursor',
          event_count: 1,
          total_tokens: 300,
          estimated_cost: 0.4,
          reconciled_cost: null,
          last_event_at: '2026-07-31T10:04:00Z',
        },
        {
          conversation_id: 'conv-lonely',
          parent_conversation_id: null,
          source: 'cursor',
          event_count: 1,
          total_tokens: null,
          estimated_cost: null,
          reconciled_cost: null,
          last_event_at: '2026-07-31T09:00:00Z',
        },
      ];

      function conversationTable(element: CostView) {
        return element.shadowRoot?.querySelector(
          'table[aria-label="Imported usage by session"]'
        );
      }

      it('nests subagent conversations under their parent thread', async () => {
        const element = await loadView({
          ...importedUsage,
          usage_by_conversation: conversations,
        });

        const table = conversationTable(element);
        expect(table).to.exist;

        const rows = [...(table?.querySelectorAll('tbody tr') ?? [])];
        // parent, nested worker, thread total, lonely conversation.
        expect(rows.length).to.equal(4);
        expect(rows[0]?.textContent).to.contain('conv-parent');
        expect(rows[1]?.textContent).to.contain('conv-worker');
        expect(
          rows[1]?.querySelector('.conversation-child-cell'),
          'worker row must be visually nested under its parent'
        ).to.exist;
        expect(rows[3]?.textContent).to.contain('conv-lonely');
      });

      it('shows per-thread totals with estimated and reconciled kept apart', async () => {
        const element = await loadView({
          ...importedUsage,
          usage_by_conversation: conversations,
        });

        const totalRow = conversationTable(element)?.querySelector(
          'tr.conversation-thread-total'
        );
        expect(totalRow).to.exist;
        const text = totalRow?.textContent ?? '';
        expect(text).to.contain('Thread total');
        expect(text).to.contain('1,500'); // 1200 + 300 tokens
        expect(text).to.contain('$2.40'); // estimated: 2.00 + 0.40
        expect(text).to.contain('$1.80'); // reconciled stays its own figure
        // The two bases must never be summed into one number.
        expect(text).to.not.contain('$4.20');
      });

      it('renders null quantities as "not reported", never as zero', async () => {
        const element = await loadView({
          ...importedUsage,
          usage_by_conversation: conversations,
        });

        const rows = [
          ...(conversationTable(element)?.querySelectorAll('tbody tr') ?? []),
        ];
        const lonely = rows.find((row) =>
          row.textContent?.includes('conv-lonely')
        );
        expect(lonely).to.exist;
        expect(lonely?.textContent).to.contain('not reported');
        expect(lonely?.textContent).to.not.contain('$0.00');

        // The worker's missing reconciled amount is also "not reported".
        const worker = rows.find((row) =>
          row.textContent?.includes('conv-worker')
        );
        expect(worker?.textContent).to.contain('not reported');
      });

      it('keeps the estimated and reconciled columns separate', async () => {
        const element = await loadView({
          ...importedUsage,
          usage_by_conversation: conversations,
        });

        const headers = [
          ...(conversationTable(element)?.querySelectorAll('th[scope="col"]') ??
            []),
        ].map((th) => th.textContent?.trim());
        expect(headers).to.include('Estimated cost');
        expect(headers).to.include('Reconciled cost');
      });

      it('hides the rollup when no sessions are reported', async () => {
        const element = await loadView({
          ...importedUsage,
          usage_by_conversation: [],
        });

        expect(conversationTable(element)).to.not.exist;
        expect(element.shadowRoot?.textContent).to.not.contain(
          'Imported usage per session'
        );
      });

      it('titles each session and links it to its agent and session page', async () => {
        const element = await loadView({
          ...importedUsage,
          usage_by_conversation: [
            {
              ...conversations[2],
              session_id: 'conv-lonely',
              runtime_session_id: 'rs-1',
              session_title: 'Fix the flaky login test',
              session_title_generated: false,
              agent_id: 'agent-1',
              agent_name: 'Cursor',
            },
          ],
        });
        const table = conversationTable(element)!;
        const headers = [...table.querySelectorAll('th[scope="col"]')].map(
          (th) => th.textContent?.trim()
        );
        expect(headers.slice(0, 2)).to.deep.equal(['Session', 'Agent']);
        const session = table.querySelector(
          'a.imported-session-title'
        ) as HTMLAnchorElement;
        expect(session.textContent?.trim()).to.equal(
          'Fix the flaky login test'
        );
        expect(session.getAttribute('href')).to.equal(
          '/console/runtime-sessions/rs-1'
        );
        expect(
          table.querySelector('.imported-session-id')?.textContent
        ).to.equal('conv-lonely');
        const agent = table.querySelector(
          'a[href="/console/agents/agent-1"]'
        ) as HTMLAnchorElement;
        expect(agent.textContent?.trim()).to.equal('Cursor');
        expect(element.shadowRoot?.textContent).to.not.contain('Conversation');
      });

      it('hides the rollup when an older server omits the field', async () => {
        const element = await loadView(importedUsage);

        expect(conversationTable(element)).to.not.exist;
      });
    });
  });

  it('renders the page title and description in the view header', async () => {
    const element = (await fixture(html`<cost-view></cost-view>`)) as CostView;
    await element.updateComplete;

    const header = element.shadowRoot?.querySelector('view-header');
    expect(header).to.exist;
    await (header as LitElement).updateComplete;

    const h1 = header?.shadowRoot?.querySelector('h1');
    // One name for the page: the sidebar entry under Cost and the h1 both
    // say Spend.
    expect(h1?.textContent?.trim()).to.equal('Spend');

    const description = header?.shadowRoot?.querySelector('.description');
    expect(description?.textContent).to.contain(
      'Estimated gateway spend by attribution. Imported GitHub Copilot and Claude Code usage is separate. Check reconciliation for billed amounts.'
    );
  });

  describe('unpriced reprice banner', () => {
    const unpricedSummary = {
      unpriced_requests: 2,
      unpriced_tokens: 6000,
      unpriced_models: [
        {
          model: 'openai-compatible/muse-spark',
          requests: 2,
          tokens: 6000,
        },
      ],
    };

    beforeEach(() => {
      featuresPayload = { billing: true, model_price_overrides: true };
      summaryPayload = { ...summary, ...unpricedSummary };
    });

    async function loadView(): Promise<CostView> {
      const element = (await fixture(
        html`<cost-view></cost-view>`
      )) as CostView;
      await waitUntil(
        () => (element as unknown as { loading: boolean }).loading === false
      );
      await element.updateComplete;
      return element;
    }

    function banner(element: CostView) {
      return element.shadowRoot?.querySelector('#panel-pricing-catalog');
    }

    function bannerButton(element: CostView, label: string) {
      return [...(banner(element)?.querySelectorAll('sl-button') ?? [])].find(
        (button) => button.textContent?.trim() === label
      );
    }

    it('renders the unpriced count and names the affected models', async () => {
      const element = await loadView();

      const text = banner(element)?.textContent ?? '';
      expect(text).to.contain('2');
      expect(text).to.contain('6,000');
      expect(text).to.contain('openai-compatible/muse-spark');
      expect(text).to.contain('historical usage without a cost estimate');
      expect(bannerButton(element, 'Reprice now')).to.exist;
    });

    it('wires the override CTA to the price override dialog, pre-filled', async () => {
      const element = await loadView();

      const cta = bannerButton(element, 'Set price override');
      expect(cta, 'override CTA must be present').to.exist;
      (cta as HTMLElement).click();
      await element.updateComplete;

      const state = element as unknown as {
        priceDialogOpen: boolean;
        priceModelAlias: string;
      };
      expect(state.priceDialogOpen).to.equal(true);
      expect(state.priceModelAlias).to.equal('openai-compatible/muse-spark');

      const dialog = element.shadowRoot?.querySelector(
        'sl-dialog[label="Add price override"]'
      );
      expect(dialog).to.exist;
      expect((dialog as unknown as { open: boolean }).open).to.equal(true);
    });

    it('sync reprice reports the actual counts and reloads the banner', async () => {
      repriceResult = {
        ...repriceResult,
        submitted_async: false,
        rows_examined: 2,
        rows_updated: 2,
        provider_lookup: { recovered: 2 },
      };
      // The reprice "works": after the POST the window is fully priced.
      onReprice = () => {
        summaryPayload = {
          ...summaryPayload,
          unpriced_requests: 0,
          unpriced_tokens: 0,
          unpriced_models: [],
        };
      };
      const element = await loadView();

      const reprice = bannerButton(element, 'Reprice now');
      expect(reprice).to.exist;
      (reprice as HTMLElement).click();

      await waitUntil(() => {
        const state = element as unknown as {
          repriceNotice: string | null;
          repricing: boolean;
        };
        return (
          !state.repricing && state.repriceNotice?.includes('Reprice finished')
        );
      });
      await element.updateComplete;

      const state = element as unknown as {
        repriceNotice: string | null;
        repricePending: boolean;
      };
      expect(state.repricePending).to.equal(false);
      expect(state.repriceNotice).to.contain('2 of 2 requests updated');
      expect(state.repriceNotice).to.contain(
        'Provider cost lookup: 2 recovered'
      );

      // The reloaded summary has nothing unpriced: the warning banner is
      // replaced by the success notice.
      expect(banner(element)).to.not.exist;
      const success = element.shadowRoot?.querySelector(
        'sl-alert[variant="success"]'
      );
      expect(success?.textContent).to.contain('2 of 2 requests updated');
    });

    it('async completion uses job counts even when aggregate counts do not change', async () => {
      repriceResult = {
        ...repriceResult,
        submitted_async: true,
        job_id: 'job-1',
      };
      const element = await loadView();
      (bannerButton(element, 'Reprice now') as HTMLElement).click();
      await waitUntil(() =>
        Boolean(
          element.shadowRoot
            ?.querySelector('reprice-job-status')
            ?.shadowRoot?.textContent?.includes('succeeded')
        )
      );
      const text =
        element.shadowRoot!.querySelector('reprice-job-status')!.shadowRoot!
          .textContent!;
      expect(text).to.contain('1 of 2 requests updated, 1 skipped');
      expect(text).to.contain('job-1');
      expect(banner(element)).to.exist;
    });

    it('shows worker failure without advising another override', async () => {
      repriceResult = {
        ...repriceResult,
        submitted_async: true,
        job_id: 'job-1',
      };
      jobStatus = {
        ...jobStatus,
        status: 'failed',
        error: 'Repricing interrupted.',
      };
      const element = await loadView();
      (bannerButton(element, 'Reprice now') as HTMLElement).click();
      await waitUntil(() =>
        Boolean(
          element.shadowRoot
            ?.querySelector('reprice-job-status')
            ?.shadowRoot?.textContent?.includes('failed')
        )
      );
      const text =
        element.shadowRoot!.querySelector('reprice-job-status')!.shadowRoot!
          .textContent!;
      expect(text).to.contain('Repricing interrupted.');
      expect(text).not.to.contain('override');
    });

    it('clears the pending lock when observation pauses, keeping the job id', async () => {
      const timing = RepriceJobStatusElement as unknown as {
        POLL_INTERVAL_MS: number;
        POLL_MAX_ATTEMPTS: number;
      };
      const defaults = {
        interval: timing.POLL_INTERVAL_MS,
        attempts: timing.POLL_MAX_ATTEMPTS,
      };
      timing.POLL_INTERVAL_MS = 1;
      timing.POLL_MAX_ATTEMPTS = 2;
      jobStatus = { id: 'job-1', status: 'running' };
      repriceResult = {
        ...repriceResult,
        submitted_async: true,
        job_id: 'job-1',
      };
      try {
        const element = await loadView();
        (bannerButton(element, 'Reprice now') as HTMLElement).click();
        await waitUntil(() =>
          Boolean(
            element.shadowRoot
              ?.querySelector('reprice-job-status')
              ?.shadowRoot?.textContent?.includes('Automatic checks stopped')
          )
        );
        await element.updateComplete;
        const state = element as unknown as {
          repricePending: boolean;
          repriceJobId: string | null;
        };
        expect(state.repricePending).to.equal(false);
        expect(state.repriceJobId).to.equal('job-1');
        const button = bannerButton(
          element,
          'Reprice now'
        ) as HTMLButtonElement;
        expect(button.disabled).to.equal(false);
        expect(
          element.shadowRoot!.querySelector('reprice-job-status')!.shadowRoot!
            .textContent
        ).to.contain('job-1');
      } finally {
        timing.POLL_INTERVAL_MS = defaults.interval;
        timing.POLL_MAX_ATTEMPTS = defaults.attempts;
      }
    });

    it('legacy async acceptance never claims completion from the aggregate', async () => {
      repriceResult = { ...repriceResult, submitted_async: true };
      const element = await loadView();
      const summaryCallsBefore = fetchStub
        .getCalls()
        .filter((call) =>
          String(call.args[0]).includes('/api/v1/cost/summary')
        ).length;
      (bannerButton(element, 'Reprice now') as HTMLElement).click();
      await waitUntil(() => Boolean((element as any).repriceNotice));
      await element.updateComplete;
      expect(banner(element)?.textContent).to.contain(
        'completion cannot be confirmed'
      );
      expect(banner(element)?.textContent).not.to.contain('Reprice finished');
      expect(
        fetchStub
          .getCalls()
          .filter((call) =>
            String(call.args[0]).includes('/api/v1/cost/summary')
          ).length
      ).to.equal(summaryCallsBefore);
    });

    it('override CTA does not pre-fill the coalesced unknown model', async () => {
      summaryPayload = {
        ...summary,
        unpriced_requests: 3,
        unpriced_tokens: 4200,
        unpriced_models: [{ model: 'unknown', requests: 3, tokens: 4200 }],
      };
      const element = await loadView();

      const cta = bannerButton(element, 'Set price override');
      expect(cta, 'override CTA must be present').to.exist;
      (cta as HTMLElement).click();
      await element.updateComplete;

      const state = element as unknown as {
        priceDialogOpen: boolean;
        priceModelAlias: string;
      };
      expect(state.priceDialogOpen).to.equal(true);
      // "unknown" is the backend placeholder for rows with no model alias;
      // pre-filling it would create a no-op override, so the field is empty.
      expect(state.priceModelAlias).to.equal('');
    });
  });

  describe('unpriced banner without billing or price overrides', () => {
    beforeEach(() => {
      featuresPayload = {};
      summaryPayload = {
        ...summary,
        unpriced_requests: 2,
        unpriced_tokens: 6000,
        unpriced_models: [
          { model: 'local/example-model', requests: 2, tokens: 6000 },
        ],
      };
    });

    it('explains the gap and links somewhere useful instead of alarming', async () => {
      const element = (await fixture(
        html`<cost-view></cost-view>`
      )) as CostView;
      await waitUntil(
        () =>
          element.shadowRoot
            ?.querySelector('#panel-pricing-catalog')
            ?.classList.contains('unpriced-explanation'),
        'the explanation did not replace the warning'
      );
      const banner = element.shadowRoot!.querySelector(
        '#panel-pricing-catalog'
      )!;
      expect(banner.getAttribute('variant')).to.equal('neutral');
      expect(banner.getAttribute('role')).to.equal('status');
      const text = banner.textContent!.replace(/\s+/g, ' ');
      expect(text).to.contain('local/example-model');
      expect(text).to.contain("can't be priced on this deployment");
      expect(text).to.not.contain('understated');
      expect(banner.querySelector('sl-button')).to.not.exist;
      const links = [...banner.querySelectorAll('a')].map((link) =>
        link.getAttribute('href')
      );
      expect(links).to.include('/console/ai-models');
      expect(links.some((href) => href?.startsWith('https://docs.'))).to.equal(
        true
      );
    });
  });

  describe('pricing overrides table', () => {
    beforeEach(() => {
      featuresPayload = { billing: true, model_price_overrides: true };
      overridePayload = [
        { ...inactiveOverride },
        { ...activeOverride },
      ] as Record<string, unknown>[];
    });

    async function loadView(): Promise<CostView> {
      const element = (await fixture(
        html`<cost-view></cost-view>`
      )) as CostView;
      await waitUntil(
        () => (element as unknown as { loading: boolean }).loading === false
      );
      await waitUntil(
        () =>
          (element as unknown as { pricingContextReady: boolean })
            .pricingContextReady === true,
        'the pricing context never arrived'
      );
      await element.updateComplete;
      return element;
    }

    const table = (element: CostView) =>
      element.shadowRoot?.querySelector(
        'table[aria-label="Price overrides"]'
      ) as HTMLTableElement | null;

    const rows = (element: CostView) => [
      ...(table(element)?.querySelectorAll('tbody tr') ?? []),
    ];

    const rowButton = (row: Element, testid: string) =>
      row.querySelector(`[data-testid="${testid}"]`) as HTMLElement;

    const writesOfKind = (method: string) =>
      overrideWrites.filter((write) => write.method === method);

    it('keeps the active Spend period and fragment in the model pricing return link', async () => {
      const previous = location.href;
      history.replaceState(
        {},
        '',
        '/console/spend?range=last-7&tab=models#panel-pricing'
      );
      setNewConsoleForTest(true);
      try {
        const element = await loadView();
        const link = rows(element)[0]!.querySelector('a')!;
        const url = new URL(link.href);
        expect(url.pathname).to.equal('/console/models/model-1');
        expect(url.searchParams.get('pricing')).to.equal('edit');
        expect(url.searchParams.get('back')).to.equal(
          '/console/spend/pricing?range=last-7&tab=models#panel-pricing'
        );
      } finally {
        resetConsolePreferencesForTest();
        history.replaceState({}, '', previous);
      }
    });

    it('keeps one header gap above the budgets body in the new frame', async () => {
      const previous = location.href;
      await loadShoelaceTokens();
      history.replaceState({}, '', '/console/spend/budgets');
      setNewConsoleForTest(true);
      try {
        const element = await fixture<CostView>(html`<cost-view></cost-view>`);
        const header = element.shadowRoot!.querySelector('view-header')!;
        await header.updateComplete;
        const own = parseFloat(getComputedStyle(header).marginBottom) || 0;
        const column =
          parseFloat(getComputedStyle(header.parentElement!).rowGap) || 0;
        // The header and the column must not both add a gap.
        expect(own + column).to.be.greaterThan(0);
        expect(own + column).to.be.at.most(24);
      } finally {
        resetConsolePreferencesForTest();
        history.replaceState({}, '', previous);
      }
    });

    it('mounts the existing budget editor for the requested subject', async () => {
      const previous = location.href;
      history.replaceState(
        {},
        '',
        '/console/spend/budgets?subject_type=ai_model&subject_id=m%2F1#limits'
      );
      setNewConsoleForTest(true);
      try {
        const element = await fixture<CostView>(html`<cost-view></cost-view>`);
        const editor = element.shadowRoot!.querySelector(
          'budget-policy-editor'
        )!;
        expect(editor.subjectType).to.equal('ai_model');
        expect(editor.subjectId).to.equal('m/1');
        expect(location.hash).to.equal('#limits');
        history.replaceState(
          {},
          '',
          '/console/spend/budgets?subject_type=managed_agent&subject_id=a'
        );
        element.onAfterEnter();
        await element.updateComplete;
        const next = element.shadowRoot!.querySelector('budget-policy-editor')!;
        expect(next).not.to.equal(editor);
        expect(next.subjectType).to.equal('managed_agent');
        expect(next.subjectId).to.equal('a');
        expect(
          fetchStub
            .getCalls()
            .some((call) => String(call.args[0]).includes('/cost/summary'))
        ).to.be.false;
      } finally {
        resetConsolePreferencesForTest();
        history.replaceState({}, '', previous);
      }
    });

    it('renders one row per override with rates, dates and notes', async () => {
      const element = await loadView();

      const tableRows = rows(element);
      expect(tableRows).to.have.length(2);
      // Active first: the row that is pricing requests right now leads.
      expect(tableRows[0].getAttribute('data-override-id')).to.equal(
        'override-active-1'
      );
      const active = tableRows[0].textContent!.replace(/\s+/g, ' ');
      expect(active).to.contain('gpt-test');
      expect(active).to.contain('openai');
      // Stored per 1K, read per 1M, as everywhere else on this page.
      expect(active).to.contain('$2.00');
      expect(active).to.contain('$8.00');
      expect(active).to.contain('$0.20');
      expect(active).to.contain('$0.25');
      expect(active).to.contain('$0.01');
      expect(active).to.contain(formatDay('2026-03-01T00:00:00Z'));
      expect(active).to.contain(formatDay('2026-02-20T09:00:00Z'));
      // The note is truncated in the cell and kept whole in the tooltip.
      const notes = tableRows[0].querySelector(
        '.override-notes'
      ) as HTMLElement;
      expect(notes.getAttribute('title')).to.equal(activeOverride.notes);
      expect(notes.textContent!.trim()).to.contain('Negotiated with');
      // A model the console knows links to its detail page.
      expect(
        (tableRows[0].querySelector('a') as HTMLAnchorElement).getAttribute(
          'href'
        )
      ).to.equal('/console/ai-models/model-1');

      const inactive = tableRows[1];
      expect(inactive.classList.contains('override-inactive')).to.equal(true);
      // Switched off, run out and not started yet are three answers, and
      // this row was switched off.
      expect(
        inactive
          .querySelector('[data-testid="override-standing"]')!
          .textContent!.trim()
      ).to.equal('Disabled');
      // No ai_model_id: the alias is text, not a link.
      expect(inactive.querySelector('a')).to.not.exist;
      expect(inactive.textContent!.replace(/\s+/g, ' ')).to.contain(
        formatDay('2026-02-01T00:00:00Z')
      );

      // The count stays the section summary, and counts only what is in force.
      const card = element.shadowRoot!.querySelector('#panel-pricing')!;
      const summaryRow = card
        .querySelector('.policy-summary-row')!
        .textContent!.replace(/\s+/g, ' ');
      expect(summaryRow).to.contain('Active overrides');
      expect(summaryRow).to.contain('1');
    });

    it('tells a future-dated override apart from a switched-off one', async () => {
      const startsOn = new Date(Date.now() + 7 * 24 * 60 * 60 * 1000);
      overridePayload = [
        {
          ...activeOverride,
          id: 'override-pending-1',
          effective_from: startsOn.toISOString(),
        },
      ] as Record<string, unknown>[];
      const element = await loadView();

      const row = rows(element)[0];
      expect(row.classList.contains('override-inactive')).to.equal(true);
      expect(
        row
          .querySelector('[data-testid="override-standing"]')!
          .textContent!.trim()
      ).to.equal(`Starts ${formatDay(startsOn.toISOString())}`);
      // It is not pricing anything yet, so it is not in the count.
      expect(
        element
          .shadowRoot!.querySelector('#panel-pricing .policy-summary-row')!
          .textContent!.replace(/\s+/g, ' ')
      ).to.contain('0');
    });

    it('re-reads the edited row when the dialog opens', async () => {
      const element = await loadView();
      const listReads = () =>
        fetchStub
          .getCalls()
          .filter((call) =>
            String(call.args[0]).includes(
              '/api/v1/billing/cost/pricing-overrides'
            )
          ).length;
      const before = listReads();
      // Somebody else changed a field this dialog does not show.
      overridePayload = [
        { ...inactiveOverride },
        { ...activeOverride, notes: 'Renegotiated by another operator.' },
      ] as Record<string, unknown>[];

      rowButton(rows(element)[0], 'edit-override').click();
      await waitUntil(
        () => listReads() > before,
        'the editor never re-read the row'
      );
      await waitUntil(
        () =>
          (
            element as unknown as {
              priceEditOverride: { notes: string } | null;
            }
          ).priceEditOverride?.notes === 'Renegotiated by another operator.',
        'the re-read row never reached the dialog'
      );
      await element.updateComplete;
      (
        element.shadowRoot!.querySelector(
          '[data-testid="save-override"]'
        ) as HTMLElement
      ).click();
      await waitUntil(
        () => writesOfKind('PUT').length > 0,
        'no update was sent'
      );

      // The save carries the current note, not the one from page load.
      expect(
        (writesOfKind('PUT')[0].body as Record<string, unknown>).notes
      ).to.equal('Renegotiated by another operator.');
    });

    it('lets no abandoned re-read repaint the table', async () => {
      const element = await loadView();
      let release: () => void = () => {};
      holdOverrideList = new Promise<void>((resolve) => {
        release = resolve;
      });
      // What the held re-read would answer with: one row fewer.
      overridePayload = [{ ...activeOverride }] as Record<string, unknown>[];

      rowButton(rows(element)[0], 'edit-override').click();
      await element.updateComplete;
      // The reader changes their mind before the answer arrives.
      const cancel = Array.from(
        element.shadowRoot!.querySelectorAll(
          'sl-dialog[label="Edit price override"] [slot="footer"] sl-button'
        )
      ).find((button) => button.textContent!.trim() === 'Cancel');
      (cancel as HTMLElement).click();
      await element.updateComplete;
      release();
      await new Promise((resolve) => setTimeout(resolve, 0));
      await element.updateComplete;

      // The table still says what the last load said, not what an answer to
      // an edit nobody is having any more says.
      expect(rows(element)).to.have.length(2);
      expect(
        (element as unknown as { priceEditOverride: unknown }).priceEditOverride
      ).to.equal(null);
    });

    it('edits a row through the dialog, pre-filled, and saves with PUT', async () => {
      const element = await loadView();

      rowButton(rows(element)[0], 'edit-override').click();
      await element.updateComplete;

      const state = element as unknown as {
        priceDialogOpen: boolean;
        priceModelAlias: string;
        priceProvider: string;
        priceInput: string;
        priceOutput: string;
        requestPrice: string;
      };
      expect(state.priceDialogOpen).to.equal(true);
      expect(state.priceModelAlias).to.equal('gpt-test');
      expect(state.priceProvider).to.equal('openai');
      expect(state.priceInput).to.equal('0.002');
      expect(state.priceOutput).to.equal('0.008');
      expect(state.requestPrice).to.equal('0.01');
      const dialog = element.shadowRoot!.querySelector(
        'sl-dialog[label="Edit price override"]'
      );
      expect(dialog, 'the dialog says it is editing').to.exist;

      (element as unknown as { priceInput: string }).priceInput = '0.003';
      await element.updateComplete;
      (
        dialog!.querySelector('[data-testid="save-override"]') as HTMLElement
      ).click();
      await waitUntil(
        () => writesOfKind('PUT').length > 0,
        'no update was sent'
      );

      expect(writesOfKind('PUT')).to.have.length(1);
      expect(writesOfKind('POST')).to.have.length(0);
      const write = writesOfKind('PUT')[0];
      expect(write.url).to.contain(
        '/api/v1/billing/cost/pricing-overrides/override-active-1'
      );
      const body = write.body as Record<string, unknown>;
      expect(body.input_price_per_1k).to.equal(0.003);
      // Fields the dialog does not show survive the edit.
      expect(body.cache_read_input_price_per_1k).to.equal(0.0002);
      expect(body.effective_from).to.equal('2026-03-01T00:00:00Z');
      expect(body.notes).to.equal(activeOverride.notes);
      expect(body.ai_model_id).to.equal('model-1');
    });

    it('removes a row after confirmation and reloads the list', async () => {
      const element = await loadView();

      rowButton(rows(element)[0], 'remove-override').click();
      await element.updateComplete;

      const dialog = element.shadowRoot!.querySelector(
        '[data-testid="remove-override-dialog"]'
      )!;
      const prompt = dialog.textContent!.replace(/\s+/g, ' ');
      expect(prompt, 'the confirm names the model').to.contain('gpt-test');
      expect(prompt, 'the confirm names the rates').to.contain(
        'input $2.00 per 1M'
      );
      expect(prompt).to.contain('output $8.00 per 1M');
      expect(
        overrideWrites,
        'nothing is sent by opening the confirm'
      ).to.have.length(0);

      (
        dialog.querySelector(
          '[data-testid="confirm-remove-override"]'
        ) as HTMLElement
      ).click();
      await waitUntil(
        () => writesOfKind('DELETE').length > 0,
        'no delete was sent'
      );
      await waitUntil(
        () => rows(element).length === 1,
        'the removed row is still on screen'
      );

      expect(writesOfKind('DELETE')).to.have.length(1);
      expect(writesOfKind('DELETE')[0].url).to.contain(
        '/api/v1/billing/cost/pricing-overrides/override-active-1'
      );
      expect(rows(element)[0].getAttribute('data-override-id')).to.equal(
        'override-inactive-1'
      );
      // The removed model has usage in the window, so the page says what is
      // left to do and points at the page that can do it.
      const notice = element.shadowRoot!.querySelector(
        '[data-testid="override-removed-notice"]'
      )!;
      expect(notice.textContent!.replace(/\s+/g, ' ')).to.contain(
        'keep the old cost until they are repriced'
      );
      expect(
        (
          notice.querySelector(
            '[data-testid="override-reprice-pointer"] a'
          ) as HTMLAnchorElement
        ).getAttribute('href')
      ).to.equal('/console/ai-models/model-1');
    });

    it('sends nothing when the remove confirm is cancelled', async () => {
      const element = await loadView();

      rowButton(rows(element)[0], 'remove-override').click();
      await element.updateComplete;
      (
        element.shadowRoot!.querySelector(
          '[data-testid="cancel-remove-override"]'
        ) as HTMLElement
      ).click();
      await element.updateComplete;

      expect(overrideWrites).to.have.length(0);
      expect(rows(element)).to.have.length(2);
      expect(
        (element as unknown as { overrideRemoveTarget: unknown })
          .overrideRemoveTarget
      ).to.equal(null);
    });

    it('drops the model id when the edit renames the alias', async () => {
      const element = await loadView();

      rowButton(rows(element)[0], 'edit-override').click();
      await element.updateComplete;
      (element as unknown as { priceModelAlias: string }).priceModelAlias =
        'gpt-test-mini';
      await element.updateComplete;
      (
        element.shadowRoot!.querySelector(
          '[data-testid="save-override"]'
        ) as HTMLElement
      ).click();
      await waitUntil(
        () => writesOfKind('PUT').length > 0,
        'no update was sent'
      );

      const body = writesOfKind('PUT')[0].body as Record<string, unknown>;
      expect(body.model_alias).to.equal('gpt-test-mini');
      // Another alias is another model: keeping the old id would link the row
      // to the wrong detail page.
      expect(body.ai_model_id).to.equal(null);
    });

    it('keeps the row and says why when the edit is refused', async () => {
      overrideWriteFailure = {
        status: 422,
        detail: 'effective_until must follow effective_from',
      };
      const element = await loadView();

      rowButton(rows(element)[0], 'edit-override').click();
      await element.updateComplete;
      const dialog = element.shadowRoot!.querySelector(
        'sl-dialog[label="Edit price override"]'
      )!;
      (
        dialog.querySelector('[data-testid="save-override"]') as HTMLElement
      ).click();
      await waitUntil(
        () => writesOfKind('PUT').length > 0,
        'no update was sent'
      );
      await waitUntil(
        () =>
          Boolean(
            (element as unknown as { priceFormError: string | null })
              .priceFormError
          ),
        'the refusal was swallowed'
      );
      await element.updateComplete;

      // The refusal is said inside the dialog, which stays open over the row.
      expect(
        dialog
          .querySelector('[data-testid="override-form-error"]')!
          .textContent!.replace(/\s+/g, ' ')
      ).to.contain('effective_until must follow effective_from');
      expect(
        (element as unknown as { priceDialogOpen: boolean }).priceDialogOpen
      ).to.equal(true);
      expect(rows(element)).to.have.length(2);
      expect(rows(element)[0].getAttribute('data-override-id')).to.equal(
        'override-active-1'
      );
    });

    it('keeps the row and says why when the delete is refused', async () => {
      overrideWriteFailure = {
        status: 403,
        detail: 'Only an account owner can remove a price override.',
      };
      const element = await loadView();

      rowButton(rows(element)[0], 'remove-override').click();
      await element.updateComplete;
      (
        element.shadowRoot!.querySelector(
          '[data-testid="confirm-remove-override"]'
        ) as HTMLElement
      ).click();
      await waitUntil(
        () =>
          Boolean(
            (element as unknown as { overrideActionError: string | null })
              .overrideActionError
          ),
        'the refusal was swallowed'
      );
      await element.updateComplete;

      expect(
        element
          .shadowRoot!.querySelector('[data-testid="override-action-error"]')!
          .textContent!.replace(/\s+/g, ' ')
      ).to.contain('Only an account owner can remove a price override.');
      // Nothing was removed, so the override is still on the page.
      expect(rows(element)).to.have.length(2);
      expect(rows(element)[0].getAttribute('data-override-id')).to.equal(
        'override-active-1'
      );
    });
  });
  const digestStart = '2026-09-17T09:00:00.123456Z';
  const digestEnd = '2026-09-24T09:00:00.654321Z';
  const digestAccount = '00000000-0000-4000-8000-000000000001';
  const digestUrl = `/console/cost?account_id=${digestAccount}&start_date=${digestStart}&end_date=${digestEnd}&panel=pricing`;
  const costUrls = () =>
    fetchStub
      .getCalls()
      .map((call) => String(call.args[0]))
      .filter((url) => url.includes('/cost/summary'));
  const settled = async (element: CostView) => {
    await waitUntil(
      () => !(element as unknown as { loading: boolean }).loading
    );
    await element.updateComplete;
  };

  it('shows one server page of sessions, sorted and searched in the page', async () => {
    const element = await fixture<CostView>(html`<cost-view></cost-view>`);
    await settled(element);
    const sessions = Array.from({ length: 30 }, (_, i) => ({
      runtime_session_id: `rs-${i}`,
      agent_name: i % 2 ? 'Builder' : 'Reviewer',
      request_count: i,
      estimated_cost: i / 10,
      token_usage: { total_tokens: i * 100 },
      last_activity_at: new Date(Date.UTC(2026, 9, 1, 0, i)).toISOString(),
    }));
    const internals = element as unknown as {
      renderSessionsTab(): unknown;
      sessionTable: CostView['sessionTable'];
      sessionPages: CostView['sessionPages'];
    };
    const pages = internals.sessionPages;
    pages.rows = sessions as never;
    pages.loaded = true;
    pages.total = 1204;
    internals.renderSessionsTab();
    const table = internals.sessionTable;
    // The page is drawn whole; the pager under it pages the server.
    expect(table.rows).to.have.length(30);
    expect(pages.countLabel).to.equal('1,204 sessions');
    // Most recent first, as the server ranks them.
    expect(table.rows[0].runtime_session_id).to.equal('rs-29');
    table.setSearch('builder');
    expect(table.totalRows).to.equal(15);
    table.clearFilters();
    // One session that used two models is two rows, both kept, and a flow
    // name is searchable even when the row also names an agent.
    pages.rows = [
      ...sessions,
      { ...sessions[0], model_alias: 'model-b', flow_name: 'Nightly Report' },
    ] as never;
    internals.renderSessionsTab();
    expect(table.totalRows).to.equal(31);
    table.setSearch('nightly');
    expect(table.rows.map((r) => r.model_alias)).to.deep.equal(['model-b']);
    table.clearFilters();
    table.toggleSort('requests');
    table.toggleSort('requests');
    expect(table.rows[0].runtime_session_id).to.equal('rs-0');
  });

  it('bounds custom dates, keeps the tab and labels a retained subset', async () => {
    history.replaceState({}, '', '/console/cost/spend?tab=models');
    const el = await fixture<CostView>(html`<cost-view></cost-view>`);
    await settled(el);
    const form = el.shadowRoot!.querySelector<HTMLFormElement>('.dates form')!;
    form.start.value = '2024-01-01';
    form.finish.value = '2026-03-08';
    form.requestSubmit();
    expect(form.finish.validity.customError).to.equal(true);
    form.start.value = '2026-03-01';
    form.start.dispatchEvent(new Event('input', { bubbles: true }));
    summaryPayload = {
      ...summary,
      period_start: '2026-03-02T00:00:00+00:00',
      period_end: '2026-03-09T00:00:00Z',
    };
    form.requestSubmit();
    await settled(el);
    const params = new URLSearchParams(location.search);
    expect(params.get('start_date')).to.equal('2026-03-01T00:00:00Z');
    expect(params.get('end_date')).to.equal('2026-03-09T00:00:00.000Z');
    expect(params.get('tab')).to.equal('models');
    expect(
      el.shadowRoot!.querySelector('.range-window')!.textContent
    ).to.contain('Available history');
    expect(el['currentPeriod']?.startDate).to.equal('2026-03-02T00:00:00Z');
  });

  it('uses the exact digest period for headline and lazy data without saving the preset', async () => {
    localStorage.setItem('preloop.cost.dateRange', 'this-month');
    window.history.replaceState({}, '', digestUrl);
    const element = await fixture<CostView>(html`<cost-view></cost-view>`);
    await settled(element);
    const internals = element as unknown as {
      loadTab(tab: string): Promise<void>;
      getProjectedPeriodCost(): number | null;
      previousRangeSummary: unknown;
    };
    await internals.loadTab('sessions');
    expect(costUrls().length).to.be.greaterThan(0);
    for (const url of costUrls()) {
      const params = new URL(url, window.location.origin).searchParams;
      expect(params.get('start_date')).to.equal(digestStart);
      expect(params.get('end_date')).to.equal(digestEnd);
      expect(params.has('account_id')).to.equal(false);
    }
    expect(localStorage.getItem('preloop.cost.dateRange')).to.equal(
      'this-month'
    );
    expect(element.shadowRoot?.textContent).not.to.contain('Compared to');
    expect(element.shadowRoot?.textContent).not.to.contain('Month to date');
    expect(element.shadowRoot?.textContent).not.to.contain('Projected month');
    expect(element.shadowRoot?.textContent).to.contain('end exclusive');
    expect(element.shadowRoot?.textContent).to.contain('Example account');
    expect(internals.previousRangeSummary).to.equal(null);
    expect(internals.getProjectedPeriodCost()).to.equal(null);
  });

  it('selecting the stored preset exits digest mode, and popstate restores it', async () => {
    localStorage.setItem('preloop.cost.dateRange', 'last-30');
    window.history.replaceState({}, '', digestUrl);
    const element = await fixture<CostView>(html`<cost-view></cost-view>`);
    await settled(element);
    element.shadowRoot
      ?.querySelector('time-range-select')
      ?.dispatchEvent(
        new CustomEvent('range-change', { detail: { value: 'last-30' } })
      );
    await settled(element);
    expect(window.location.search).to.equal('?panel=pricing&range=last-30');
    expect(element.shadowRoot?.textContent).not.to.contain('Digest period:');
    window.history.replaceState({}, '', digestUrl);
    window.dispatchEvent(new PopStateEvent('popstate'));
    await settled(element);
    expect(element.shadowRoot?.textContent).to.contain('Digest period:');
    // The digest window is closed, so its first answer is reused from the
    // session cache instead of read again.
    expect(
      (element as unknown as { currentPeriod: { startDate: string } })
        .currentPeriod.startDate
    ).to.equal(digestStart);
  });

  it('ordinary preset changes add no history entry and leaving digest mode drops the account label', async () => {
    localStorage.setItem('preloop.cost.dateRange', 'last-30');
    window.history.replaceState({}, '', digestUrl);
    const element = await fixture<CostView>(html`<cost-view></cost-view>`);
    await settled(element);
    expect(element.shadowRoot?.textContent).to.contain('Active account:');
    const pushSpy = sinon.spy(window.history, 'pushState');
    try {
      const select = element.shadowRoot?.querySelector('time-range-select');
      select?.dispatchEvent(
        new CustomEvent('range-change', { detail: { value: 'last-7' } })
      );
      await settled(element);
      expect(pushSpy.callCount).to.equal(1);
      expect(element.shadowRoot?.textContent).not.to.contain('Active account:');
      select?.dispatchEvent(
        new CustomEvent('range-change', { detail: { value: 'last-30' } })
      );
      await settled(element);
      expect(pushSpy.callCount).to.equal(1);
    } finally {
      pushSpy.restore();
    }
  });

  it('blocks mismatched accounts before every analytics request and rechecks after switching', async () => {
    accountPayload.id = '00000000-0000-4000-8000-000000000002';
    window.history.replaceState({}, '', digestUrl);
    const element = await fixture<CostView>(html`<cost-view></cost-view>`);
    await settled(element);
    expect(costUrls()).to.have.length(0);
    expect(element.shadowRoot?.textContent).to.contain(
      'This digest belongs to a different account'
    );
    expect(
      element.shadowRoot?.querySelector('[aria-label="Cost summary metrics"]')
    ).not.to.exist;
    expect(window.location.search).to.contain('account_id=');
    accountPayload.id = digestAccount;
    window.dispatchEvent(new PopStateEvent('popstate'));
    await settled(element);
    expect(costUrls().length).to.be.greaterThan(0);
  });

  it('invalid account links issue no analytics query; invalid dates fall back to the stored preset', async () => {
    window.history.replaceState(
      {},
      '',
      digestUrl + `&account_id=${digestAccount}`
    );
    const element = await fixture<CostView>(html`<cost-view></cost-view>`);
    await settled(element);
    expect(costUrls()).to.have.length(0);
    expect(element.shadowRoot?.textContent).to.contain(
      'Invalid digest account link'
    );
    localStorage.setItem('preloop.cost.dateRange', 'last-7');
    window.history.replaceState(
      {},
      '',
      '/console/cost?start_date=2026-02-30T00:00:00Z&end_date=' + digestEnd
    );
    window.dispatchEvent(new PopStateEvent('popstate'));
    await settled(element);
    expect(costUrls().length).to.be.greaterThan(0);
    expect(costUrls().every((url) => !url.includes('2026-02-30'))).to.equal(
      true
    );
    expect(element.shadowRoot?.textContent).to.contain(
      'Invalid digest date range'
    );
  });
  it('unauthorized account context cannot load digest figures', async () => {
    accountStatus = 403;
    window.history.replaceState({}, '', digestUrl);
    const element = await fixture<CostView>(html`<cost-view></cost-view>`);
    await settled(element);
    expect(element.shadowRoot?.querySelector('sl-tab-group')).not.to.exist;
    expect(
      fetchStub
        .getCalls()
        .some(({ args }) => String(args[0]).includes('/cost/health'))
    ).to.be.false;
    expect(costUrls()).to.have.length(0);
    expect(
      element.shadowRoot?.querySelector('[aria-label="Cost summary metrics"]')
    ).not.to.exist;
    expect(element.shadowRoot?.textContent).to.contain(
      'Failed to fetch account details'
    );
  });

  describe('subscription workload and accounting health (#1401)', () => {
    async function loadView(): Promise<CostView> {
      const element = (await fixture(
        html`<cost-view></cost-view>`
      )) as CostView;
      await waitUntil(
        () => (element as unknown as { loading: boolean }).loading === false
      );
      await element.updateComplete;
      return element;
    }

    // protects=separate estimates / fails_when=fee counted twice / no_claim=provider invoices
    it('shows subscription workload apart from spend, labelled as an estimate with coverage', async () => {
      summaryPayload = {
        ...summary,
        total_cost: 9,
        subscription_fees: {
          total: 0.5,
          currency: 'USD',
          other_currencies: [],
          unassigned: 0.5,
          by_user: [],
          by_subscription: [
            {
              plan_label: 'Cursor',
              amount: 0.5,
              price_source: 'list',
              currency: 'USD',
            },
          ],
          unpriced: [{ reason: 'needs_price' }],
        },
        subscription_usage: {
          request_count: 4,
          prompt_tokens: 300,
          completion_tokens: 100,
          total_tokens: 400,
          api_equivalent_cost: 1.25,
          api_equivalent_cost_is_estimate: true,
          covered_requests: 3,
          coverage: 0.75,
          billed: null,
          billed_available: false,
        },
      };
      const element = await loadView();

      const spend = element.shadowRoot?.querySelector(
        '[aria-label="Cost summary metrics"]'
      );
      expect(spend?.textContent).to.contain('$8.50');
      expect(spend?.textContent).not.to.contain('$1.25');

      const block = element.shadowRoot?.querySelector(
        '[aria-label="Subscription workload"]'
      );
      expect(block).to.exist;
      const text = (block?.textContent ?? '').replace(/\s+/g, ' ');
      expect(text).not.to.contain('not included in spend above');
      expect(spend?.textContent).to.contain('Total cost');
      expect(spend?.textContent).to.contain('$9.00');
      expect(text).to.contain('2.5 times the fees');
      expect(block?.querySelector('a')?.textContent).to.contain(
        '1 subscription has no price'
      );
      expect(text).to.contain('API-equivalent cost (estimate)');
      expect(text).to.contain('$1.25');
      expect(text).to.contain('Coverage 75%: 3 of 4 requests');
      const billed = block?.querySelector('[data-testid="subscription-fees"]');
      expect(billed?.textContent).to.contain('$0.50');
    });

    it('renders no subscription block when the window has none', async () => {
      const element = await loadView();
      expect(
        element.shadowRoot?.querySelector(
          '[aria-label="Subscription workload"]'
        )
      ).to.equal(null);
      expect(
        element.shadowRoot?.querySelector('[aria-label="Accounting health"]')
      ).to.equal(null);
    });

    it('surfaces the subscription billing and token detail findings, not passing checks', async () => {
      healthPayload = {
        window_hours: 24,
        status: 'warn',
        checks: [
          { key: 'costs_priced', status: 'pass', detail: 'priced fine' },
          {
            key: 'token_details_normalized',
            status: 'warn',
            detail:
              '2 of 5 requests with provider cache/reasoning detail have normalized cache/reasoning columns that are missing or differ',
          },
          {
            key: 'subscription_billing_coverage',
            status: 'warn',
            detail:
              'Subscription billing coverage unavailable: API-equivalent cost is an estimate, billed subscription dollars are not tracked. 4 subscription requests in window.',
          },
        ],
      };
      const element = await loadView();
      await waitUntil(
        () =>
          element.shadowRoot?.querySelector('[aria-label="Accounting health"]'),
        'the accounting findings must render'
      );
      const alert = element.shadowRoot?.querySelector(
        '[aria-label="Accounting health"]'
      );
      const items = Array.from(alert?.querySelectorAll('li') ?? []).map(
        (item) => item.getAttribute('data-check')
      );
      expect(items).to.deep.equal([
        'token_details_normalized',
        'subscription_billing_coverage',
      ]);
      expect(alert?.textContent).to.contain(
        'Subscription billing coverage unavailable'
      );
      expect(alert?.textContent).not.to.contain('priced fine');
      // Health has its own lookback; say so next to the range-scoped block.
      expect(alert?.textContent).to.contain('last 24 hours');
    });

    it('keeps the accounting notice compact and inline (#1696)', async () => {
      healthPayload = {
        window_hours: 24,
        status: 'warn',
        checks: [
          {
            key: 'subscription_billing_coverage',
            status: 'warn',
            detail: 'detail text',
          },
        ],
      };
      const element = await loadView();
      await waitUntil(
        () =>
          element.shadowRoot?.querySelector('[aria-label="Accounting health"]'),
        'the accounting findings must render'
      );
      const notice = element.shadowRoot?.querySelector(
        '[aria-label="Accounting health"]'
      ) as HTMLDetailsElement;
      expect(notice.tagName).to.equal('DETAILS');
      expect(notice.open).to.equal(false);
      expect(
        (notice.querySelector('summary')?.textContent ?? '').replace(
          /\s+/g,
          ' '
        )
      ).to.contain('1 accounting check needs attention');
    });

    it('puts the spend chart before subscription workload and catalog (#1696)', async () => {
      const element = await loadView();
      const results = element.shadowRoot?.querySelector('.results');
      const kids = Array.from(results?.children ?? []);
      const idx = (sel: string) =>
        kids.findIndex((el) => el.matches(sel) || !!el.querySelector(sel));
      const metrics = idx('[aria-label="Cost summary metrics"]');
      const chart = idx('spend-chart');
      const sub = idx('[aria-label="Subscription workload"]');
      expect(metrics).to.be.greaterThan(-1);
      expect(chart).to.be.greaterThan(metrics);
      if (sub !== -1) expect(sub).to.be.greaterThan(chart);
    });
  });

  describe('digest from another account', () => {
    const otherAccount = '00000000-0000-4000-8000-000000000002';

    function notice(element: CostView): Element | null {
      return element.shadowRoot!.querySelector('.digest-notice');
    }

    it('tells an open-source user to sign in to the other account', async () => {
      accountPayload.id = otherAccount;
      featuresPayload = {};
      window.history.replaceState({}, '', digestUrl);
      const element = await fixture<CostView>(html`<cost-view></cost-view>`);
      await settled(element);
      await waitUntil(() =>
        notice(element)?.textContent?.includes('Sign in to that account')
      );
      expect(notice(element)?.querySelector('sl-button')).to.not.exist;
      expect(
        fetchStub
          .getCalls()
          .some((call) => String(call.args[0]).includes('/me/memberships'))
      ).to.equal(false);
    });

    it('starts no chart read for a digest window it is about to block', async () => {
      accountPayload.id = otherAccount;
      featuresPayload = {};
      window.history.replaceState({}, '', digestUrl);
      const element = await fixture<CostView>(html`<cost-view></cost-view>`);
      await settled(element);
      await waitUntil(() => notice(element));
      await element.updateComplete;
      expect(element.shadowRoot!.querySelector('spend-chart')).to.not.exist;
      expect(
        fetchStub
          .getCalls()
          .some((call) => String(call.args[0]).includes('/cost/timeseries'))
      ).to.equal(false);
    });

    it('offers to switch when the person is a member of that account', async () => {
      accountPayload.id = otherAccount;
      featuresPayload = { multi_account: true };
      membershipsPayload = [
        { account_id: otherAccount, account_name: 'Current account' },
        { account_id: digestAccount, account_name: 'Example subsidiary' },
      ];
      window.history.replaceState({}, '', digestUrl);
      const element = await fixture<CostView>(html`<cost-view></cost-view>`);
      await settled(element);
      await waitUntil(() => notice(element)?.querySelector('sl-button'));
      await element.updateComplete;
      const button = notice(element)!.querySelector('sl-button')!;
      expect(button.textContent?.trim()).to.equal(
        'Switch to Example subsidiary and open'
      );

      const navigate = sinon.stub(element as any, 'navigateAfterSwitch');
      (button as HTMLElement).click();
      await waitUntil(() => navigate.called, 'did not navigate after switch');
      const switchCall = fetchStub
        .getCalls()
        .find((call) => String(call.args[0]).includes('/auth/switch-account'));
      expect(JSON.parse(String(switchCall!.args[1].body))).to.deep.equal({
        account_id: digestAccount,
      });
      // The same digest link reopens in the switched account.
      expect(navigate.firstCall.args[0]).to.contain(
        `account_id=${digestAccount}`
      );
    });

    it('says so when the person is not a member of that account', async () => {
      accountPayload.id = otherAccount;
      featuresPayload = { multi_account: true };
      membershipsPayload = [
        { account_id: otherAccount, account_name: 'Current account' },
      ];
      window.history.replaceState({}, '', digestUrl);
      const element = await fixture<CostView>(html`<cost-view></cost-view>`);
      await settled(element);
      await waitUntil(() =>
        notice(element)?.textContent?.includes('not a member')
      );
      expect(notice(element)?.querySelector('sl-button')).to.not.exist;
    });
  });
});

describe('sortColumnsToList', () => {
  it('maps a Spend column to a shared-table column', () => {
    const [name, cost] = sortColumnsToList<{ name: string; cost: number }>([
      { key: 'name', label: 'Agent', numeric: false, value: (r) => r.name },
      { key: 'cost', label: 'Cost', numeric: true, value: (r) => r.cost },
    ]);
    expect(name.id).to.equal('name');
    expect(name.hideable).to.equal(false);
    expect(name.firstSort).to.equal('asc');
    expect(name.searchText!({ name: 'Builder', cost: 1 })).to.equal('Builder');
    expect(cost.numeric).to.equal(true);
    expect(cost.sort).to.equal('number');
    expect(cost.firstSort).to.equal('desc');
    expect(cost.searchText!({ name: 'x', cost: 12 })).to.equal('');
    expect(cost.cell({ name: 'x', cost: 12 })).to.equal('12');
  });
});
