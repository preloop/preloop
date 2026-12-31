import { aTimeout, expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import { answerConfirmDialog } from '../../utils/test-confirm-dialog';
import { readAttentionSummary } from '../../utils/attention-summary';

import { invalidateApiCaches } from '../../api';
import {
  PHONE_WIDTH,
  createPhoneFrame,
  type EmptyPhoneFrame,
} from '../../test-helpers/phone-frame';
import { resetConfirmDialogForTests } from '../../components/confirm-dialog';
import '../../components/view-header.ts';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import './attention-view';
import type { AttentionView } from './attention-view';
import { fleetExtensionFindings } from '../../test-helpers/fleet-extension-findings';
import { prepareExtensionAttentionItem } from '../../utils/attention-extension';

describe('AttentionView', () => {
  let fetchStub: sinon.SinonStub;
  let pendingGatewaySummary: Promise<void> | null = null;
  let connectStub: sinon.SinonStub;
  let subscribeStub: sinon.SinonStub;
  let approvalsResponse: any[];
  let executionsResponse: any[];
  let policiesResponse: any[];
  let dismissalsResponse: any[];
  let dismissalsSupported = true;
  let rejectPolicies = false;
  let gatePriceOverrides = false;
  let permissions: string[] | null = null;
  let agentsResponse: any[];
  let usageByModel: any[];
  let agentDeletes: string[];
  let dismissalWrites: { url: string; method: string; body: any }[];
  let policyNoticesResponse: any[] = [];
  let spendOutliersResponse: any[];
  let extensionItemsResponse: any[];
  let deliveryReportsResponse: any[];
  let answeredResponse: any[] = [];
  let declinedResponse: any[] = [];
  /** Overrides approve/decline POSTs and single-request GETs when set. */
  let approvalDecision: ((url: string, init?: RequestInit) => Response) | null =
    null;

  const json = (data: unknown) =>
    new Response(JSON.stringify(data), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });

  it('renders only pending delivery reports, expands proposals, and supports dismissal', async () => {
    deliveryReportsResponse = [
      {
        id: 'report-1',
        fingerprint: 'pending-1',
        projects: ['example/app'],
        started_at: '2026-10-24T07:00:00Z',
        proposals: [
          {
            key: 'reopen:example/app#7',
            kind: 'reopen',
            title: 'Reopen example/app#7',
            reason: 'Criterion needs a measurement',
            stale_reason: 'New commits landed',
            unconfirmed: false,
          },
        ],
      },
    ];
    const el = await fixture<AttentionView>(
      html`<attention-view></attention-view>`
    );
    await waitUntil(() =>
      el.shadowRoot!.querySelector('[data-item-id="delivery_report:report-1"]')
    );
    const row = el.shadowRoot!.querySelector(
      '[data-item-id="delivery_report:report-1"]'
    )!;
    expect(row.querySelector('.severity-dot.warning')).to.exist;
    expect(row.textContent).to.include('Reopen example/app#7');
    expect(row.textContent).to.include('Stale');
    expect(
      row.querySelector(
        'a[href="/console/delivery-reports/report-1#needs-you"]'
      )
    ).to.exist;
    const menu = row.querySelector('sl-menu-item[value="expected"]')!;
    menu
      .closest('sl-menu')!
      .dispatchEvent(
        new CustomEvent('sl-select', { detail: { item: menu }, bubbles: true })
      );
    await waitUntil(() =>
      dismissalWrites.some((w) => w.body?.fingerprint === 'pending-1')
    );
  });

  it('renders no delivery-report section when nothing is pending', async () => {
    deliveryReportsResponse = [
      { id: 'report-1', projects: [], proposals: [], fingerprint: 'empty' },
    ];
    const el = await fixture<AttentionView>(
      html`<attention-view></attention-view>`
    );
    await waitUntil(() => !(el as any).loading);
    expect(el.shadowRoot!.querySelector('#delivery-report-needs-you')).to.not
      .exist;
  });

  it('renders plugin items with severity, links and the existing dismissal flow', async () => {
    extensionItemsResponse = [
      {
        id: 'one',
        source: 'example:configuration',
        title: 'Review example',
        detail: 'Configuration changed',
        href: '/console/settings/example',
        severity: 'action',
        opened_at: '2026-10-17T00:00:00Z',
      },
      {
        id: 'two',
        source: 'example:configuration',
        title: 'Example information',
        detail: 'For information',
        href: '/console/settings/example',
        severity: 'info',
        opened_at: '2026-10-17T00:00:00Z',
      },
    ];
    const el = await fixture<AttentionView>(
      html`<attention-view></attention-view>`
    );
    await waitUntil(
      () => !!el.shadowRoot?.textContent?.includes('Review example')
    );
    const root = el.shadowRoot!;
    expect(root.querySelector('a[href="/console/settings/example"]')).to.exist;
    const rows = [...root.querySelectorAll('.attention-row')];
    const action = rows.find((row) =>
      row.textContent?.includes('Review example')
    )!;
    const info = rows.find((row) =>
      row.textContent?.includes('Example information')
    )!;
    expect(action.querySelector('.severity-dot.warning')).to.exist;
    expect(info.querySelector('.severity-dot.low')).to.exist;
    const menu = action.querySelector(
      'sl-menu-item[value="expected"]'
    ) as HTMLElement;
    expect(menu).to.exist;
    menu
      .closest('sl-menu')!
      .dispatchEvent(
        new CustomEvent('sl-select', { detail: { item: menu }, bubbles: true })
      );
    await waitUntil(() =>
      dismissalWrites.some((write) => write.body?.reason === 'expected')
    );
    expect(dismissalWrites[0].url).to.include('extension');
  });

  it('does not render an empty extension section', async () => {
    const el = await fixture<AttentionView>(
      html`<attention-view></attention-view>`
    );
    await waitUntil(() => !el.shadowRoot?.querySelector('sl-spinner'));
    expect(el.shadowRoot?.querySelector('#extensions')).not.to.exist;
  });

  for (const scenario of [
    'available',
    'no capability',
    'no permission',
    'unavailable',
  ] as const) {
    it(`names fleet extension findings with gated evidence: ${scenario}`, async () => {
      const findings = [
        ...fleetExtensionFindings,
        {
          ...fleetExtensionFindings[0],
          id: '00000000-0000-4000-8000-000000000098',
          evidence: {
            ...fleetExtensionFindings[0].evidence,
            extension_id: 'new-helper',
            reason: 'new_since_baseline',
            approval_state: 'unknown',
          },
        },
      ];
      extensionItemsResponse = findings.map((finding) => ({
        id: finding.id,
        source: 'fleet_evidence:findings',
        title: finding.title,
        detail: finding.detail,
        href: finding.href,
        severity: 'action',
        opened_at: finding.opened_at,
      }));
      fetchStub
        .withArgs(
          sinon.match((input: unknown) =>
            String(input).endsWith('/fleet/device-fleet')
          )
        )
        .callsFake(async () =>
          json({
            items: [
              {
                device_key: fleetExtensionFindings[0].device_key,
                hostname: 'workstation-east',
                users: [{ label: 'Jane Doe' }],
              },
            ],
          })
        );
      fetchStub
        .withArgs(
          sinon.match((input: unknown) => String(input).includes('/features'))
        )
        .callsFake(async () =>
          json({ features: { fleet_coverage: scenario !== 'no capability' } })
        );
      fetchStub
        .withArgs(
          sinon.match((input: unknown) => String(input).includes('/users/me'))
        )
        .callsFake(async () =>
          json({
            permissions:
              scenario === 'no permission'
                ? []
                : ['view_device_fleet', 'manage_agents'],
          })
        );
      fetchStub
        .withArgs(
          sinon.match((input: unknown) =>
            String(input).includes('/fleet/findings')
          )
        )
        .callsFake(async () =>
          scenario === 'unavailable'
            ? new Response('', { status: 503 })
            : json({
                items: [
                  ...findings,
                  {
                    ...fleetExtensionFindings[0],
                    id: '00000000-0000-4000-8000-000000000099',
                    evidence: {
                      extension_id: 'outside-attention',
                      kind: 'skill',
                      reason: 'unapproved',
                    },
                  },
                ],
              })
        );
      const el = await fixture<AttentionView>(
        html`<attention-view></attention-view>`
      );
      await waitUntil(() => !(el as any).loading);
      await el.updateComplete;
      const titles = [
        ...el.shadowRoot!.querySelectorAll('#extensions .attention-row'),
      ].map((row) => row.textContent);
      expect(titles).to.have.length(4);
      if (scenario === 'available') {
        for (const title of [
          'review-helper (skill): Unapproved',
          'release-check (hook): Content changed',
          'build-tools (plugin): Version outside constraint',
        ]) {
          expect(titles.some((text) => text?.includes(title))).to.equal(true);
        }
        const section = el.shadowRoot!.querySelector('#extensions')!;
        expect(section.querySelectorAll('time[title]')).to.have.length(4);
        expect(titles[0]).to.contain('review-helper');
        expect(titles[3]).to.contain('new-helper');
        expect(
          section
            .querySelector('.attention-row .severity-dot')
            ?.classList.contains('critical')
        ).to.be.true;
        expect(
          section.querySelector('.attention-row:last-child .severity-dot.low')
        ).to.exist;
        expect(
          section.textContent!.split('Inventory shows files found on disk.')
        ).to.have.length(2);
        expect(section.textContent).not.to.contain('T10:00:00Z');
        expect(section.textContent).to.contain(
          'On workstation-east · Associated with Jane Doe'
        );
        const link = new URL(
          section.querySelector<HTMLAnchorElement>('a.row-title')!.href
        );
        expect(link.searchParams.get('device')).to.equal(
          fleetExtensionFindings[0].device_key
        );
        expect(
          fleetExtensionFindings.some(
            (finding) => finding.id === link.searchParams.get('finding')
          )
        ).to.equal(true);
        const original = await prepareExtensionAttentionItem(
          extensionItemsResponse[0]
        );
        expect((el as any).extensionItems[0].fingerprint).to.equal(
          original.fingerprint
        );
      } else {
        expect(
          titles.every((text) =>
            text?.includes(fleetExtensionFindings[0].title)
          )
        ).to.equal(true);
      }
      const reads = fetchStub
        .getCalls()
        .filter((call) => String(call.args[0]).includes('/fleet/findings'));
      expect(reads).to.have.length(
        scenario === 'available' || scenario === 'unavailable' ? 1 : 0
      );
      if (scenario === 'available') {
        const approve = fetchStub
          .withArgs(
            sinon.match((input: unknown) =>
              String(input).endsWith('/extension-approvals/bulk')
            )
          )
          .resolves(json({ count: 1 }));
        const button = el.shadowRoot!.querySelector<HTMLElement>(
          '#extensions .card-header-with-action sl-button'
        )!;
        button.click();
        await waitUntil(() => document.querySelector('confirm-dialog'));
        const confirmation = document.querySelector(
          'confirm-dialog'
        ) as HTMLElement & { updateComplete: Promise<boolean> };
        await confirmation.updateComplete;
        expect(approve.called).to.be.false;
        confirmation
          .shadowRoot!.querySelector<HTMLElement>(
            '[data-testid="confirm-dialog-confirm"]'
          )!
          .click();
        await waitUntil(() => approve.calledOnce);
        expect(
          JSON.parse(approve.firstCall.args[1]!.body as string)
        ).to.deep.equal({
          approval_state: 'approved',
          only_undecided: true,
          extensions: [
            {
              agent_kind: 'claude_code',
              extension_kind: 'skill',
              extension_id: 'new-helper',
            },
          ],
        });
      }
    });
  }

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    pendingGatewaySummary = null;
    invalidateApiCaches();
    rejectPolicies = false;
    gatePriceOverrides = false;
    dismissalsSupported = true;
    permissions = null;
    dismissalsResponse = [];
    dismissalWrites = [];
    agentsResponse = [];
    usageByModel = [];
    agentDeletes = [];
    spendOutliersResponse = [];
    extensionItemsResponse = [];
    deliveryReportsResponse = [];
    window.location.hash = '';

    approvalsResponse = [
      {
        id: 'approval-1',
        tool_name: 'refund_order',
        status: 'pending',
        requested_at: new Date(Date.now() - 60_000).toISOString(),
      },
    ];
    executionsResponse = [
      {
        id: 'execution-1',
        flow_id: 'flow-1',
        flow_name: 'Refund Assistant',
        status: 'FAILED',
        start_time: new Date(Date.now() - 3_600_000).toISOString(),
        end_time: new Date(Date.now() - 3_500_000).toISOString(),
      },
    ];
    policiesResponse = [
      {
        id: 'budget-global',
        subject_type: 'global',
        subject_id: null,
        model_alias: null,
        period: 'monthly',
        hard_limit_usd: 50,
        soft_limit_usd: 40,
        current_spend_usd: 55,
      },
    ];

    fetchStub = sinon
      .stub(window, 'fetch')
      .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.includes('/gateway-usage/summary') && pendingGatewaySummary) {
          await pendingGatewaySummary;
        }

        if (url.startsWith('/api/v1/attention/extension-items'))
          return json([
            ...extensionItemsResponse,
            ...deliveryReportsResponse.map((report) => ({
              id: report.id,
              source: 'core:delivery_report',
              title: 'Delivery report needs you',
              detail: `${report.proposals.length} pending proposals`,
              href: `/console/delivery-reports/${report.id}#needs-you`,
              severity: 'action',
              opened_at: report.started_at,
              delivery_report: report,
            })),
          ]);
        if (url.startsWith('/api/v1/attention/dismissals')) {
          if (!dismissalsSupported) {
            return new Response('{"detail":"Not Found"}', { status: 404 });
          }
          const method = (init?.method || 'GET').toUpperCase();
          if (method === 'GET') {
            return json({ items: dismissalsResponse });
          }
          dismissalWrites.push({
            url,
            method,
            body: init?.body ? JSON.parse(String(init.body)) : null,
          });
          if (method === 'DELETE') {
            dismissalsResponse = [];
            return new Response(null, { status: 204 });
          }
          const body = JSON.parse(String(init!.body));
          const record = {
            id: 'dismissal-1',
            item_id: decodeURIComponent(url.split('/').pop()!),
            fingerprint: body.fingerprint,
            reason: body.reason,
            snooze_until: null,
            dismissed_by_user_id: 'user-1',
            dismissed_by_username: 'tester',
            created_at: new Date().toISOString(),
          };
          dismissalsResponse = [record];
          return json(record);
        }
        if (url.startsWith('/api/v1/billing/cost/pricing-overrides')) {
          // What a plan without the price_overrides capability answers.
          return gatePriceOverrides
            ? new Response(
                JSON.stringify({
                  detail: {
                    code: 'upgrade_required',
                    feature: 'price_overrides',
                  },
                }),
                {
                  status: 402,
                  headers: { 'Content-Type': 'application/json' },
                }
              )
            : json([]);
        }
        if (url.startsWith('/api/v1/approval-requests')) {
          if (approvalDecision && !url.includes('?')) {
            return approvalDecision(url, init);
          }
          if (url.includes('status=approved')) return json(answeredResponse);
          if (url.includes('status=declined')) return json(declinedResponse);
          return json(approvalsResponse);
        }
        if (url.startsWith('/api/v1/policies/notices/summary')) {
          return json({ days: 7, rules: policyNoticesResponse });
        }
        if (url.startsWith('/api/v1/attention/spend-outliers/settings')) {
          return json({
            daily_multiple: 3,
            min_history_days: 7,
            top_tier_model_prefixes: ['top-model'],
            top_tier_share: 0.5,
            session_cost_threshold_usd: null,
            configured: false,
          });
        }
        if (url.startsWith('/api/v1/attention/spend-outliers')) {
          return json({ items: spendOutliersResponse });
        }
        if (url.startsWith('/api/v1/flows/executions')) {
          return json(executionsResponse);
        }
        if (url.startsWith('/api/v1/budget/policies')) {
          return rejectPolicies
            ? new Response('{"detail":"forbidden"}', { status: 403 })
            : json(policiesResponse);
        }
        if (url.startsWith('/api/v1/agents')) {
          if ((init?.method || 'GET').toUpperCase() === 'DELETE') {
            agentDeletes.push(url);
            return json({ message: 'removed' });
          }
          return json({ items: agentsResponse, total: agentsResponse.length });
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
            price_catalog: {
              fetched_at: new Date().toISOString(),
              model_count: 120,
            },
            usage_by_model: usageByModel,
            usage_by_flow: [],
            usage_by_session: [],
          });
        }
        if (url === '/api/v1/features') {
          return json({ features: { billing: true } });
        }
        if (url === '/api/v1/auth/users/me') {
          return json({
            id: 'user-1',
            username: 'tester',
            email: 'tester@example.com',
            permissions,
          });
        }
        return json({ detail: `Unhandled ${url}` });
      });

    connectStub = sinon.stub(unifiedWebSocketManager, 'connect').resolves();
    subscribeStub = sinon
      .stub(unifiedWebSocketManager, 'subscribe')
      .callsFake(() => () => undefined);
  });

  afterEach(() => {
    policyNoticesResponse = [];
    answeredResponse = [];
    declinedResponse = [];
    approvalDecision = null;
    invalidateApiCaches();
    fetchStub.restore();
    connectStub.restore();
    subscribeStub.restore();
    localStorage.clear();
  });

  it('explains a permissions failure and retries decisions independently of pending analytics', async () => {
    let release!: () => void;
    pendingGatewaySummary = new Promise<void>((resolve) => {
      release = resolve;
    });
    fetchStub
      .withArgs('/api/v1/auth/users/me')
      .onFirstCall()
      .resolves(new Response('{}', { status: 500 }));
    fetchStub
      .withArgs('/api/v1/auth/users/me')
      .onSecondCall()
      .resolves(json({ id: 'user-1', permissions: null }));
    const el = await fixture<AttentionView>(
      html`<attention-view></attention-view>`
    );
    try {
      await waitUntil(
        () => (el as any).approvalsReady && !!(el as any).permissionsError
      );
      await el.updateComplete;
      expect(el.shadowRoot!.textContent).to.include(
        'Could not load your permissions'
      );
      expect(
        (el.shadowRoot!.querySelector('.row-approve') as any).disabled
      ).to.equal(true);
      (
        el.shadowRoot!.querySelector('.retry-permissions') as HTMLElement
      ).click();
      await waitUntil(() => (el as any).permissionsReady);
      await el.updateComplete;
      expect((el as any).loading).to.equal(true);
      expect(el.shadowRoot!.querySelector('.retry-permissions')).to.equal(null);
      expect(
        (el.shadowRoot!.querySelector('.row-approve') as any).disabled
      ).to.equal(false);
      expect(
        fetchStub
          .getCalls()
          .filter((call) =>
            call.args[0].toString().includes('/gateway-usage/summary')
          )
      ).to.have.length(1);
      (el.shadowRoot!.querySelector('.row-approve') as HTMLElement).click();
      await waitUntil(() => (el as any).resolvedApprovalIds.has('approval-1'));
    } finally {
      release();
    }
    await (el as any).refreshInFlight;
  });

  it('loads current permissions after reconnect while old profile and analytics remain pending', async () => {
    let releaseOldProfile!: () => void;
    let releaseAnalytics!: () => void;
    const oldProfile = new Promise<void>((resolve) => {
      releaseOldProfile = resolve;
    });
    pendingGatewaySummary = new Promise<void>((resolve) => {
      releaseAnalytics = resolve;
    });
    let profileCalls = 0;
    fetchStub.withArgs('/api/v1/auth/users/me').callsFake(async () => {
      if (++profileCalls === 1) {
        await oldProfile;
        return json({ id: 'old-user', permissions: [] });
      }
      return json({ id: 'current-user', permissions: ['approve_requests'] });
    });
    const el = await fixture<AttentionView>(
      html`<attention-view></attention-view>`
    );
    await waitUntil(() => profileCalls === 1 && (el as any).approvalsReady);
    const parent = el.parentElement!;
    el.remove();
    expect((el as any).permissionsLoading).to.equal(false);
    expect((el as any).permissionsReady).to.equal(false);
    // Simulate a changed identity on reconnection; normal same-identity
    // reconnects can reuse the transport but need fresh lifecycle callbacks.
    invalidateApiCaches();
    try {
      parent.append(el);
      await waitUntil(() => profileCalls === 2 && (el as any).permissionsReady);
      expect((el as any).permissions).to.deep.equal(['approve_requests']);
      expect((el as any).loading).to.equal(true);
      releaseOldProfile();
      await oldProfile;
      await aTimeout(0);
      expect((el as any).permissions).to.deep.equal(['approve_requests']);
    } finally {
      releaseOldProfile();
      releaseAnalytics();
    }
    await (el as any).refreshInFlight;
  });

  it('shows approvals while analytics are pending without claiming all-clear or complete counts', async () => {
    let release!: () => void;
    pendingGatewaySummary = new Promise<void>((resolve) => {
      release = resolve;
    });
    const el = await fixture<AttentionView>(
      html`<attention-view></attention-view>`
    );
    try {
      await waitUntil(() => (el as any).approvalsReady);
      await el.updateComplete;
      expect(el.shadowRoot!.textContent).to.include('refund_order');
      expect(el.shadowRoot!.textContent).to.include(
        'Loading other attention items'
      );
      expect(el.shadowRoot!.textContent).not.to.include(
        'Nothing needs you right now'
      );
      expect(el.shadowRoot!.querySelector('.chip-strip')).not.to.exist;
      expect(el.shadowRoot!.querySelector('#approvals')).to.exist;
    } finally {
      release();
    }
    await (el as any).refreshInFlight;
  });

  it('holds websocket bursts to one active wave and one trailing refresh', async () => {
    let release!: () => void;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    pendingGatewaySummary = pending;
    const el = await fixture<AttentionView>(
      html`<attention-view></attention-view>`
    );
    await waitUntil(() =>
      fetchStub
        .getCalls()
        .some((call) =>
          call.args[0].toString().includes('/gateway-usage/summary')
        )
    );
    const clock = sinon.useFakeTimers({
      toFake: ['setTimeout', 'clearTimeout'],
    });
    const reads = (part: string) =>
      fetchStub
        .getCalls()
        .filter((call) => call.args[0].toString().includes(part)).length;
    const count = () => reads('status=pending');
    try {
      for (let i = 0; i < 20; i++) {
        (el as any).activity.prompt();
        await clock.tickAsync(2000);
      }
      expect(count()).to.equal(1);
      const active = (el as any).refreshInFlight;
      release();
      await active;
      // Real time has barely moved, so the gap since the first read is left.
      expect(count()).to.equal(1);
      await clock.tickAsync(3000);
      expect(count()).to.equal(1);
      await clock.tickAsync(2000);
      if ((el as any).refreshInFlight) await (el as any).refreshInFlight;
      expect(count()).to.equal(2);
      await clock.tickAsync(10_000);
      expect(count()).to.equal(2);
      // The spend summary is the slowest read and is not renewed each time.
      expect(reads('/gateway-usage/summary')).to.equal(1);
      expect((el as any).usageSummary).to.exist;
    } finally {
      release();
      clock.restore();
    }
  });

  it('ignores a pending wave after disconnect and drops its queued refresh', async () => {
    let release!: () => void;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    pendingGatewaySummary = pending;
    const el = await fixture<AttentionView>(
      html`<attention-view></attention-view>`
    );
    const active = (el as any).refreshInFlight;
    (el as any).activity.prompt();
    el.remove();
    release();
    await active;
    expect((el as any).lastUpdatedAt).to.equal(null);
    expect((el as any).activity.timer).to.equal(undefined);
    expect((el as any).refreshQueued).to.equal(false);
  });

  const mount = async (): Promise<AttentionView> => {
    const el = (await fixture(
      html`<attention-view></attention-view>`
    )) as AttentionView;
    await waitUntil(
      () => !el.shadowRoot!.querySelector('sl-spinner'),
      'attention view finished loading'
    );
    await el.updateComplete;
    return el;
  };

  it('keeps approvals live when hidden activity requests are held', async () => {
    const el = await mount();
    await (el as any).refreshInFlight;
    const fetch = sinon.stub(el as any, 'performFetchAll').resolves();
    const hidden = sinon.stub(document, 'hidden').get(() => true);
    const clock = sinon.useFakeTimers({ now: Date.now() });
    const fire = (topic: string) =>
      subscribeStub
        .getCalls()
        .find((call) => call.args[0] === topic)!
        .args[1]({});
    try {
      fire('gateway_activity');
      await clock.tickAsync(31_000);
      expect(fetch.called).to.equal(false);
      fire('approvals');
      await clock.tickAsync(1500);
      expect(fetch.calledOnce).to.equal(true);
    } finally {
      clock.restore();
      hidden.restore();
      fetch.restore();
    }
  });

  const text = (el: AttentionView) =>
    el.shadowRoot!.textContent!.replace(/\s+/g, ' ');

  // A media query answers to the viewport, so the phone layout is only real
  // inside a 390px frame. The frame borrows the stubbed fetch from this
  // window and never opens a socket.
  let phoneFrame: EmptyPhoneFrame | undefined;
  const mountOnPhone = async (): Promise<AttentionView> => {
    phoneFrame = await createPhoneFrame({
      moduleUrl: new URL('./attention-view.ts', import.meta.url).href,
      tagName: 'attention-view',
    });
    const frameWindow = phoneFrame.frameWindow as unknown as {
      fetch: typeof window.fetch;
      WebSocket: unknown;
    };
    frameWindow.fetch = (...args: Parameters<typeof window.fetch>) =>
      window.fetch(...args);
    frameWindow.WebSocket = class {
      close() {}
      send() {}
      addEventListener() {}
      removeEventListener() {}
    };
    const el = phoneFrame.frameDocument.createElement(
      'attention-view'
    ) as AttentionView;
    phoneFrame.frameDocument.body.appendChild(el);
    await waitUntil(
      () => !el.shadowRoot!.querySelector('sl-spinner'),
      'attention view finished loading on the phone'
    );
    await phoneFrame.settle(el);
    await phoneFrame.settle(el);
    return el;
  };

  afterEach(() => {
    phoneFrame?.cleanup();
    phoneFrame = undefined;
  });

  it('opens no upgrade dialog when a gated input answers 402', async () => {
    // A brand new Free account loads this page first. Founder decision of
    // 2026-09-16: the paywall modal appears only on a user action, and this
    // list is read by the page, not by the reader.
    gatePriceOverrides = true;
    const seen: Event[] = [];
    const listener = (event: Event) => seen.push(event);
    window.addEventListener('show-upgrade-modal', listener);
    try {
      const el = await mount();
      expect(seen, 'no dialog on first load').to.have.length(0);
      // The page is not a casualty of the refusal either.
      expect(text(el)).to.contain('refund_order');
    } finally {
      window.removeEventListener('show-upgrade-modal', listener);
    }
  });

  it('groups items into sections with counts and actions', async () => {
    const el = await mount();

    expect(
      el.shadowRoot!.querySelector('view-header')!.getAttribute('headerText')
    ).to.equal('Needs attention');
    const sections = Array.from(
      el.shadowRoot!.querySelectorAll('sl-card[id]')
    ).map((card) => card.id);
    expect(sections).to.eql(['approvals', 'flows', 'budgets']);

    const approvals = el.shadowRoot!.querySelector('#approvals')!;
    expect(approvals.textContent).to.contain('refund_order');
    expect(approvals.querySelector('sl-badge')!.textContent!.trim()).to.equal(
      '1'
    );
    expect(
      approvals.querySelector('.row-action')!.getAttribute('href')
    ).to.equal('/console/approval/approval-1');

    const flows = el.shadowRoot!.querySelector('#flows')!;
    expect(flows.textContent).to.contain('Refund Assistant');
    // The count of a section is a solid pill, and says so by name.
    expect(
      flows
        .querySelector('.section-title sl-badge')!
        .classList.contains('solid')
    ).to.be.true;

    const budgets = el.shadowRoot!.querySelector('#budgets')!;
    expect(budgets.textContent).to.contain('Hard limit reached');
    expect(
      budgets.querySelector('.severity-dot')!.classList.contains('critical')
    ).to.be.true;
  });

  it('states how long an approval has been waiting, with the date on hover', async () => {
    approvalsResponse = [
      {
        id: 'approval-1',
        tool_name: 'Bash',
        status: 'pending',
        requested_at: new Date(Date.now() - 49 * 24 * 3600_000).toISOString(),
        managed_agent_name: 'Claude Code',
      },
    ];
    const el = await mount();

    const detail = el.shadowRoot!.querySelector('#approvals .row-detail')!;
    expect(detail.textContent!.trim()).to.equal('Claude Code · pending 7w');
    expect(detail.getAttribute('title')).to.not.be.null;
  });

  it('attributes an approval row to its agent, key, session and run', async () => {
    approvalsResponse = [
      {
        id: 'approval-1',
        tool_name: 'Bash',
        status: 'pending',
        requested_at: new Date(Date.now() - 60_000).toISOString(),
        // Empty denormalized name, resolved summaries present: the shape that
        // used to render as "AI agent".
        managed_agent_name: null,
        agent: {
          id: 'agent-1',
          name: 'Claude Code (laptop)',
          kind: 'claude_code',
        },
        api_key: { id: 'key-1', name: 'claude-code-laptop' },
        session: { id: 'session-1', subject: 'feature/attribution' },
        flow_execution: {
          id: 'exec-1',
          flow_id: 'flow-1',
          flow_name: 'Nightly audit',
        },
      },
    ];
    const el = await mount();

    const line = el.shadowRoot!.querySelector(
      '#approvals attribution-line'
    ) as HTMLElement & { shadowRoot: ShadowRoot };
    const text = line.shadowRoot.textContent!.replace(/\s+/g, ' ').trim();
    expect(text).to.contain('Claude Code (laptop)');
    expect(text).to.contain('claude-code-laptop');
    expect(text).to.contain('feature/attribution');
    expect(text).to.contain('Nightly audit');
    expect(
      Array.from(line.shadowRoot.querySelectorAll('a')).map((a) =>
        a.getAttribute('href')
      )
    ).to.deep.equal([
      '/console/agents/agent-1',
      '/console/settings/api-keys/key-1',
      '/console/runtime-sessions?sessionId=session-1',
      '/console/flows/executions/exec-1',
    ]);
    expect(
      el.shadowRoot!.querySelector('#approvals')!.textContent
    ).to.not.contain('AI agent');
  });

  it('attributes a key-only approval to the key alone', async () => {
    approvalsResponse = [
      {
        id: 'approval-1',
        tool_name: 'Bash',
        status: 'pending',
        requested_at: new Date(Date.now() - 60_000).toISOString(),
        api_key: { id: 'key-2', name: 'ci-deploy' },
      },
    ];
    const el = await mount();

    const line = el.shadowRoot!.querySelector(
      '#approvals attribution-line'
    ) as HTMLElement & { shadowRoot: ShadowRoot };
    expect(line.shadowRoot.textContent!.replace(/\s+/g, ' ').trim()).to.equal(
      'Key ci-deploy'
    );
  });

  it('approves an approval from its row', async () => {
    const el = await mount();

    const approve = el.shadowRoot!.querySelector(
      '#approvals .row-approve'
    ) as HTMLElement;
    expect(approve, 'expected an Approve on the row').to.exist;
    approvalsResponse = [];
    approve.click();

    await waitUntil(
      () =>
        fetchStub
          .getCalls()
          .some((call) =>
            String(call.args[0]).includes(
              '/api/v1/approval-requests/approval-1/approve'
            )
          ),
      'no approve call'
    );
    await waitUntil(
      () => !el.shadowRoot!.querySelector('#approvals'),
      'the decided row stayed on the page'
    );
  });

  it('leads a changed approval to its page instead of approving it', async () => {
    approvalsResponse = [
      {
        id: 'approval-1',
        tool_name: 'create_refund',
        status: 'pending',
        requested_at: new Date(Date.now() - 60_000).toISOString(),
        arguments_version: 1,
        argument_changes: [
          {
            name: 'amount',
            before: 120,
            after: 80,
            added: false,
            removed: false,
          },
        ],
        argument_history: [
          {
            version: 1,
            at: '2026-10-02T10:01:00Z',
            by: 'user-1',
            by_name: 'Jane Doe',
            channel: 'console',
            sent_to_other_approvers: false,
            changes: [],
          },
        ],
      },
    ];
    const el = await mount();
    const row = el.shadowRoot!.querySelector('#approvals .attention-row')!;
    expect(row.querySelector('.row-approve')).to.not.exist;
    expect(row.querySelector('.row-deny')).to.exist;
    const review = row.querySelector('.row-action')!;
    expect(review.textContent!.trim()).to.equal('Review changes');
    expect(review.getAttribute('href')).to.equal(
      '/console/approval/approval-1'
    );
    const changes = row.querySelector('argument-changes')!;
    await (changes as unknown as { updateComplete: Promise<boolean> })
      .updateComplete;
    expect(changes.shadowRoot!.textContent).to.contain(
      'Jane Doe changed amount'
    );
  });

  it('confirms before it denies from the row', async () => {
    const el = await mount();

    const deny = el.shadowRoot!.querySelector(
      '#approvals .row-deny'
    ) as HTMLElement;
    expect(deny.getAttribute('variant')).to.equal('danger');
    expect(deny.hasAttribute('outline'), 'Deny must be outline').to.be.true;
    deny.click();

    await waitUntil(
      () => !!document.querySelector('confirm-dialog'),
      'no confirm dialog'
    );
    const declined = () =>
      fetchStub
        .getCalls()
        .some((call) => String(call.args[0]).includes('/decline'));
    expect(declined(), 'denied without confirming').to.be.false;

    const root = document.querySelector('confirm-dialog')!.shadowRoot!;
    await waitUntil(() => root.activeElement?.localName === 'textarea');
    const field = root.querySelector('textarea')!;
    field.value = 'Review the delivery date';
    field.dispatchEvent(
      new KeyboardEvent('keydown', {
        key: 'Enter',
        bubbles: true,
        composed: true,
      })
    );
    await waitUntil(declined, 'no decline call');
    const call = fetchStub
      .getCalls()
      .find((call) => String(call.args[0]).includes('/decline'))!;
    expect(JSON.parse(String(call.args[1].body)).comment).to.equal(field.value);
    resetConfirmDialogForTests();
  });

  for (const action of ['approve', 'deny'] as const) {
    it(`keeps a successful ${action} removed when held analytics return an old approval snapshot`, async () => {
      let release!: () => void;
      pendingGatewaySummary = new Promise<void>((resolve) => {
        release = resolve;
      });
      const el = await fixture<AttentionView>(
        html`<attention-view></attention-view>`
      );
      try {
        await waitUntil(
          () => (el as any).approvalsReady && (el as any).permissionsReady
        );
        await el.updateComplete;
        const wave = (el as any).refreshInFlight;
        const button = el.shadowRoot!.querySelector(
          `#approvals .row-${action}`
        ) as HTMLElement;
        expect(button).to.exist;
        button.click();
        if (action === 'deny') {
          await waitUntil(() => !!document.querySelector('confirm-dialog'));
          (
            document
              .querySelector('confirm-dialog')!
              .shadowRoot!.querySelector(
                '[data-testid="confirm-dialog-confirm"]'
              ) as HTMLElement
          ).click();
        }
        await waitUntil(() =>
          (el as any).resolvedApprovalIds.has('approval-1')
        );
        await el.updateComplete;
        expect((el as any).busyItemId).to.equal(null);
        expect((el as any).loading).to.equal(true);
        expect((el as any).approvals).to.have.length(0);
        expect(el.shadowRoot!.querySelector('#approvals')).not.to.exist;
        // The original request deliberately still contains the decided row.
        expect(approvalsResponse[0].id).to.equal('approval-1');
        release();
        await wave;
        await el.updateComplete;
        expect((el as any).loading).to.equal(false);
        expect((el as any).approvals).to.have.length(0);
        expect(el.shadowRoot!.querySelector('#approvals')).not.to.exist;
      } finally {
        release();
        await (el as any).refreshInFlight;
        el.remove();
        resetConfirmDialogForTests();
      }
    });
  }

  it('sends a question to its detail page instead of a yes or no', async () => {
    approvalsResponse = [
      {
        id: 'approval-q',
        tool_name: 'ask_user',
        summary: 'Which branch?',
        is_question: true,
        status: 'pending',
        requested_at: new Date(Date.now() - 60_000).toISOString(),
      },
    ];
    const el = await mount();

    expect(el.shadowRoot!.querySelector('#approvals .row-approve')).to.not
      .exist;
    expect(
      el
        .shadowRoot!.querySelector('#approvals .row-action')!
        .getAttribute('href')
    ).to.equal('/console/approval/approval-q');
  });

  it('shows how long is left to decide, soonest deadline first', async () => {
    const inMinutes = (minutes: number) =>
      new Date(Date.now() + minutes * 60_000).toISOString();
    approvalsResponse = [
      {
        id: 'later',
        tool_name: 'later_tool',
        status: 'pending',
        requested_at: new Date(Date.now() - 60_000).toISOString(),
        expires_at: inMinutes(120),
      },
      {
        id: 'soonest',
        tool_name: 'soonest_tool',
        status: 'pending',
        requested_at: new Date(Date.now() - 600_000).toISOString(),
        expires_at: inMinutes(9),
      },
    ];
    const el = await mount();

    const rows = Array.from(
      el.shadowRoot!.querySelectorAll('#approvals .attention-row')
    );
    expect(rows.map((row) => row.getAttribute('data-item-id'))).to.eql([
      'approval:soonest',
      'approval:later',
    ]);
    const chip = rows[0].querySelector('.expiry-chip')!;
    expect(chip.textContent!.replace(/\s+/g, ' ').trim()).to.equal(
      'expires in 9m'
    );
    expect(chip.getAttribute('variant')).to.equal('warning');
    expect(
      rows[1].querySelector('.expiry-chip')!.getAttribute('variant')
    ).to.equal('neutral');
  });

  it('reads "expired" once the deadline passes under an open page', async () => {
    // The loader drops approvals that are already past their deadline, so
    // this state is reached by a page left open across the deadline: the row
    // must then say "expired", never "expires expired".
    approvalsResponse = [
      {
        id: 'stale',
        tool_name: 'stale_tool',
        status: 'pending',
        requested_at: new Date(Date.now() - 3600_000).toISOString(),
        expires_at: new Date(Date.now() + 300).toISOString(),
      },
    ];
    const el = await mount();
    expect(
      el
        .shadowRoot!.querySelector('#approvals .expiry-chip')!
        .textContent!.replace(/\s+/g, ' ')
        .trim()
    ).to.contain('expires');

    await new Promise((resolve) => setTimeout(resolve, 400));
    el.requestUpdate();
    await el.updateComplete;

    expect(
      el
        .shadowRoot!.querySelector('#approvals .expiry-chip')!
        .textContent!.replace(/\s+/g, ' ')
        .trim()
    ).to.equal('expired');
  });

  it('shows one row per flow with the failure count', async () => {
    const start = (daysAgo: number) =>
      new Date(Date.now() - daysAgo * 24 * 3600_000).toISOString();
    executionsResponse = [
      {
        id: 'execution-1',
        flow_id: 'flow-1',
        flow_name: 'Pull Request Reviewer',
        status: 'FAILED',
        start_time: start(2),
        end_time: new Date(
          Date.now() - 2 * 24 * 3600_000 + 31_000
        ).toISOString(),
      },
      {
        id: 'execution-2',
        flow_id: 'flow-1',
        flow_name: 'Pull Request Reviewer',
        status: 'FAILED',
        start_time: start(3),
      },
    ];
    const el = await mount();

    const rows = el.shadowRoot!.querySelectorAll('#flows .attention-row');
    expect(rows).to.have.length(1);
    expect(rows[0].textContent).to.contain('2 failed runs in 3d');
    expect(
      el.shadowRoot!.querySelector('#flows sl-button')!.getAttribute('href')
    ).to.equal('/console/flows/executions?flow_id=flow-1&status=FAILED');
    const flowsChip = Array.from(el.shadowRoot!.querySelectorAll('.chip')).find(
      (chip) => chip.textContent!.includes('flow')
    )!;
    expect(flowsChip.textContent!.trim()).to.equal('1 flow');
  });

  it('shows a policy notice card with the redacted excerpt', async () => {
    policyNoticesResponse = [
      {
        rule_id: 'notify-codename',
        rule_description: 'Mentions of the codename',
        target: 'model.request',
        count: 2,
        last_hit_id: 'hit-2',
        last_hit_at: new Date(Date.now() - 60_000).toISOString(),
        last_excerpt: 'the project-x plan uses [REDACTED]',
        last_username: 'alex',
        last_user_id: 'user-1',
      },
    ];
    const el = await mount();

    const section = el.shadowRoot!.querySelector('#policy-notices')!;
    expect(section, 'rule notices section').to.exist;
    const rows = section.querySelectorAll('.attention-row');
    expect(rows).to.have.length(1);
    expect(rows[0].textContent).to.contain('Mentions of the codename');
    const evidence = section.querySelector('.row-evidence')!;
    expect(
      evidence.querySelector('.policy-notice-excerpt')!.textContent!.trim()
    ).to.equal('the project-x plan uses [REDACTED]');
    expect(evidence.textContent).to.contain('by alex');
    expect(evidence.querySelector('sl-button')!.getAttribute('href')).to.equal(
      '/console/policies'
    );
  });

  it('shows a chip per kind that has items, and none saying zero (U-05)', async () => {
    const el = await mount();
    const chips = Array.from(
      el.shadowRoot!.querySelectorAll('.chip-strip .chip')
    ).map((chip) => chip.textContent!.trim());
    expect(chips).to.eql(['1 approval', '1 flow', '1 budget']);
  });

  it('opens the limits dialog from a budget row', async () => {
    const el = await mount();
    const configure = Array.from(
      el.shadowRoot!.querySelectorAll('#budgets sl-button')
    ).find((button) => button.textContent!.includes('Configure limits'))!;
    expect(configure).to.exist;

    (configure as HTMLElement).click();
    await el.updateComplete;

    expect(
      el.shadowRoot!.querySelector('budget-limits-dialog')!.hasAttribute('open')
    ).to.be.true;
  });

  describe('spend outliers', () => {
    const spendFinding = (overrides: Record<string, unknown> = {}) => ({
      id: 'finding-1',
      item_id: 'spend:daily_spend:user-7',
      fingerprint: 'daily_spend|user-7|2026-09-01',
      rule: 'daily_spend',
      rule_label: 'Daily spend spike',
      user_id: 'user-7',
      user_name: 'dev-seven',
      runtime_session_id: null,
      session_title: null,
      day: '2026-09-01',
      detected_at: new Date().toISOString(),
      details: {
        spend_usd: 45,
        median_usd: 10,
        multiple: 4.5,
        threshold_multiple: 3,
        imported_usd: 15,
        imported_sources: ['copilot'],
      },
      summary: '',
      ...overrides,
    });

    it('lists a finding in its own section with the numbers behind it', async () => {
      spendOutliersResponse = [spendFinding()];
      const el = await mount();

      const section = el.shadowRoot!.querySelector('#spend-outliers')!;
      expect(section).to.exist;
      const sectionText = section.textContent!.replace(/\s+/g, ' ');
      expect(sectionText).to.contain('dev-seven · Daily spend spike');
      expect(sectionText).to.contain('28-day median');
      expect(sectionText).to.contain('not metered by the gateway');
    });

    it('offers the dismiss menu on a spend card', async () => {
      permissions = ['view_cost', 'manage_agents'];
      spendOutliersResponse = [spendFinding()];
      const el = await mount();

      expect(el.shadowRoot!.querySelector('#spend-outliers .dismiss-dropdown'))
        .to.exist;
    });

    it('opens the alert settings from the header for a budget manager', async () => {
      permissions = ['view_cost', 'manage_budgets'];
      const el = await mount();

      const button = el.shadowRoot!.querySelector(
        '.spend-settings-button'
      ) as HTMLElement;
      expect(button).to.exist;
      button.click();
      await el.updateComplete;

      expect(
        el
          .shadowRoot!.querySelector('spend-outlier-settings-dialog')!
          .hasAttribute('open')
      ).to.be.true;
    });

    it('opens the alert settings from the #spend-outliers link', async () => {
      permissions = ['view_cost', 'manage_budgets'];
      window.location.hash = '#spend-outliers';
      try {
        const el = await mount();
        await el.updateComplete;
        await el.updateComplete;
        expect(
          el
            .shadowRoot!.querySelector('spend-outlier-settings-dialog')!
            .hasAttribute('open')
        ).to.be.true;
      } finally {
        window.location.hash = '';
      }
    });

    it('does not open the alert settings from the link without manage_budgets', async () => {
      permissions = ['view_cost'];
      window.location.hash = '#spend-outliers';
      try {
        const el = await mount();
        await el.updateComplete;
        expect(
          el
            .shadowRoot!.querySelector('spend-outlier-settings-dialog')
            ?.hasAttribute('open') ?? false
        ).to.be.false;
      } finally {
        window.location.hash = '';
      }
    });

    it('hides the alert settings from a member without manage_budgets', async () => {
      permissions = ['view_cost'];
      spendOutliersResponse = [spendFinding()];
      const el = await mount();

      expect(el.shadowRoot!.querySelector('.spend-settings-button')).to.not
        .exist;
      expect(text(el)).to.not.contain('Alert settings');
    });
  });

  it('drops a section when its request fails and keeps the rest', async () => {
    rejectPolicies = true;
    const el = await mount();

    expect(el.shadowRoot!.querySelector('#budgets')).to.not.exist;
    expect(el.shadowRoot!.querySelector('#approvals')).to.exist;
  });

  it('expands a flow row onto the runs behind the count', async () => {
    executionsResponse = [
      {
        id: 'execution-1',
        flow_id: 'flow-1',
        flow_name: 'Refund Assistant',
        status: 'FAILED',
        start_time: new Date(Date.now() - 3_600_000).toISOString(),
        end_time: new Date(Date.now() - 3_500_000).toISOString(),
        error_message: 'Failed to start agent Job: (409) Conflict\n  at x.py',
      },
      {
        id: 'execution-2',
        flow_id: 'flow-1',
        flow_name: 'Refund Assistant',
        status: 'FAILED',
        start_time: new Date(Date.now() - 7_200_000).toISOString(),
        error_message: 'Failed to start agent Job: (409) Conflict',
      },
    ];
    const el = await mount();

    // One row in the section: open on arrival, no click needed.
    const row = el.shadowRoot!.querySelector('#flows .attention-row')!;
    expect(
      row.querySelector('.row-toggle')!.getAttribute('aria-expanded')
    ).to.equal('true');
    const evidence = row.querySelector('.row-evidence')!;
    expect(evidence.textContent).to.contain('Most common:');
    expect(evidence.textContent).to.contain('(2 of 2)');
    const runLinks = Array.from(evidence.querySelectorAll('a')).map((link) =>
      link.getAttribute('href')
    );
    expect(runLinks).to.contain('/console/flows/executions/execution-1');
    expect(runLinks).to.contain('/console/flows/executions/execution-2');

    (row.querySelector('.row-toggle') as HTMLElement).click();
    await el.updateComplete;
    expect(row.querySelector('.row-evidence')).to.not.exist;
  });

  it('says what each failed run was about, linked to it (wave 4)', async () => {
    executionsResponse = [
      {
        id: 'execution-1',
        flow_id: 'flow-1',
        flow_name: 'PR Reviewer',
        status: 'FAILED',
        start_time: new Date(Date.now() - 3_600_000).toISOString(),
        end_time: new Date(Date.now() - 3_500_000).toISOString(),
        error_message: 'Failed to start agent Job: (409) Conflict',
        trigger_subject: 'spacecode/preloop-ios !17 · Merge Request Updated',
        trigger_subject_url:
          'https://gitlab.com/spacecode/preloop-ios/-/merge_requests/17',
      },
      {
        id: 'execution-2',
        flow_id: 'flow-1',
        flow_name: 'PR Reviewer',
        status: 'FAILED',
        start_time: new Date(Date.now() - 7_200_000).toISOString(),
        error_message: 'Failed to start agent Job: (409) Conflict',
      },
    ];
    const el = await mount();

    const evidence = el.shadowRoot!.querySelector('#flows .row-evidence')!;
    const headers = Array.from(evidence.querySelectorAll('th')).map((th) =>
      (th.textContent || '').trim()
    );
    // Subject leads: two failures of one flow differ by what they ran on.
    expect(headers.slice(0, 3)).to.eql(['Subject', 'Started', 'Duration']);

    const rows = Array.from(evidence.querySelectorAll('tbody tr'));
    const first = rows[0].querySelector('.subject-cell')!;
    const link = first.querySelector('a')!;
    expect(link.textContent).to.contain('spacecode/preloop-ios !17');
    expect(link.getAttribute('href')).to.equal(
      'https://gitlab.com/spacecode/preloop-ios/-/merge_requests/17'
    );
    expect(link.getAttribute('target')).to.equal('_blank');

    // A run with no derivable subject still gets a handle, in meta register.
    const second = rows[1].querySelector('.subject-cell')!;
    expect(second.textContent!.trim()).to.equal('executio');
    expect(
      second
        .querySelector('.execution-subject')!
        .classList.contains('is-fallback')
    ).to.be.true;
  });

  it('shows a Category column when the server categorises failures', async () => {
    executionsResponse = [
      {
        id: 'execution-1',
        flow_id: 'flow-1',
        flow_name: 'PR Reviewer',
        status: 'FAILED',
        start_time: new Date(Date.now() - 3_600_000).toISOString(),
        end_time: new Date(Date.now() - 3_500_000).toISOString(),
        error_message: 'Read timed out',
        failure_category: 'model_transient',
      },
      {
        id: 'execution-2',
        flow_id: 'flow-1',
        flow_name: 'PR Reviewer',
        status: 'FAILED',
        start_time: new Date(Date.now() - 7_200_000).toISOString(),
        failure_category: 'no_confirmation',
      },
    ];
    const el = await mount();

    const row = el.shadowRoot!.querySelector('#flows .attention-row')!;
    // The count says what it is made of before the table is read at all.
    expect(row.querySelector('.row-detail')!.textContent).to.contain(
      '2 failed: 1 model transient, 1 no confirmation'
    );

    const evidence = row.querySelector('.row-evidence')!;
    const headers = Array.from(evidence.querySelectorAll('th')).map((th) =>
      (th.textContent || '').trim()
    );
    expect(headers).to.contain('Category');

    const chips = Array.from(
      evidence.querySelectorAll('.category-cell sl-badge')
    );
    expect(chips.map((chip) => chip.textContent!.trim())).to.eql([
      'Model transient',
      'No confirmation',
    ]);
    // The soft chip recipe, never a second red object beside the pill.
    expect(chips[0].getAttribute('variant')).to.equal('neutral');
    expect(chips[0].classList.contains('solid')).to.be.false;
    expect(
      chips[0].closest('sl-tooltip')!.getAttribute('content')
    ).to.have.length.greaterThan(0);
  });

  it('drops the Category column on a server that does not categorise', async () => {
    const el = await mount();

    const evidence = el.shadowRoot!.querySelector('#flows .row-evidence')!;
    const headers = Array.from(evidence.querySelectorAll('th')).map((th) =>
      (th.textContent || '').trim()
    );
    expect(headers).to.not.contain('Category');
    expect(evidence.querySelector('.category-cell')).to.not.exist;
  });

  it('dismisses a row with a reason and lists it under Dismissed', async () => {
    const el = await mount();

    const dropdown = el.shadowRoot!.querySelector(
      '#flows .dismiss-dropdown'
    ) as HTMLElement;
    expect(dropdown).to.exist;
    const menu = dropdown.querySelector('sl-menu')!;
    menu.dispatchEvent(
      new CustomEvent('sl-select', {
        detail: { item: { value: 'expected' } },
      })
    );
    await waitUntil(
      () => dismissalWrites.length > 0,
      'the dismissal was never written'
    );
    await waitUntil(
      () => !el.shadowRoot!.querySelector('#flows'),
      'the dismissed flow row stayed on the page'
    );

    expect(dismissalWrites[0].method).to.equal('PUT');
    expect(dismissalWrites[0].url).to.contain('flow%3Aflow-1');
    expect(dismissalWrites[0].body.reason).to.equal('expected');
    expect(dismissalWrites[0].body.fingerprint).to.equal('run:execution-1');

    const dismissed = el.shadowRoot!.querySelector('#dismissed')!;
    expect(dismissed.textContent).to.contain('Dismissed (1)');

    // Collapsed by default; the detail only appears once it is opened.
    expect(dismissed.querySelector('.dismissed-row')).to.not.exist;
    (dismissed.querySelector('.dismissed-toggle') as HTMLElement).click();
    await el.updateComplete;
    const row = dismissed.querySelector('.dismissed-row')!;
    expect(row.textContent).to.contain('Expected');
    expect(row.textContent).to.contain('tester');

    const restore = Array.from(row.querySelectorAll('sl-button')).find(
      (button) => button.textContent!.includes('Restore')
    )!;
    (restore as HTMLElement).click();
    await waitUntil(
      () => Boolean(el.shadowRoot!.querySelector('#flows')),
      'the restored flow row never came back'
    );
    expect(dismissalWrites[1].method).to.equal('DELETE');
  });

  it('sends a snooze with the number of days the menu promises', async () => {
    const el = await mount();
    const menu = el.shadowRoot!.querySelector(
      '#flows .dismiss-dropdown sl-menu'
    )!;
    menu.dispatchEvent(
      new CustomEvent('sl-select', { detail: { item: { value: 'snoozed' } } })
    );
    await waitUntil(() => dismissalWrites.length > 0, 'nothing was written');

    expect(dismissalWrites[0].body).to.deep.equal({
      fingerprint: 'run:execution-1',
      reason: 'snoozed',
      snooze_days: 7,
    });
  });

  // Staging runs a build without the endpoint: the inbox still works, it just
  // cannot hide anything.
  it('hides every dismiss control when the endpoint is missing', async () => {
    dismissalsSupported = false;
    const el = await mount();

    expect(el.shadowRoot!.querySelector('.dismiss-dropdown')).to.not.exist;
    expect(el.shadowRoot!.querySelector('#dismissed')).to.not.exist;
    expect(el.shadowRoot!.querySelector('#flows')).to.exist;
  });

  describe('approvals link', () => {
    const link = (el: Element) =>
      el.shadowRoot!.querySelector<HTMLAnchorElement>('a.approvals-link');
    afterEach(() => resetConsolePreferencesForTest());

    it('links to the approvals list in the new frame', async () => {
      setNewConsoleForTest(true);
      permissions = ['view_flows', 'view_approvals'];
      const el = await mount();
      expect(
        el.shadowRoot!.querySelectorAll('a[href="/console/inbox/approvals"]')
      ).to.have.length(1);
      expect(link(el)?.getAttribute('href')).to.equal(
        '/console/inbox/approvals'
      );
    });

    it('omits it without view_approvals', async () => {
      setNewConsoleForTest(true);
      permissions = ['view_flows'];
      expect(link(await mount())).to.equal(null);
    });

    it("leaves today's frame unchanged", async () => {
      setNewConsoleForTest(false);
      permissions = ['view_flows', 'view_approvals'];
      expect(link(await mount())).to.equal(null);
    });
  });

  // Every member can read the inbox, but only `manage_agents` may write a
  // dismissal, so a member without it gets no button rather than a 403.
  it('hides the dismiss controls from a member without manage_agents', async () => {
    permissions = ['view_agents', 'view_flows'];
    dismissalsResponse = [
      {
        id: 'dismissal-1',
        item_id: 'flow:flow-1',
        fingerprint: 'run:execution-1',
        reason: 'expected',
        snooze_until: null,
        dismissed_by_user_id: 'user-2',
        dismissed_by_username: 'owner',
        created_at: new Date().toISOString(),
      },
    ];
    const el = await mount();

    expect(el.shadowRoot!.querySelector('.dismiss-dropdown')).to.not.exist;
    // The dismissed list is still readable, it just cannot be undone here.
    const dismissed = el.shadowRoot!.querySelector('#dismissed')!;
    expect(dismissed).to.exist;
    (dismissed.querySelector('.dismissed-toggle') as HTMLElement).click();
    await el.updateComplete;
    const restore = Array.from(dismissed.querySelectorAll('sl-button')).find(
      (button) => button.textContent!.includes('Restore')
    );
    expect(restore).to.be.undefined;
  });

  it('shows the dismiss controls to a member with manage_agents', async () => {
    permissions = ['view_flows', 'manage_agents'];
    const el = await mount();

    expect(el.shadowRoot!.querySelector('#flows .dismiss-dropdown')).to.exist;
  });

  it('never offers to dismiss an approval', async () => {
    const el = await mount();
    expect(el.shadowRoot!.querySelector('#approvals .dismiss-dropdown')).to.not
      .exist;
    expect(el.shadowRoot!.querySelector('#flows .dismiss-dropdown')).to.exist;
  });

  it('opens and highlights the row named in the hash', async () => {
    window.location.hash = '#item-flow%3Aflow-1';
    const el = await mount();
    await el.updateComplete;

    const row = el.shadowRoot!.querySelector(
      '[data-item-id="flow:flow-1"]'
    ) as HTMLElement;
    expect(row).to.exist;
    expect(row.classList.contains('highlighted')).to.be.true;
    expect(
      row.querySelector('.row-toggle')!.getAttribute('aria-expanded')
    ).to.equal('true');
    window.location.hash = '';
  });

  // A custom agent is not something the CLI can find on a machine, so the
  // row offers the two things its owner can actually do.
  it('offers Remove instead of an onboard command for a custom agent', async () => {
    permissions = ['view_flows', 'manage_agents'];
    agentsResponse = [
      {
        id: 'agent-7',
        display_name: 'Researcher',
        agent_kind: 'custom',
        lifecycle_state: 'active',
        onboarding_state: 'incomplete',
        live_validation_status: 'passed',
        total_requests: 0,
        last_seen_at: new Date(Date.now() - 3_600_000).toISOString(),
      },
    ];
    const el = await mount();

    const agents = el.shadowRoot!.querySelector('#agents')!;
    expect(agents.textContent).to.contain('Custom agents are started by you.');
    expect(agents.querySelector('.evidence-command')).to.not.exist;

    const remove = agents.querySelector(
      '[data-testid="remove-agent"]'
    ) as HTMLElement;
    expect(remove).to.exist;
    remove.click();
    await aTimeout(0);

    const dialog = document.body.querySelector('confirm-dialog')!;
    await (dialog as any).updateComplete;
    const confirm = Array.from(
      dialog.shadowRoot!.querySelectorAll('sl-button')
    ).find((button) => button.textContent!.trim() === 'Remove agent')!;
    (confirm as HTMLElement).click();
    await waitUntil(() => agentDeletes.length > 0, 'agent removal requested');

    expect(agentDeletes[0]).to.equal(
      '/api/v1/agents/agent-7?detach_subscriptions=true'
    );
    resetConfirmDialogForTests();
  });

  it('keeps the onboard command for a CLI agent', async () => {
    permissions = ['view_flows', 'manage_agents'];
    agentsResponse = [
      {
        id: 'agent-8',
        display_name: 'Claude Code',
        agent_kind: 'claude_code',
        lifecycle_state: 'active',
        onboarding_state: 'incomplete',
        live_validation_status: 'passed',
        total_requests: 0,
        last_seen_at: new Date(Date.now() - 3_600_000).toISOString(),
      },
    ];
    const el = await mount();

    const agents = el.shadowRoot!.querySelector('#agents')!;
    expect(agents.textContent).to.contain('preloop agents onboard');
    expect(agents.querySelector('[data-testid="remove-agent"]')).to.not.exist;
  });

  for (const decision of ['apply', 'decline']) {
    it(`shows a pending policy diff until the reviewer chooses ${decision}`, async () => {
      permissions = ['manage_policies'];
      approvalsResponse = [];
      executionsResponse = [];
      policiesResponse = [];
      const url = '/api/v1/policies/proposals';
      const review = {
        id: 'change-1',
        kind: 'policy_change',
        status: 'pending',
        summary: { added: 0, changed: 1, removed: 0, loosens: true },
        proposer: { user_id: 'member' },
        expires_at: new Date(Date.now() + 3600000).toISOString(),
        checks: { schema: 'passed', examples: [], warnings: [] },
        simulation: { days: 7, compared: 1, changed: 1, sampled: 1 },
        diff: {
          changes: [{ path: 'example', old_value: 'deny', new_value: 'allow' }],
        },
      };
      const list = fetchStub.withArgs(url + '?offset=0&decidable=true');
      list.onFirstCall().resolves(json([review]));
      let release!: (response: Response) => void;
      list
        .onSecondCall()
        .returns(new Promise<Response>((resolve) => (release = resolve)));
      list.callsFake(async () => json([]));
      const post = fetchStub
        .withArgs(url + '/change-1/' + decision)
        .resolves(json({}));
      if (decision === 'apply')
        window.location.hash = '#item-approval:policy:change-1';
      const el = await mount();
      const root = el.shadowRoot!;
      expect(text(el)).not.to.contain('Nothing needs you right now.');
      const card = root.querySelector(
        '[data-lane="decisions"] policy-proposals'
      );
      expect(card).to.exist;
      const diff = card!.shadowRoot!;
      if (decision === 'decline') diff.querySelector('summary')!.click();
      await waitUntil(() => diff.querySelector('details')!.open);
      expect(diff.textContent).to.contain('deny');
      expect(diff.textContent).to.contain('allow');
      expect(root.querySelector('.row-approve')).not.to.exist;
      const variant = decision === 'apply' ? 'primary' : 'danger';
      // The refresh started before confirmation and still contains this item.
      const stale = el['fetchAll']();
      await waitUntil(() => list.calledTwice);
      diff
        .querySelector<HTMLElement>(`sl-button[variant="${variant}"]`)!
        .click();
      await answerConfirmDialog(
        true,
        decision === 'decline' ? 'Please revise' : undefined
      );
      await waitUntil(() => text(el).includes('Nothing needs you right now.'));
      expect(readAttentionSummary()?.total).to.equal(0);
      release(json([review]));
      await stale;
      await el.updateComplete;
      expect(root.querySelector('policy-proposals')).to.be.null;
      expect(readAttentionSummary()?.total).to.equal(0);
      expect(post.calledOnce).to.equal(true);
      expect(post.firstCall.args[1].method).to.equal('POST');
    });
  }

  it('does not request policy diffs for readers', async () => {
    permissions = ['view_policies'];
    await mount();
    expect(fetchStub.calledWithMatch('/api/v1/policies/proposals')).to.be.false;
  });

  it('shows an all-clear card when nothing needs attention', async () => {
    approvalsResponse = [];
    executionsResponse = [];
    policiesResponse = [];

    const el = await mount();
    expect(text(el)).to.contain('Nothing needs you right now.');
    expect(el.shadowRoot!.querySelector('sl-card[id]')).to.not.exist;
  });

  const zeroPricedRow = '[data-item-id="pricing:zero-priced"]';

  async function mountZeroPriced(grants: string[]): Promise<AttentionView> {
    permissions = grants;
    usageByModel = [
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
    ];
    const el = await mount();
    await waitUntil(
      () => el.shadowRoot!.querySelector('.updated-at'),
      'initial attention reads finished'
    );
    return el;
  }

  it('hides zero-priced models from managers without cost access', async () => {
    const el = await mountZeroPriced(['manage_agents']);
    expect(el.shadowRoot!.querySelector(zeroPricedRow)).to.not.exist;
    expect(text(el)).not.to.contain(usageByModel[0].model_alias);
    expect(dismissalWrites).to.be.empty;
  });

  // Reading costs and dismissing the question require separate permissions.
  it('dismisses a zero-priced model in one click', async () => {
    const el = await mountZeroPriced(['view_cost', 'manage_agents']);
    const row = el.shadowRoot!.querySelector(zeroPricedRow) as HTMLElement;
    expect(row, 'zero-priced row').to.exist;
    expect(row.textContent!.replace(/\s+/g, ' ')).to.contain(
      '1 model with $0 requests'
    );
    expect(row.querySelector('.severity-dot')!.classList.contains('low')).to.be
      .true;
    expect(row.querySelector('sl-dropdown'), 'no dismiss menu').to.not.exist;

    const quick = row.querySelector(
      '[data-testid="quick-dismiss"]'
    ) as HTMLElement;
    expect(quick.textContent!.trim()).to.equal('Expected');
    quick.click();
    await waitUntil(() => dismissalWrites.length > 0, 'dismissal written');
    await waitUntil(
      () => el.shadowRoot!.querySelector('#dismissed'),
      'refreshed dismissals rendered'
    );

    expect(el.shadowRoot!.querySelector(zeroPricedRow)).to.not.exist;
    expect(dismissalWrites).to.have.length(1);
    expect(dismissalWrites[0].method).to.equal('PUT');
    expect(dismissalWrites[0].url).to.contain('pricing%3Azero-priced');
    expect(dismissalWrites[0].body.reason).to.equal('expected');
    expect(dismissalWrites[0].body.fingerprint).to.equal(
      `zero:${usageByModel[0].model_alias}`
    );
  });

  /**
   * #848: the marker is taken on the Models page (one control per row, where
   * the model's price lives), and the inbox honours it: a model somebody
   * declared unpriced by design is not counted, not listed, and does not come
   * back when it serves another unpriced request.
   */
  describe('models marked unpriced-by-design', () => {
    const unpricedModel = (alias: string, provider: string, requests = 12) => ({
      ai_model_id: `model-${alias}`,
      model_alias: alias,
      provider_name: provider,
      request_count: requests,
      token_usage: {
        prompt_tokens: 4,
        completion_tokens: 4,
        total_tokens: 40,
      },
      estimated_cost: 0,
      unpriced_request_count: requests,
      zero_priced_request_count: 0,
      last_request_at: new Date(Date.now() - 60_000).toISOString(),
    });

    const marker = (alias: string) => ({
      id: `dismissal-${alias}`,
      item_id: `model-unpriced:${alias}`,
      fingerprint: `unpriced:${alias}`,
      reason: 'expected',
      snooze_until: null,
      dismissed_by_user_id: 'user-1',
      dismissed_by_username: 'tester',
      created_at: new Date(Date.now() - 86_400_000).toISOString(),
    });

    beforeEach(() => {
      usageByModel = [
        unpricedModel('openrouter/stealth/ox-alpha', 'openrouter', 30),
        unpricedModel('local/qwen-3-coder', 'ollama', 12),
      ];
    });

    it('counts and lists only the models nobody has marked', async () => {
      dismissalsResponse = [marker('local/qwen-3-coder')];

      const el = await mount();

      const row = el.shadowRoot!.querySelector(
        '[data-item-id="pricing:catalog"]'
      ) as HTMLElement;
      expect(row, 'pricing row').to.exist;
      const text = row.textContent!.replace(/\s+/g, ' ');
      expect(text).to.contain('1 model without a price');
      expect(text).to.contain('openrouter/stealth/ox-alpha');
      expect(text).to.not.contain('local/qwen-3-coder');
      // The row says what ends the question for good.
      expect(text).to.contain('Apply to past usage');
    });

    it('emits no pricing row once every unpriced model is marked', async () => {
      dismissalsResponse = [
        marker('local/qwen-3-coder'),
        marker('openrouter/stealth/ox-alpha'),
      ];

      const el = await mount();

      expect(el.shadowRoot!.querySelector('[data-item-id="pricing:catalog"]'))
        .to.not.exist;
    });

    // The failure marker for the same alias is a different claim.
    it('keeps both models listed under a failure marker', async () => {
      dismissalsResponse = [
        {
          ...marker('local/qwen-3-coder'),
          item_id: 'model:local/qwen-3-coder',
          fingerprint: 'last:2026-09-14T09:00:00Z',
          reason: 'fixed',
        },
      ];

      const el = await mount();

      const row = el.shadowRoot!.querySelector(
        '[data-item-id="pricing:catalog"]'
      ) as HTMLElement;
      expect(row.textContent!.replace(/\s+/g, ' ')).to.contain(
        '2 models without a price'
      );
    });
  });

  it('drops the log prefix from the error it shows and groups by', async () => {
    // Runners hand the executor a logfmt line: nine of twelve runs in the
    // round-4 review showed nothing but "timestamp=2026-09-03T19:32:45.726Z".
    executionsResponse = [
      {
        id: 'execution-1',
        flow_id: 'flow-1',
        flow_name: 'PR Reviewer',
        status: 'FAILED',
        start_time: new Date(Date.now() - 3_600_000).toISOString(),
        error_message:
          'timestamp=2026-09-03T19:32:45.726Z level=error Failed to start agent Job: (409) Conflict',
      },
      {
        id: 'execution-2',
        flow_id: 'flow-1',
        flow_name: 'PR Reviewer',
        status: 'FAILED',
        start_time: new Date(Date.now() - 7_200_000).toISOString(),
        error_message:
          'timestamp=2026-09-03T18:02:11.100Z level=ERROR\nFailed to start agent Job: (409) Conflict\n  at x.py',
      },
    ];
    const el = await mount();

    const evidence = el.shadowRoot!.querySelector('#flows .row-evidence')!;
    const errorCells = Array.from(
      evidence.querySelectorAll('td.error-cell')
    ).map((cell) => cell.textContent!.trim());
    expect(errorCells).to.eql([
      'Failed to start agent Job: (409) Conflict',
      'Failed to start agent Job: (409) Conflict',
    ]);
    // The raw line stays in the title: the console is still the record.
    expect(
      evidence.querySelector('td.error-cell')!.getAttribute('title')
    ).to.contain('timestamp=');

    // Both runs now group as one cause instead of two timestamps.
    const common = evidence.querySelector('.evidence-line')!.textContent!;
    expect(common.replace(/\s+/g, ' ')).to.contain(
      'Most common: Failed to start agent Job: (409) Conflict (2 of 2)'
    );
    expect(common).to.not.contain('timestamp=');
    expect(common).to.not.contain('level=');
  });

  it('keeps the category chip clear of Open run at 390px', async () => {
    executionsResponse = [
      {
        id: 'execution-1',
        flow_id: 'flow-1',
        flow_name: 'PR Reviewer',
        status: 'FAILED',
        start_time: new Date(Date.now() - 3_600_000).toISOString(),
        end_time: new Date(Date.now() - 3_500_000).toISOString(),
        error_message: 'Read timed out',
        failure_category: 'model_transient',
      },
      {
        id: 'execution-2',
        flow_id: 'flow-1',
        flow_name: 'PR Reviewer',
        status: 'FAILED',
        start_time: new Date(Date.now() - 7_200_000).toISOString(),
        error_message: 'Read timed out',
        failure_category: 'model_transient',
      },
    ];
    const el = await mountOnPhone();
    const view = phoneFrame!.frameWindow;

    await waitUntil(
      () => el.shadowRoot!.querySelector('#flows .row-evidence'),
      'flow evidence rendered'
    );
    const evidence = el.shadowRoot!.querySelector('#flows .row-evidence')!;
    const started = evidence.querySelector('td.started-cell') as HTMLElement;
    expect(view.getComputedStyle(started).display).to.equal('none');

    const row = evidence.querySelector('tbody tr') as HTMLElement;
    const chip = row.querySelector('.category-cell sl-badge') as HTMLElement;
    const open = row.querySelector('.open-cell a') as HTMLElement;
    const chipBox = chip.getBoundingClientRect();
    const openBox = open.getBoundingClientRect();
    expect(chipBox.width, 'chip is rendered').to.be.greaterThan(0);
    expect(openBox.width, 'Open run is rendered').to.be.greaterThan(0);
    expect(Math.round(chipBox.right), 'chip clears Open run').to.be.at.most(
      Math.round(openBox.left)
    );
    expect(Math.round(openBox.right)).to.be.at.most(PHONE_WIDTH);
  });

  it('keeps the pricing evidence headers in their own columns at 390px', async () => {
    usageByModel = [
      {
        ai_model_id: 'model-2',
        model_alias: 'openrouter/z-ai/glm-4.6',
        provider_name: 'openrouter',
        request_count: 2100,
        token_usage: {
          prompt_tokens: 40,
          completion_tokens: 40,
          total_tokens: 95_592_073,
        },
        estimated_cost: 0,
        unpriced_request_count: 0,
        zero_priced_request_count: 2100,
        last_request_at: new Date(Date.now() - 60_000).toISOString(),
      },
    ];
    const el = await mountOnPhone();
    const view = phoneFrame!.frameWindow;

    await waitUntil(
      () => el.shadowRoot!.querySelector('.pricing-table'),
      'pricing evidence rendered'
    );
    const table = el.shadowRoot!.querySelector(
      '.pricing-table'
    ) as HTMLTableElement;
    expect(table, 'pricing evidence table').to.exist;

    expect(table.querySelector('th.tokens-cell')).to.not.exist;
    expect(table.querySelector('th.last-request-cell')).to.not.exist;
    expect(
      table.querySelector('th.requests-cell')?.textContent?.trim()
    ).to.equal('$0 requests');

    // The provider rides under the alias instead of in a column of its own.
    expect(
      view.getComputedStyle(
        table.querySelector('th.provider-cell') as HTMLElement
      ).display
    ).to.equal('none');
    const stacked = table.querySelector('.stacked-provider') as HTMLElement;
    expect(view.getComputedStyle(stacked).display).to.equal('block');
    expect(stacked.textContent!.trim()).to.equal('openrouter');

    const headers = Array.from(table.querySelectorAll('th')).filter(
      (th) => view.getComputedStyle(th).display !== 'none'
    );
    for (let index = 1; index < headers.length; index += 1) {
      const previous = headers[index - 1].getBoundingClientRect();
      const current = headers[index].getBoundingClientRect();
      expect(
        Math.round(previous.right),
        `${headers[index - 1].textContent!.trim()} overprints ${headers[
          index
        ].textContent!.trim()}`
      ).to.be.at.most(Math.round(current.left));
    }
    const last = headers[headers.length - 1].getBoundingClientRect();
    expect(Math.round(last.right)).to.be.at.most(PHONE_WIDTH);
  });

  describe('Needs you', () => {
    const humanItem = (
      id: string,
      overrides: Record<string, unknown> = {},
      args: Record<string, unknown> = {}
    ) => ({
      id,
      tool_name: 'ask_user',
      is_question: true,
      status: 'pending',
      requested_at: new Date(Date.now() - 5 * 60000).toISOString(),
      expires_at: null,
      item_kind: 'decide',
      urgency: 'today',
      effective_urgency: 'today',
      repo_key: 'github.com/example/app',
      tool_args: {
        question: `Question ${id}?`,
        options: ['Postgres', 'SQLite'],
        blocks: 'the schema migration',
        default_option: 'Postgres',
        continuation: { mode: 'resume', brief: 'Write the migration next.' },
        ...args,
      },
      ...overrides,
    });

    const lanes = (el: AttentionView) =>
      [...el.shadowRoot!.querySelectorAll('.needs-you-lane')].map((lane) =>
        lane.getAttribute('data-lane')
      );

    it('shows uncollected answers while analytics are still pending', async () => {
      let release!: () => void;
      pendingGatewaySummary = new Promise<void>((resolve) => {
        release = resolve;
      });
      answeredResponse = [
        humanItem('done', { status: 'approved', delivery_stale: true }),
        humanItem('hidden', { status: 'approved' }),
      ];
      dismissalsResponse = [
        {
          item_id: 'answered:hidden',
          fingerprint: 'resolved:',
          reason: 'expected',
        },
      ];
      declinedResponse = [humanItem('skipped', { status: 'declined' })];
      const el = await fixture<AttentionView>(
        html`<attention-view></attention-view>`
      );
      try {
        await waitUntil(() => lanes(el).includes('answered'));
        expect(
          el.shadowRoot!.querySelectorAll('.human-answered')
        ).to.have.length(2);
        expect(el.shadowRoot!.querySelector('sl-spinner')).to.exist;
        expect(el.shadowRoot!.querySelector('.chip-strip')).not.to.exist;
        expect(el.shadowRoot!.querySelector('.answered-dismiss')).not.to.exist;
      } finally {
        release();
      }
      await (el as any).refreshInFlight;
      await el.updateComplete;
      expect(el.shadowRoot!.querySelector('.answered-dismiss')).to.exist;
    });

    it('draws the lanes under one "Needs you" heading with its count', async () => {
      approvalsResponse = [
        ...approvalsResponse,
        humanItem('d-1'),
        humanItem('a-1', { item_kind: 'act' }, { options: [] }),
        humanItem('p-1', { item_kind: 'provide' }, { options: [] }),
      ];
      answeredResponse = [
        humanItem('done-1', {
          status: 'approved',
          resolved_at: new Date().toISOString(),
          approver_comment: 'SQLite',
          answered_via: 'terminal',
          picked_up_at: null,
        }),
      ];
      const el = await mount();
      const card = el.shadowRoot!.querySelector('#approvals')!;
      expect(card.querySelector('.section-title')!.textContent).to.contain(
        'Needs you'
      );
      expect(
        card.querySelector('.section-title sl-badge')!.textContent!.trim()
      ).to.equal('4');
      // A count on a heading stays solid; a pill without .solid is a tint.
      expect(
        card
          .querySelector('.section-title sl-badge')!
          .classList.contains('solid')
      ).to.be.true;
      expect(lanes(el)).to.eql(['waiting', 'decisions', 'todo', 'answered']);

      // The legacy approval keeps its one-tap actions.
      const waiting = card.querySelector('[data-lane="waiting"]')!;
      expect(waiting.querySelector('.row-approve')).to.exist;
      expect(waiting.textContent).to.contain('refund_order');

      const decision = card.querySelector('[data-lane="decisions"]')!;
      expect(decision.textContent).to.contain('Blocks: the schema migration');
      expect(decision.textContent).to.contain('Repo: github.com/example/app');
      expect(
        [...decision.querySelectorAll('.human-option')].map((b) =>
          b.textContent!.replace(/\s+/g, ' ').trim()
        )
      ).to.eql(['Postgres suggested', 'SQLite']);
      // The suggestion is part of its option; the options row holds only
      // options, and the apply date sits in the meta line.
      const options = decision.querySelector('.human-options')!;
      expect(
        [...options.children].every((child) =>
          child.classList.contains('human-option')
        )
      ).to.equal(true);
      expect(decision.querySelector('.human-option .suggested-label')).to.exist;
      // Human items are amber; only the legacy approval keeps its red dot.
      expect(decision.querySelector('.severity-dot.warning')).to.exist;
      expect(decision.querySelector('.severity-dot.critical')).to.equal(null);
      expect(waiting.querySelector('.severity-dot.critical')).to.exist;
      // The agent's plan is beside the question and labelled as the agent's.
      expect(decision.querySelector('.agent-brief')!.textContent).to.contain(
        'written by the agent'
      );
      expect(decision.querySelector('.agent-brief')!.textContent).to.contain(
        'Write the migration next.'
      );

      const todo = card.querySelector('[data-lane="todo"]')!;
      expect(todo.querySelector('.human-done')).to.exist;
      expect(todo.querySelector('.human-skip')).to.exist;
      expect(todo.querySelector('.human-answer-input')).to.exist;

      const answered = card.querySelector('[data-lane="answered"]')!;
      expect(answered.textContent).to.contain('SQLite');
      expect(answered.textContent).to.contain(
        'answered in terminal, unverified'
      );
    });

    it('draws nothing when no one needs you', async () => {
      approvalsResponse = [];
      const el = await mount();
      expect(el.shadowRoot!.querySelector('.needs-you')).to.equal(null);
    });

    it('shows five rows per lane and how many more there are', async () => {
      approvalsResponse = Array.from({ length: 7 }, (_, index) =>
        humanItem(`d-${index}`)
      );
      const el = await mount();
      const lane = el.shadowRoot!.querySelector('[data-lane="decisions"]')!;
      expect(lane.querySelectorAll('.attention-row')).to.have.length(5);
      expect(lane.querySelector('.lane-more')!.textContent).to.contain(
        '+2 more'
      );
    });

    it('answers a decision with the option picked', async () => {
      approvalsResponse = [humanItem('d-1')];
      const el = await mount();
      const option = el.shadowRoot!.querySelector(
        '.human-option'
      ) as HTMLElement;
      approvalsResponse = [];
      option.click();
      await waitUntil(
        () =>
          fetchStub
            .getCalls()
            .some((call) =>
              String(call.args[0]).endsWith('/approval-requests/d-1/approve')
            ),
        'no approve call'
      );
      const call = fetchStub
        .getCalls()
        .find((entry) =>
          String(entry.args[0]).endsWith('/approval-requests/d-1/approve')
        )!;
      expect(JSON.parse(String(call.args[1].body)).selected_option).to.equal(
        'Postgres'
      );
    });

    it('shows the recorded answer when someone answered first', async () => {
      approvalsResponse = [humanItem('d-1')];
      approvalDecision = (url) => {
        if (url.endsWith('/approve')) {
          return new Response('{"detail":"Request already approved"}', {
            status: 400,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        return json(
          humanItem('d-1', {
            status: 'approved',
            approver_comment: 'SQLite',
            answered_via: 'slack',
          })
        );
      };
      const el = await mount();
      (el.shadowRoot!.querySelector('.human-option') as HTMLElement).click();
      await waitUntil(
        () => el.shadowRoot!.querySelector('.recorded-answer'),
        'no recorded answer'
      );
      const recorded = el.shadowRoot!.querySelector('.recorded-answer')!;
      expect(recorded.textContent).to.contain('SQLite');
      expect(recorded.textContent).to.contain('answered in slack');
      expect(el.shadowRoot!.querySelector('.human-option')).to.equal(null);
    });

    it('names the person who answered and offers Dismiss only when stale', async () => {
      permissions = ['manage_agents'];
      approvalsResponse = [];
      answeredResponse = [
        humanItem('n-1', {
          status: 'approved',
          resolved_at: '2026-09-01T10:00:00Z',
          approver_comment: 'Yes',
          answered_via: 'console',
          answered_by: 'Jane Doe',
          delivery_stale: false,
        }),
      ];
      const el = await mount();
      const row = el.shadowRoot!.querySelector('[data-lane="answered"]')!;
      expect(row.querySelector('.answer-provenance')!.textContent).to.equal(
        'Jane Doe'
      );
      expect(row.querySelector('.answered-dismiss')).to.equal(null);
    });

    it('moves a skipped to-do into the answered lane', async () => {
      approvalsResponse = [
        humanItem('a-1', { item_kind: 'act' }, { options: [] }),
      ];
      const el = await mount();
      approvalsResponse = [];
      declinedResponse = [
        humanItem(
          'a-1',
          {
            item_kind: 'act',
            status: 'declined',
            resolved_at: new Date().toISOString(),
            approver_comment: 'Skipped',
            answered_via: 'console',
            answered_by: 'Jane Doe',
          },
          { options: [] }
        ),
      ];
      (el.shadowRoot!.querySelector('.human-skip') as HTMLElement).click();
      await waitUntil(
        () => el.shadowRoot!.querySelector('[data-lane="answered"]'),
        'the skipped item did not reach the answered lane'
      );
      const lane = el.shadowRoot!.querySelector('[data-lane="answered"]')!;
      expect(lane.textContent).to.contain('Skipped');
      expect(lane.textContent).to.contain('Jane Doe');
    });

    it('keeps the recorded answer across a later refresh', async () => {
      approvalsResponse = [humanItem('d-1')];
      approvalDecision = (url) => {
        if (url.endsWith('/approve')) {
          return new Response('{"detail":"Request already approved"}', {
            status: 400,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        return json(
          humanItem('d-1', {
            status: 'approved',
            approver_comment: 'SQLite',
            answered_via: 'slack',
          })
        );
      };
      const el = await mount();
      approvalsResponse = [];
      (el.shadowRoot!.querySelector('.human-option') as HTMLElement).click();
      await waitUntil(
        () => el.shadowRoot!.querySelector('.recorded-answer'),
        'no recorded answer'
      );
      await (el as any).fetchAll();
      await el.updateComplete;
      expect(
        el.shadowRoot!.querySelector('.recorded-answer'),
        'the recorded answer stayed after the refresh'
      ).to.exist;
      expect(
        el.shadowRoot!.querySelector('.recorded-answer')!.textContent
      ).to.contain('SQLite');
    });

    it('lets a stale answered row be dismissed', async () => {
      permissions = ['manage_agents'];
      approvalsResponse = [];
      answeredResponse = [
        humanItem('s-1', {
          status: 'approved',
          resolved_at: '2026-09-01T10:00:00Z',
          approver_comment: 'Yes',
          answered_via: 'console',
          delivery_stale: true,
        }),
      ];
      const el = await mount();
      const dismiss = el.shadowRoot!.querySelector(
        '.answered-dismiss'
      ) as HTMLElement;
      expect(dismiss, 'a Dismiss on the stale row').to.exist;
      dismiss.click();
      await waitUntil(
        () => !el.shadowRoot!.querySelector('[data-lane="answered"]'),
        'the dismissed row stayed'
      );
      expect(dismissalWrites[0].url).to.contain('answered%3As-1');
      expect(dismissalWrites[0].body.fingerprint).to.equal(
        'resolved:2026-09-01T10:00:00Z'
      );
    });
  });
});
