import { expect, fixture, html } from '@open-wc/testing';

import './overview-pulse';
import './overview-work';
import './overview-fleet-health';
import type { OverviewPulse } from './overview-pulse';
import type { OverviewWork } from './overview-work';
import { orderedTotals, visibleItems } from './overview-work';
import { healthTiles } from './overview-fleet-health';
import type { OverviewFleetHealth } from './overview-fleet-health';
import sinon from 'sinon';
import { tickIndexes } from './band-histogram';
import { tightestBudget } from '../utils/tightest-budget';
import type {
  PulseResponse,
  WorkDeliveredResponse,
  WorkItem,
} from '../overview-bands-api';
import type { BudgetPolicy } from '../api';

const START = Date.parse('2026-11-28T00:00:00Z');
const hour = (i: number) => new Date(START + i * 3600_000).toISOString();

const PULSE: PulseResponse = {
  window: '1d',
  since: hour(0),
  until: hour(24),
  bucket_seconds: 3600,
  buckets: Array.from({ length: 24 }, (_, i) => ({
    start: hour(i),
    activity: 10 + i,
    failures: i === 20 ? 7 : 0,
  })),
  markers: [
    {
      dimension: 'error_type',
      key: 'upstream_timeout',
      label: 'upstream timeout',
      at: hour(20),
      bucket: 20,
      href: '/console/audit',
    },
    {
      dimension: 'agent',
      key: 'codex',
      label: 'codex',
      at: hour(3),
      bucket: 3,
      href: '/console/settings/compliance',
    },
  ],
  elapsed_ms: 3,
};

const item = (kind: string, bucket: number, title: string): WorkItem => ({
  kind,
  label: kind,
  at: hour(bucket),
  bucket,
  title,
  url: `https://example.com/${title}`,
  sources: ['forge'],
  session_id: bucket % 2 ? 'session-1' : null,
  session_title: bucket % 2 ? 'Fix login' : null,
  actor: 'Build agent',
});

const WORK: WorkDeliveredResponse = {
  window: '1d',
  since: hour(0),
  until: hour(24),
  bucket_seconds: 3600,
  rules: [],
  totals: [
    { kind: 'artifact', label: 'Artifacts', count: 1 },
    { kind: 'issue', label: 'Issues', count: 1 },
    { kind: 'pull_request_merged', label: 'PRs merged', count: 2 },
    { kind: 'pull_request_opened', label: 'PRs opened', count: 0 },
  ],
  buckets: Array.from({ length: 24 }, (_, i) => ({
    start: hour(i),
    counts: i === 5 ? { pull_request_merged: 2 } : i === 9 ? { issue: 1 } : {},
  })),
  items: [
    item('issue', 9, 'issue-9'),
    item('pull_request_merged', 5, 'pr-1'),
    item('pull_request_merged', 5, 'pr-2'),
  ],
  truncated: false,
  elapsed_ms: 4,
};

describe('overview bands', () => {
  it('draws both pulse series on one axis and marks first-seen sources', async () => {
    const el = await fixture<OverviewPulse>(
      html`<overview-pulse .data=${PULSE}></overview-pulse>`
    );
    const root = el.shadowRoot!;
    const charts = root.querySelectorAll('.histogram');
    expect(charts.length).to.equal(2);
    for (const chart of charts)
      expect(chart.querySelectorAll('.bar').length).to.equal(24);
    expect(root.querySelectorAll('.marker').length).to.equal(2);
    expect(root.textContent).to.contain('New error type');
    const bar = charts[1].querySelectorAll('.bar')[20] as HTMLElement;
    expect(bar.getAttribute('aria-label')).to.contain('7 failures');
  });

  it('asks the page to select a bucket when a bar is clicked', async () => {
    const el = await fixture<OverviewPulse>(
      html`<overview-pulse .data=${PULSE}></overview-pulse>`
    );
    let picked: unknown = 'none';
    el.addEventListener('band-bucket-select', (e) => {
      picked = (e as CustomEvent).detail;
    });
    (el.shadowRoot!.querySelectorAll('.bar')[20] as HTMLElement).click();
    expect(picked).to.equal(20);
    el.selected = 20;
    await el.updateComplete;
    const markers = el.shadowRoot!.querySelector(
      '[data-testid="pulse-markers"]'
    );
    expect(markers?.textContent).to.contain('upstream timeout');
    expect(markers?.textContent).to.not.contain('codex');
  });

  it('asks the page to change the window', async () => {
    const el = await fixture<OverviewPulse>(
      html`<overview-pulse .data=${PULSE}></overview-pulse>`
    );
    let picked: unknown = null;
    el.addEventListener('band-window-change', (e) => {
      picked = (e as CustomEvent).detail;
    });
    const buttons = el.shadowRoot!.querySelectorAll('.window-picker button');
    expect([...buttons].map((b) => b.textContent?.trim())).to.deep.equal([
      '10m',
      '1h',
      '1d',
      '7d',
    ]);
    (buttons[3] as HTMLElement).click();
    expect(picked).to.equal('7d');
  });

  it('lists work, merged first, and narrows the list to a selected bucket', async () => {
    const el = await fixture<OverviewWork>(
      html`<overview-work .data=${WORK}></overview-work>`
    );
    const root = el.shadowRoot!;
    const kinds = [...root.querySelectorAll('.total')].map((t) =>
      t.getAttribute('data-kind')
    );
    expect(kinds[0]).to.equal('pull_request_merged');
    expect(
      root.querySelectorAll('[data-testid="work-items"] li').length
    ).to.equal(3);
    el.selected = 5;
    await el.updateComplete;
    const titles = [...root.querySelectorAll('.item-title')].map((t) =>
      t.textContent?.trim()
    );
    expect(titles).to.deep.equal(['pr-1', 'pr-2']);
    el.selected = 0;
    await el.updateComplete;
    expect(root.textContent).to.contain('Nothing delivered in this bucket.');
  });

  it('links an attributed item to its session', async () => {
    const el = await fixture<OverviewWork>(
      html`<overview-work .data=${WORK}></overview-work>`
    );
    const link = el.shadowRoot!.querySelector(
      'a[href*="runtime-sessions"]'
    ) as HTMLAnchorElement;
    expect(link.getAttribute('href')).to.equal(
      '/console/runtime-sessions?sessionId=session-1'
    );
  });

  it('keeps unknown work kinds after the built-ins', () => {
    const ordered = orderedTotals([
      { kind: 'email_sent', label: 'Emails sent', count: 3 },
      ...WORK.totals,
    ]);
    expect(ordered.map((t) => t.kind)).to.deep.equal([
      'pull_request_merged',
      'pull_request_opened',
      'issue',
      'artifact',
      'email_sent',
    ]);
    expect(visibleItems(WORK.items, null, 2).length).to.equal(2);
  });

  it('spaces ticks and always labels the last bucket', () => {
    expect(tickIndexes(24)).to.deep.equal([0, 6, 12, 17, 23]);
    expect(tickIndexes(3)).to.deep.equal([0, 1, 2]);
  });
});

describe('fleet health', () => {
  const SUMMARY = {
    devicesReporting: 4,
    devicesStale: 1,
    devicesNeverReported: 2,
    agentsOnboarded: 5,
    agentsNotOnboarded: 3,
    openFindings: 6,
    findingsByReason: { traffic_without_runner: 2, unapproved: 4 },
  };
  const COUNTS = { approved: 9, unapproved: 2, unknown: 1, total: 12 };

  it('turns the Compliance summary into linked counts', () => {
    const tiles = healthTiles(COUNTS, SUMMARY);
    expect(tiles.map((t) => [t.key, t.value])).to.deep.equal([
      ['not-onboarded', 3],
      ['unapproved-agents', 2],
      ['unapproved-extensions', 3],
      ['devices-silent', 3],
      ['open-findings', 6],
    ]);
    expect(new Set(tiles.map((t) => t.href))).to.deep.equal(
      new Set(['/console/settings/compliance'])
    );
  });

  it('re-reads the device fleet on refresh instead of the page-load copy', async () => {
    const el = document.createElement(
      'overview-fleet-health'
    ) as OverviewFleetHealth;
    el.fleetFromHost = true;
    el.hostFleet = { view: true, page: { items: [], total: 0 } as never };
    const load = sinon.stub(el, 'load').resolves();
    await el.refresh();
    expect(load.calledOnceWith({ view: true, page: null })).to.be.true;
  });

  it('shows only extension counts without the fleet capability', async () => {
    const el = await fixture(
      html`<overview-fleet-health
        .preset=${{ counts: COUNTS, summary: null, team: false }}
      ></overview-fleet-health>`
    );
    const root = el.shadowRoot!;
    expect(root.querySelector('[data-testid="health-unapproved-extensions"]'))
      .to.exist;
    expect(root.querySelector('[data-testid="health-devices-silent"]')).to.not
      .exist;
    expect(root.querySelector('[data-testid="health-edition-note"]')).to.exist;
  });

  it('shows what waits on a person beside the fleet counts', async () => {
    const el = await fixture(
      html`<overview-fleet-health
        .preset=${{ counts: COUNTS, summary: SUMMARY, team: true }}
        .waiting=${{
          approvals: {
            count: 2,
            oldestAt: new Date(Date.now() - 3 * 3600_000).toISOString(),
          },
          sessionsWaiting: 1,
          budget: { spentUsd: 85, limitUsd: 100, label: 'monthly budget' },
        }}
      ></overview-fleet-health>`
    );
    const root = el.shadowRoot!;
    expect(
      root.querySelector('[data-testid="health-approvals"]')?.textContent
    ).to.contain('Oldest asked 3h ago');
    expect(
      root.querySelector('[data-testid="health-sessions-waiting"]')?.textContent
    ).to.contain('1');
    expect(
      root.querySelector('[data-testid="health-budget"]')?.textContent
    ).to.contain('85%');
    expect(root.querySelector('[data-testid="health-edition-note"]')).to.not
      .exist;
  });
});

describe('tightestBudget', () => {
  const policy = (changes: Partial<BudgetPolicy>): BudgetPolicy =>
    ({
      id: 'p',
      subject_type: 'account',
      subject_id: null,
      model_alias: null,
      period: 'monthly',
      hard_limit_usd: 100,
      soft_limit_usd: null,
      current_spend_usd: 10,
      ...changes,
    }) as BudgetPolicy;

  it('picks the policy closest to its limit and skips unlimited ones', () => {
    expect(
      tightestBudget([
        policy({}),
        policy({ period: 'daily', hard_limit_usd: 20, current_spend_usd: 15 }),
        policy({ hard_limit_usd: null, soft_limit_usd: null }),
      ])
    ).to.deep.equal({ spentUsd: 15, limitUsd: 20, label: 'daily budget' });
    expect(tightestBudget([])).to.equal(null);
  });
});
