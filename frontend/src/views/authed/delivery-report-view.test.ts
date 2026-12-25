import { row, detail } from './test-delivery-report';
import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { setViewport } from '@web/test-runner-commands';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';

import './delivery-report-view';
import './delivery-reports-view';
import { ACTIONS_UNAVAILABLE, anchorId } from './delivery-report-view';
import { visibleDeliveryReport } from './execution-cost';
import type { DeliveryReportView } from './delivery-report-view';
import type { DeliveryReportsView } from './delivery-reports-view';
import type {
  DeliveryReportDetail,
  DeliveryReportRow,
} from '../../delivery-reports-api';
import {
  denominators,
  periodLabel,
  verdictChip,
  verdictCounts,
} from '../../utils/delivery-report';

function json(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function stubReader(fetchStub: sinon.SinonStub): void {
  fetchStub
    .withArgs('/api/v1/auth/users/me')
    .callsFake(async () =>
      json({ id: 'member', account_id: 'account', permissions: null })
    );
}

describe('delivery report presentation rules', () => {
  it('never paints unverified red: it is a warning tint called an evidence gap', () => {
    const chip = verdictChip('unverified');
    expect(chip.variant).to.equal('warning');
    expect(chip.title).to.match(/evidence gap/i);
    for (const v of ['covered', 'partial', 'unverified', 'no_criteria', 'x']) {
      expect(verdictChip(v).variant).to.not.equal('danger');
    }
    expect(verdictChip('covered').variant).to.equal('success');
    expect(verdictChip('partial').variant).to.equal('warning');
    expect(verdictChip('no_criteria').variant).to.equal('neutral');
  });

  it('keeps each denominator separate', () => {
    const summary = detail().report.summary;
    expect(
      denominators(summary).map((d) => `${d.part}/${d.total}`)
    ).to.deep.equal(['2/3', '1/2', '1/4']);
    expect(verdictCounts(summary).map((v) => v.count)).to.deep.equal([
      0, 0, 1, 1,
    ]);
  });

  it('labels periods within and across months', () => {
    expect(
      periodLabel({ from: '2026-10-17T07:00:00Z', to: '2026-10-24T07:00:00Z' })
    ).to.equal('17 to 24 Oct');
    expect(
      periodLabel({ from: '2026-09-26T07:00:00Z', to: '2026-10-03T07:00:00Z' })
    ).to.equal('26 Sep to 3 Oct');
    expect(anchorId('project', 'example/app')).to.equal('project-example-app');
  });
});

describe('delivery report spend', () => {
  afterEach(async () => {
    sinon.restore();
    setConsoleSession(null);
    await setViewport({ width: 1280, height: 800 });
  });

  it('removes generated and nested prices only from the refused copy', () => {
    const stored = detail();
    const report = {
      ...stored.report,
      delta: {
        previous_report: {
          spend_usd: 2.5,
          shipped: 3,
          monthly_usd: 25,
          spent_this_month_usd: 1.2,
          credit_available_usd: 50,
        },
      },
      report_markdown: 'This run spent $4.12',
    };
    const denied = visibleDeliveryReport(
      {
        ...stored,
        report,
        cost_withheld: true,
      },
      true
    );
    expect(denied.cost_usd).to.equal(null);
    expect(denied.report.spend).to.deep.equal({});
    expect(denied.report.delta?.previous_report).to.deep.equal({ shipped: 3 });
    expect(denied.report).not.to.have.property('report_markdown');
    expect(report.spend?.cost_usd).to.equal(4.12);
    expect(report.delta.previous_report.spend_usd).to.equal(2.5);
    expect(report.report_markdown).to.contain('$4.12');
  });

  for (const width of [390, 1280]) {
    for (const [scenario, flag, amount, label] of [
      ['masked', true, null, 'Withheld'],
      ['refused with stale amounts', true, 4.12, 'Withheld'],
      ['permitted price', false, 4.12, '$4.12 est.'],
      ['permitted zero', false, 0, '$0.00 est.'],
      ['permitted unknown', false, null, 'Unknown'],
      ['legacy zero', undefined, 0, '$0.00 est.'],
      ['legacy unknown', undefined, null, 'Unavailable'],
      ['legacy restricted profile', undefined, 4.12, 'Withheld'],
    ] as const) {
      it(`shows ${scenario} consistently at ${width}px`, async () => {
        await setViewport({ width, height: 844 });
        localStorage.setItem('accessToken', 'inert');
        localStorage.removeItem('preloop.delivery_reports.view_mode');
        setConsoleSession({
          enabled: false,
          permissions:
            scenario === 'legacy restricted profile'
              ? ['view_flows']
              : ['view_flows', 'view_cost'],
          cache: new ConsoleReadCache({
            account: 'account',
            person: 'member',
            effectivePerson: 'member',
            scope: 'reports',
            accessRevision: 'test',
          }),
        });
        const price = { cost_withheld: flag, cost_usd: amount };
        const payload = detail(price);
        const report = payload.report;
        report.spend = {
          cost_usd: amount,
          limit_usd: 7,
          total_tokens: 15,
          skipped_for_budget: ['example/app#2'],
        };
        report.shipped![0].cost_usd = 1.25;
        sinon.stub(window, 'fetch').callsFake(async (input, init) => {
          expect(init?.method ?? 'GET').to.equal('GET');
          const path = new URL(String(input), location.origin).pathname;
          if (path.endsWith('/auth/users/me'))
            return json({
              id: 'member',
              account_id: 'account',
              permissions: ['view_flows', 'view_cost'],
            });
          if (path.endsWith('/delivery-reports'))
            return json({ items: [row('run-1', price)], total: 1 });
          if (path.endsWith('/delivery-reports/run-1')) return json(payload);
          return json({});
        });
        const list = (
          await fixture(html`<delivery-reports-view></delivery-reports-view>`)
        ).shadowRoot!;
        const page = (
          await fixture(
            html`<delivery-report-view reportId="run-1"></delivery-report-view>`
          )
        ).shadowRoot!;
        await waitUntil(
          () =>
            list.querySelector('[data-testid="report-row"]') &&
            page.querySelector('#spend')
        );
        const cells = [
          list.querySelector(
            width === 390 ? '.cards .facts' : 'tbody td:nth-last-child(2)'
          )!,
          page.querySelector('.summary-strip .strip-item:last-child')!,
          page.querySelector('#spend tr:first-child .num')!,
        ];
        for (const cell of cells) {
          expect(cell.textContent).to.contain(label);
          if (label === 'Withheld') {
            expect(cell.querySelector('[title="Spend is restricted"]')).to
              .exist;
          }
        }
        if (width === 390) {
          expect(cells[0].textContent).to.contain('Spend');
          for (const cell of cells)
            expect(cell.scrollWidth).to.be.at.most(cell.clientWidth + 1);
        }
        if (label === 'Withheld' || label === 'Unavailable') {
          for (const root of [list, page]) {
            const titles = Array.from(
              root.querySelectorAll<HTMLElement>('[title]'),
              (el) => el.title
            );
            expect([root.textContent, ...titles].join(' ')).not.to.match(
              /\$\d|ceiling|unknown|unpriced|could not price/i
            );
          }
        } else {
          expect(page.textContent).to.contain('Ceiling $7.00');
          expect(page.querySelector('#shipped')!.textContent).to.contain(
            '$1.25 est.'
          );
        }
        expect(
          page.querySelector('#spend')!.textContent!.includes('15')
        ).to.equal(!['Withheld', 'Unavailable'].includes(label));
        expect(page.textContent).to.contain(
          'Skipped for budget: example/app#2'
        );
        expect(page.querySelector('#spend a')?.getAttribute('href')).to.equal(
          '/console/flows/executions/run-1'
        );
      });
    }
  }
});

function classicSession(permissions: string[] | null = null): void {
  setConsoleSession({
    enabled: false,
    permissions,
    cache: new ConsoleReadCache({
      account: 'account',
      person: 'member',
      effectivePerson: 'member',
      scope: 'reports',
      accessRevision: 'test',
    }),
  });
}

describe('delivery-report-view', () => {
  let fetchStub: sinon.SinonStub;
  let payload: DeliveryReportDetail;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    classicSession();
    payload = detail();
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(String(input), window.location.origin);
      if (url.pathname === '/api/v1/delivery-reports/run-1')
        return json(payload);
      return json({});
    });
    stubReader(fetchStub);
  });

  afterEach(() => {
    setConsoleSession(null);
    fetchStub.restore();
    sinon.restore();
  });

  async function mount(): Promise<DeliveryReportView> {
    const el = await fixture<DeliveryReportView>(
      html`<delivery-report-view reportId="run-1"></delivery-report-view>`
    );
    await waitUntil(() =>
      el.shadowRoot?.querySelector('[data-testid="summary-strip"]')
    );
    return el;
  }

  it('replaces failed collection results with the reason and execution', async () => {
    payload.cost_withheld = true;
    payload.report = { status: 'error', reason: 'Collection timed out.' };
    const el = await fixture(
      html`<delivery-report-view reportId="run-1"></delivery-report-view>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('.notice'));
    expect(root.textContent).to.contain('Unavailable');
    expect(root.textContent).to.contain('Collection timed out.');
    expect(root.textContent).not.to.contain('Withheld');
    expect(root.textContent).not.to.contain('SUCCEEDED');
    expect(root.querySelector('.notice a')?.getAttribute('href')).to.equal(
      '/console/flows/executions/run-1'
    );
    expect(root.querySelector('.summary-strip, section')).to.equal(null);
  });

  it('keeps timeout status and links the execution without a reason', async () => {
    payload.status = 'TIMED_OUT';
    const el = await fixture(
      html`<delivery-report-view reportId="run-1"></delivery-report-view>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('.notice a'));
    expect(root.textContent).to.contain('TIMED_OUT');
    expect(root.querySelector('.summary-strip, section')).to.equal(null);
  });

  it('preserves zero counts after successful collection', async () => {
    payload.cost_usd = null;
    payload.report = { status: 'success', summary: { shipped: 0, closed: 0 } };
    const root = (await mount()).shadowRoot!;
    expect(root.querySelector('.strip-value')?.textContent).to.equal('0');
    expect(root.textContent).to.contain('Nothing merged');
  });

  it('re-runs only the selected project through the manual path and links the new run', async () => {
    payload.rerun_projects = ['example/app', 'example/docs'];
    fetchStub
      .withArgs('/api/v1/flows/flow-1/trigger')
      .resolves(json({ id: 'new-run' }));
    const el = await mount();
    const select = el.shadowRoot!.querySelector('sl-select')!;
    select.value = 'example/docs';
    select.dispatchEvent(new CustomEvent('sl-change'));
    await el.updateComplete;
    (
      el.shadowRoot!.querySelector('[data-testid="rerun"]') as HTMLElement
    ).click();
    await waitUntil(() =>
      el.shadowRoot!.querySelector('[data-testid="rerun-execution"]')
    );
    const request = fetchStub
      .getCalls()
      .find((c) => String(c.args[0]).endsWith('/trigger'))!;
    expect(JSON.parse(request.args[1].body)).to.deep.equal({
      delivery_report_project: 'example/docs',
      payload: { window: payload.window },
    });
    expect(
      el
        .shadowRoot!.querySelector('[data-testid="rerun-execution"]')!
        .getAttribute('href')
    ).to.equal('/console/flows/executions/new-run');
  });

  it('fetches a configured reviewer week with the pinned cutoff as the reader', async () => {
    const ref = {
      project_id: 'project-1',
      reviewer_flow_id: 'reviewer-1',
      as_of: '2025-02-10T00:00:00Z',
    };
    payload.report.reviewer_week = ref;
    const el = await mount();
    const blob = sinon.stub(URL, 'createObjectURL').returns('blob:assessment');
    sinon.stub(HTMLAnchorElement.prototype, 'click');
    (
      el.shadowRoot!.querySelector(
        '[data-testid="reviewer-week"]'
      ) as HTMLElement
    ).click();
    await waitUntil(() => blob.calledOnce);
    const request = fetchStub
      .getCalls()
      .find((call) => String(call.args[0]).includes('/reviewer-week?'))!;
    const url = new URL(String(request.args[0]), window.location.origin);
    expect(url.pathname).to.equal('/api/v1/projects/project-1/reviewer-week');
    expect(url.searchParams.get('reviewer_flow_id')).to.equal(
      ref.reviewer_flow_id
    );
    expect(url.searchParams.get('as_of')).to.equal(ref.as_of);
  });

  it('does not offer a rerun when the policy permits no connected project', async () => {
    payload.rerun_projects = [];
    const el = await mount();
    expect(el.shadowRoot!.querySelector('[data-testid="rerun"]')).to.not.exist;
  });

  it('keeps a failed rerun on the report with a retryable error', async () => {
    payload.rerun_projects = ['example/app'];
    fetchStub.withArgs('/api/v1/flows/flow-1/trigger').resolves(json({}, 422));
    const el = await mount();
    (
      el.shadowRoot!.querySelector('[data-testid="rerun"]') as HTMLElement
    ).click();
    await waitUntil(() => el.shadowRoot!.querySelector('[role="alert"]'));
    expect(el.shadowRoot!.querySelector('[data-testid="rerun-execution"]')).to
      .not.exist;
    expect(
      el
        .shadowRoot!.querySelector('sl-button[data-testid="rerun"]')!
        .hasAttribute('disabled')
    ).to.equal(false);
  });

  it('keeps the report, action controls and verdict chips inside a 375px phone', async () => {
    await setViewport({ width: 375, height: 800 });
    try {
      payload.rerun_projects = ['example/app'];
      const el = await mount();
      await expect(el).to.be.accessible();
      for (const node of el.shadowRoot!.querySelectorAll<HTMLElement>(
        '.summary-strip, .row-head, .header-actions, section'
      )) {
        expect(node.scrollWidth, node.className || node.id).to.be.at.most(
          node.clientWidth + 1
        );
      }
    } finally {
      await setViewport({ width: 1024, height: 768 });
    }
  });

  it('follows report anchors inside the view', async () => {
    const el = await mount();
    const target = el.shadowRoot!.getElementById('needs-you')!;
    const scroll = sinon.stub(target, 'scrollIntoView');
    const oldUrl = window.location.href;
    history.replaceState(null, '', '#needs-you');
    window.dispatchEvent(new HashChangeEvent('hashchange'));
    expect(scroll.calledOnce).to.equal(true);
    history.replaceState(null, '', oldUrl);
  });

  it('renders the four numbers and every section with anchors', async () => {
    const el = await mount();
    const root = el.shadowRoot!;
    const text = (id: string) =>
      root
        .querySelector(`[data-testid="${id}"]`)
        ?.textContent?.replace(/\s+/g, ' ');
    expect(text('denominator-linkage')).to.contain('2 of 3');
    expect(text('denominator-criteria')).to.contain('1 of 2');
    expect(text('denominator-evidence')).to.contain('1 of 4');
    expect(text('verdict-counts')).to.contain('Covered 0');
    expect(text('verdict-counts')).to.contain('Unverified 1');
    for (const id of [
      'needs-you',
      'shipped',
      'closed-issues',
      'open-past-window',
      'delta',
      'open-questions',
      'spend',
    ]) {
      expect(root.getElementById(id), id).to.exist;
    }
    expect(root.getElementById('project-example-app')).to.exist;
    expect(root.getElementById('project-example-api')).to.exist;
    expect(root.getElementById('area-example-app-frontend')).to.exist;
    expect(
      root.querySelectorAll('[data-testid="shipped-change"]').length
    ).to.equal(3);
    expect(
      root.querySelectorAll('[data-testid="closed-issue"]').length
    ).to.equal(2);
  });

  it('says which Jira projects have verdicts and links the setup', async () => {
    payload.report.jira_verdicts = {
      enabled: ['APP'],
      not_enabled: ['OPS'],
      closed: 2,
      audited: 1,
      docs_url: 'https://docs.example.com/jira-verdicts/',
    };
    const closed = (await mount()).shadowRoot!.getElementById('closed-issues')!;
    const text = closed.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain(
      'Jira verdicts (APP): 1 of 2 closed tickets have an audit verdict.'
    );
    expect(text).to.contain('Jira verdicts not enabled for OPS.');
    const link = closed.querySelector('[data-testid="jira-verdicts-off"] a')!;
    expect(link.getAttribute('href')).to.equal(
      'https://docs.example.com/jira-verdicts/'
    );
    expect(link.textContent!.trim()).to.equal('Set up Jira verdicts');
  });

  it('says nothing about Jira when the report has no Jira ticket', async () => {
    const root = (await mount()).shadowRoot!;
    expect(root.querySelector('[data-testid^="jira-verdicts"]')).to.equal(null);
  });

  it('renders no danger chip for unverified items', async () => {
    const el = await mount();
    const chips = [...el.shadowRoot!.querySelectorAll('[data-testid="chip"]')];
    const unverified = chips.filter(
      (c) => c.textContent?.trim() === 'Unverified'
    );
    expect(unverified.length).to.be.greaterThan(0);
    for (const chip of unverified) {
      expect(chip.getAttribute('data-variant')).to.equal('warning');
    }
    expect(chips.some((c) => c.getAttribute('data-variant') === 'danger')).to.be
      .false;
  });

  it('renders proposal actions disabled while the server cannot act on them', async () => {
    const el = await mount();
    const root = el.shadowRoot!;
    const reopen = root.querySelector('[data-testid="action-reopen"]')!;
    const open = root.querySelector('[data-testid="action-open-issue"]')!;
    expect(reopen.hasAttribute('disabled')).to.be.true;
    expect(open.hasAttribute('disabled')).to.be.true;
    expect(open.getAttribute('title')).to.equal(ACTIONS_UNAVAILABLE);
  });

  it('enables an action the server reports, except on a stale reopen request', async () => {
    payload = detail({
      actions: { open_issue: true, reopen: true, dismiss: true },
    });
    let el = await mount();
    expect(
      el
        .shadowRoot!.querySelector('[data-testid="action-open-issue"]')!
        .hasAttribute('disabled')
    ).to.be.false;
    expect(
      el
        .shadowRoot!.querySelector('[data-testid="action-reopen"]')!
        .hasAttribute('disabled')
    ).to.be.false;

    payload = detail({
      actions: { open_issue: true, reopen: true, dismiss: true },
      stale_reopen_requests: {
        'example/app#7': 'The issue was edited after this assessment.',
      },
    });
    el = await mount();
    const request = el.shadowRoot!.querySelector(
      '[data-testid="reopen-request"]'
    )!;
    expect(request.getAttribute('data-stale')).to.equal('true');
    expect(request.textContent).to.contain('Stale');
    expect(request.textContent).to.contain('edited after this assessment');
    expect(
      request
        .querySelector('[data-testid="action-reopen"]')!
        .hasAttribute('disabled')
    ).to.be.true;
  });

  function enabled(): DeliveryReportDetail {
    return detail({
      actions: { open_issue: true, reopen: true, dismiss: true },
    });
  }

  function stubActions(
    answer: (body: Record<string, unknown>) => Response
  ): Record<string, unknown>[] {
    const posted: Record<string, unknown>[] = [];
    fetchStub.callsFake(async (input, init) => {
      const url = new URL(String(input), window.location.origin);
      if (url.pathname === '/api/v1/delivery-reports/run-1/actions') {
        const body = JSON.parse(String(init?.body));
        posted.push(body);
        return answer(body);
      }
      if (url.pathname === '/api/v1/delivery-reports/run-1')
        return json(payload);
      return json({});
    });
    return posted;
  }

  it('opens a follow-up in one click and shows the decision', async () => {
    payload = enabled();
    const posted = stubActions(() => {
      payload = enabled();
      payload.report.proposal_actions = {
        'follow_up:0': {
          kind: 'open_issue',
          status: 'applied',
          issue_url: 'https://example.com/example/app/issues/99',
        },
      };
      return json({ key: 'follow_up:0', decision: {} });
    });
    const el = await mount();
    el.shadowRoot!.querySelector<HTMLElement>(
      '[data-testid="action-open-issue"]'
    )!.click();
    await waitUntil(() =>
      el.shadowRoot!.querySelector(
        '[data-testid="follow-up"] [data-testid="decision"]'
      )
    );
    expect(posted).to.deep.equal([{ kind: 'open_issue', index: 0 }]);
    const row = el.shadowRoot!.querySelector('[data-testid="follow-up"]')!;
    expect(row.textContent).to.contain('Issue opened');
    expect(row.querySelector('a')!.getAttribute('href')).to.equal(
      'https://example.com/example/app/issues/99'
    );
    expect(row.querySelector('[data-testid="action-open-issue"]')).to.not.exist;
    expect(el.shadowRoot!.querySelector('[data-testid="actions-note"]')).to.not
      .exist;
  });

  it('shows the server refusal of a reopen', async () => {
    payload = enabled();
    const posted = stubActions(() =>
      json(
        {
          detail: {
            code: 'stale',
            message: 'The issue was edited after this assessment.',
          },
        },
        409
      )
    );
    const el = await mount();
    el.shadowRoot!.querySelector<HTMLElement>(
      '[data-testid="action-reopen"]'
    )!.click();
    await waitUntil(() =>
      el.shadowRoot!.querySelector('[data-testid="action-error"]')
    );
    expect(posted).to.deep.equal([{ kind: 'reopen', ref: 'example/app#7' }]);
    expect(
      el.shadowRoot!.querySelector('[data-testid="action-error"]')!.textContent
    ).to.contain('edited after this assessment');
  });

  it('dismisses only with a reason', async () => {
    payload = enabled();
    const posted = stubActions(() => {
      payload = enabled();
      payload.report.proposal_actions = {
        'reopen:example/app#7': {
          kind: 'dismiss',
          status: 'dismissed',
          reason: 'Measured on a cold cache',
        },
      };
      return json({ key: 'reopen:example/app#7', decision: {} });
    });
    const el = await mount();
    const request = () =>
      el.shadowRoot!.querySelector('[data-testid="reopen-request"]')!;
    request()
      .querySelector<HTMLElement>('[data-testid="action-dismiss"]')!
      .click();
    await el.updateComplete;
    const confirm = request().querySelector('[data-testid="dismiss-confirm"]')!;
    expect(confirm.hasAttribute('disabled')).to.be.true;
    const input = request().querySelector<HTMLInputElement>(
      '[data-testid="dismiss-form"] input'
    )!;
    input.value = 'Measured on a cold cache';
    input.dispatchEvent(new Event('input'));
    await el.updateComplete;
    request()
      .querySelector<HTMLFormElement>('[data-testid="dismiss-form"]')!
      .requestSubmit();
    await waitUntil(() => request().querySelector('[data-testid="decision"]'));
    expect(posted).to.deep.equal([
      {
        kind: 'dismiss',
        key: 'reopen:example/app#7',
        reason: 'Measured on a cold cache',
      },
    ]);
    expect(request().textContent).to.contain(
      'Dismissed: Measured on a cold cache'
    );
  });

  it('shows a follow-up the run opened itself as decided', async () => {
    payload = enabled();
    payload.report.follow_ups![0].issue_url =
      'https://example.com/example/app/issues/50';
    const el = await mount();
    const row = el.shadowRoot!.querySelector('[data-testid="follow-up"]')!;
    expect(row.textContent).to.contain('Issue opened');
    expect(row.querySelector('[data-testid="action-open-issue"]')).to.not.exist;
  });

  it('shows a reopen the run applied itself as decided', async () => {
    payload = enabled();
    payload.report.reopen_requests![0].applied = true;
    const el = await mount();
    const row = el.shadowRoot!.querySelector('[data-testid="reopen-request"]')!;
    expect(row.textContent).to.contain('Reopened');
    expect(row.querySelector('[data-testid="action-reopen"]')).to.not.exist;
  });

  it('keeps Dismiss on a write the tracker did not confirm', async () => {
    payload = enabled();
    payload.report.proposal_actions = {
      'follow_up:0': { kind: 'open_issue', status: 'unconfirmed' },
    };
    const el = await mount();
    const row = el.shadowRoot!.querySelector('[data-testid="follow-up"]')!;
    expect(row.textContent).to.contain('Not confirmed by the tracker');
    expect(row.querySelector('[data-testid="action-open-issue"]')).to.not.exist;
    row.querySelector<HTMLElement>('[data-testid="action-dismiss"]')!.click();
    await waitUntil(() =>
      el.shadowRoot!.querySelector('[data-testid="dismiss-form"]')
    );
  });

  it('lets a stuck pending write be dismissed', async () => {
    payload = enabled();
    payload.report.proposal_actions = {
      'follow_up:0': {
        kind: 'open_issue',
        status: 'pending',
        at: '2026-01-01T00:00:00Z',
      },
    };
    const el = await mount();
    const row = el.shadowRoot!.querySelector('[data-testid="follow-up"]')!;
    expect(row.querySelector('[data-testid="action-open-issue"]')).to.not.exist;
    row.querySelector<HTMLElement>('[data-testid="action-dismiss"]')!.click();
    await waitUntil(() =>
      el.shadowRoot!.querySelector('[data-testid="dismiss-form"]')
    );
  });

  it('expands evidence in place', async () => {
    const el = await mount();
    const root = el.shadowRoot!;
    const toggle = root.querySelector<HTMLButtonElement>(
      '[data-testid="shipped-change"] button.toggle'
    )!;
    expect(toggle.getAttribute('aria-expanded')).to.equal('false');
    toggle.click();
    await el.updateComplete;
    expect(toggle.getAttribute('aria-expanded')).to.equal('true');
    const body = root.getElementById(toggle.getAttribute('aria-controls')!)!;
    expect(body.textContent).to.contain('Export finishes under 2s');
    expect(body.textContent).to.contain('evidence gap');
    expect(body.textContent).to.contain('p95 not measured');
  });

  it('renders an unsafe report URL as plain text, never as a link', async () => {
    payload = detail();
    payload.report.reopen_requests![0].url = 'javascript:alert(1)';
    const el = await mount();
    const request = el.shadowRoot!.querySelector(
      '[data-testid="reopen-request"]'
    )!;
    expect(request.querySelector('a')).to.not.exist;
    expect(request.textContent).to.contain('example/app#7');
    expect(el.shadowRoot!.querySelector('a[href^="javascript:"]')).to.not.exist;
  });

  it('states why proposal actions are disabled in text, not only a tooltip', async () => {
    const el = await mount();
    const note = el.shadowRoot!.querySelector('[data-testid="actions-note"]');
    expect(note?.textContent?.trim()).to.equal(ACTIONS_UNAVAILABLE);
  });

  it('says when assessments were skipped for budget', async () => {
    payload = detail();
    payload.report.summary!.assessments_skipped_for_budget = true;
    const el = await mount();
    expect(el.shadowRoot!.querySelector('[data-testid="budget-notice"]')).to
      .exist;
  });

  it('passes an axe check', async () => {
    const el = await mount();
    await expect(el).to.be.accessible();
  });
});

describe('delivery-reports-view', () => {
  let fetchStub: sinon.SinonStub;
  let calls: URL[];
  let failingFlows: unknown[] | undefined;
  const total = 30;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    classicSession();
    localStorage.removeItem('preloop.delivery_reports.view_mode');
    calls = [];
    failingFlows = undefined;
    fetchStub = sinon.stub(window, 'fetch').callsFake(async (input) => {
      const url = new URL(String(input), window.location.origin);
      calls.push(url);
      if (url.pathname === '/api/v1/delivery-reports') {
        const offset = Number(url.searchParams.get('offset'));
        const items = Array.from(
          { length: Math.min(25, total - offset) },
          (_, i) =>
            row(
              `run-${offset + i}`,
              i === 0 ? { projects: ['example/api'] } : {}
            )
        );
        return json(
          failingFlows === undefined
            ? { items, total }
            : { items, total, failing_flows: failingFlows }
        );
      }
      if (url.pathname === '/api/v1/delivery-reports/run-1') {
        return json(detail());
      }
      return json({});
    });
    stubReader(fetchStub);
  });

  afterEach(() => {
    setConsoleSession(null);
    fetchStub.restore();
    sinon.restore();
  });

  async function mount(): Promise<DeliveryReportsView> {
    const el = await fixture<DeliveryReportsView>(
      html`<delivery-reports-view></delivery-reports-view>`
    );
    await waitUntil(
      () => el.shadowRoot?.querySelector('[data-testid="report-row"]'),
      'Report rows did not load',
      { timeout: 3000 }
    );
    return el;
  }

  it('keeps an empty collection free of spend labels', async () => {
    fetchStub.resolves(json({ items: [], total: 0 }));
    const el = await fixture(
      html`<delivery-reports-view></delivery-reports-view>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() =>
      root.textContent?.includes('No delivery reports yet')
    );
    expect(root.querySelector('.cards, table')).to.equal(null);
    expect(root.textContent).not.to.match(/withheld|unknown|spend/i);
    expect(root.querySelector('.empty a')?.getAttribute('href')).to.equal(
      '/console/flows/new'
    );
  });

  for (const mode of ['list', 'cards']) {
    it(`separates unavailable metrics from genuine zeros in ${mode}`, async () => {
      localStorage.setItem('preloop.delivery_reports.view_mode', mode);
      const zeros = {
        shipped: 0,
        closed_unverified: 0,
        proposals: 0,
        cost_usd: 0,
      };
      const items = [
        row('failed', { ...zeros, status: 'FAILED', cost_withheld: true }),
        row('error', { ...zeros, report_status: 'error' }),
        row('success', zeros),
        row('timeout', { ...zeros, status: 'TIMEOUT' }),
      ];
      fetchStub.callsFake(() =>
        Promise.resolve(json({ items, total: items.length }))
      );
      const root = (await mount()).shadowRoot!;
      expect(root.querySelector(mode === 'list' ? 'table' : '.cards')).to.exist;
      const rows = root.querySelectorAll('[data-testid="report-row"]');
      for (const [index, id] of ['failed', 'error'].entries()) {
        expect(rows[index].textContent).to.contain('Unavailable');
        expect(rows[index].textContent).not.to.match(
          /0 shipped|\$0|SUCCEEDED|Withheld/
        );
        expect(rows[index].querySelector('td.num')).to.equal(null);
        expect(
          rows[index].querySelector('.failure a')?.getAttribute('href')
        ).to.equal(`/console/delivery-reports/${id}`);
      }
      expect(rows[3].textContent).to.contain('TIMEOUT');
      expect(rows[3].textContent).to.contain('Unavailable');
      expect(rows[2].textContent).to.contain('$0.00');
      expect(rows[2].textContent).not.to.contain('Unavailable');
    });
  }

  it('shows no failure strip while reports succeed or on older servers', async () => {
    const el = await mount();
    expect(el.shadowRoot!.querySelector('.failing-strip')).to.equal(null);
  });

  it('flags a report flow that failed its last scheduled runs', async () => {
    failingFlows = [
      {
        flow_id: 'flow-1',
        flow_name: 'Weekly Delivery Report',
        consecutive_failures: 2,
        latest_execution_id: 'run-0',
        latest_failure_category: 'launch_payload_too_large',
        reason:
          'This Delivery Report could not finish because its repository setup was too large to start.',
      },
    ];
    const el = await mount();
    const strip = el.shadowRoot!.querySelector('.failing-strip')!;
    expect(strip.getAttribute('role')).to.equal('status');
    expect(strip.textContent).to.contain('Weekly Delivery Report');
    expect(strip.textContent).to.contain('last 2 scheduled runs');
    expect(strip.textContent).to.contain('too large to start');
    expect(strip.querySelector('a')!.getAttribute('href')).to.equal(
      '/console/delivery-reports/run-0'
    );
  });

  it('counts and pages with the server total', async () => {
    const el = await mount();
    const root = el.shadowRoot!;
    expect(
      root.querySelector('[data-testid="report-count"]')!.textContent
    ).to.equal('30 reports');
    expect(root.querySelectorAll('[data-testid="report-row"]').length).to.equal(
      25
    );
    expect(root.querySelector('[data-testid="pager"]')!.textContent).to.contain(
      '1–25 of 30'
    );
    const next = [
      ...root.querySelectorAll('[data-testid="pager"] sl-button'),
    ].find((b) => b.textContent?.trim() === 'Next') as HTMLElement;
    next.click();
    await waitUntil(() =>
      calls.some((c) => c.searchParams.get('offset') === '25')
    );
    await waitUntil(
      () => root.querySelectorAll('[data-testid="report-row"]').length === 5
    );
  });

  it('says a filter narrows only the page in view', async () => {
    const el = await mount();
    const root = el.shadowRoot!;
    const input = root.querySelector('sl-input')!;
    (input as unknown as { value: string }).value = 'example/api';
    input.dispatchEvent(new Event('sl-input'));
    await el.updateComplete;
    expect(
      root.querySelector('[data-testid="report-count"]')!.textContent
    ).to.equal('1 of 25 on this page · 30 reports');
  });

  it('links each row to its report', async () => {
    const el = await mount();
    const link = el.shadowRoot!.querySelector<HTMLAnchorElement>(
      '[data-testid="report-row"] a'
    )!;
    expect(link.getAttribute('href')).to.equal(
      '/console/delivery-reports/run-0'
    );
    expect(link.textContent).to.contain('Run of 24 Oct');
  });

  it('folds the table to cards on a 375px phone', async () => {
    await setViewport({ width: 375, height: 800 });
    try {
      const el = await mount();
      const root = el.shadowRoot!;
      expect(root.querySelector('[data-testid="reports-cards"]')).to.exist;
      expect(root.querySelector('[data-testid="reports-table"]')).to.not.exist;
      const report = await fixture<DeliveryReportView>(
        html`<delivery-report-view reportId="run-1"></delivery-report-view>`
      );
      await waitUntil(() =>
        report.shadowRoot?.querySelector('[data-testid="summary-strip"]')
      );
      expect(report.scrollWidth).to.be.at.most(375);
    } finally {
      await setViewport({ width: 1280, height: 800 });
    }
  });

  it('passes an axe check', async () => {
    const el = await mount();
    // The filter labels are visually hidden, as on the Flows page; the
    // best-practice rule wants them printed.
    await expect(el).to.be.accessible({ ignoredRules: ['label-title-only'] });
  });
});
