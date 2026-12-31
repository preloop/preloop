import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { loadShoelaceTokens } from '../utils/test-shoelace-theme';
import { setConsoleSession } from '../console-session';
import { ConsoleReadCache } from '../console-read-cache';
import { invalidateApiCaches } from '../api';
import { readSection } from '../console-briefing-api';
import type {
  ActivityItem,
  BriefingSection,
  DeliveryItem,
} from '../console-briefing-api';
import {
  caseHref,
  outputHref,
  visibleRows,
  type BriefingActivity,
  type BriefingDelivery,
} from './briefing-work';
import './briefing-work';

const at = new Date(Date.now() - 120_000).toISOString();
const base = {
  section: 'activity',
  scope: 's'.repeat(64),
  range: '30d' as const,
  since: at,
  until: new Date().toISOString(),
  prior_since: at,
  prior_until: at,
  as_of: at,
  buckets: [at, at],
  visible: true,
  prior: null,
  coverage: {},
  next_cursor: null,
};

function item(extra: Partial<ActivityItem>): ActivityItem {
  return {
    id: 'e1',
    kind: 'tool',
    at,
    status: 'executed',
    subject: 'jira_search_issues',
    count: 1,
    ids: ['e1'],
    case_id: null,
    approval_id: null,
    execution_id: null,
    flow_id: null,
    agent_id: null,
    agent_name: null,
    audit_id: null,
    ...extra,
  };
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('Home Activity and Delivery bodies', () => {
  let fetch: sinon.SinonStub;
  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-only');
    fetch = sinon.stub(window, 'fetch');
  });
  afterEach(() => {
    sinon.restore();
    localStorage.clear();
    invalidateApiCaches();
  });

  it('shares an unfinished read when refreshed parent data arrives', async () => {
    setConsoleSession({
      enabled: true,
      permissions: [],
      cache: new ConsoleReadCache({
        scope: 'one',
        person: 'p',
        effectivePerson: 'p',
        account: 'a',
        accessRevision: '1',
      }),
    });
    let release!: () => void;
    const held = new Promise<void>((resolve) => (release = resolve));
    fetch.callsFake(async () => {
      await held;
      return json({}, 503);
    });
    try {
      const el = await fixture<BriefingActivity>(
        html`<briefing-activity
          .data=${activity([item({})])}
        ></briefing-activity>`
      );
      const kind = el.shadowRoot!.querySelector<HTMLSelectElement>(
        'select[aria-label="Kind"]'
      )!;
      kind.value = 'tool';
      kind.dispatchEvent(new Event('change'));
      await waitUntil(() => fetch.called);
      const signal = fetch.firstCall.args[1].signal as AbortSignal;
      el.data = { ...el.data! };
      await el.updateComplete;
      expect(signal.aborted).to.equal(false);
      expect(fetch.callCount).to.equal(1);
      el.remove();
      expect(signal.aborted).to.equal(true);
    } finally {
      release();
      setConsoleSession(null);
    }
  });

  it('caps the feed at three rows on narrow and six elsewhere', () => {
    expect(visibleRows(390)).to.equal(3);
    expect(visibleRows(820)).to.equal(6);
  });

  it('links each case by kind and never builds a link without an id', () => {
    expect(caseHref(item({ approval_id: 'ap 1' }))).to.equal(
      '/console/approvals/ap%201'
    );
    expect(caseHref(item({ kind: 'run', execution_id: 'r1' }))).to.equal(
      '/console/runs/r1'
    );
    expect(caseHref(item({ kind: 'session', case_id: 's1' }))).to.equal(
      '/console/sessions/s1?mode=live'
    );
    expect(caseHref(item({}))).to.equal(null);
    const output = (extra: Partial<DeliveryItem>): DeliveryItem => ({
      id: 'o',
      kind: 'review',
      at,
      subject: 'example/api#1',
      definition_id: null,
      action: 'posted',
      ...extra,
    });
    expect(outputHref(output({ execution_id: 'r1', flow_id: 'f' }))).to.equal(
      '/console/runs/r1'
    );
    expect(outputHref(output({ flow_id: 'f' }))).to.equal('/console/flows/f');
    expect(outputHref(output({}))).to.equal(null);
  });

  const activity = (
    items: ActivityItem[],
    extra: Record<string, unknown> = {}
  ): BriefingSection =>
    ({
      ...base,
      unit: 'calls',
      headline: 14,
      details: {
        counts: { calls: 14, errors: 1, work: 2, total: 15 },
        personal: false,
        histogram: {
          calls: [6, 8],
          errors: [0, 1],
          work: [1, 1],
          total: [7, 8],
        },
      },
      items,
      ...extra,
    }) as unknown as BriefingSection;

  it('aligns rolling account requests with calls and visible sessions for keyboard inspection', async () => {
    const gateway = {
      ...base,
      buckets: [new Date(Date.parse(at) - 1).toISOString(), at],
      details: {
        planes: {
          model: {
            requests: 120,
            failed: 1,
            requests_series: [60, 60],
            failed_series: [1, 0],
          },
        },
      },
    };
    const data = activity([], {
      details: {
        counts: { calls: 10, errors: 1, work: 0, failed_runs: 2 },
        histogram: {
          calls: [2, 8],
          errors: [1, 0],
          work: [0, 0],
          sessions: [null, 0],
          failed_runs: [2, 0],
        },
      },
    });
    const el = await fixture<BriefingActivity>(
      html`<briefing-activity
        .data=${data}
        .gateway=${gateway}
      ></briefing-activity>`
    );
    const root = el.shadowRoot!;
    const slider = root.querySelector('input[type=range]') as HTMLInputElement;
    expect(root.querySelectorAll('figure svg:not(.strip)')).to.have.length(3);
    const strips = root.querySelectorAll('svg.danger.strip');
    expect(strips).to.have.length(2);
    for (const strip of strips)
      expect(strip.getBoundingClientRect().height).to.be.within(20, 24);
    el.style.cssText = 'display:block;width:1100px';
    const events = root.querySelector('.events')!;
    const chart = root.querySelector('figure')!;
    expect(events.getBoundingClientRect().right).to.be.at.most(
      chart.getBoundingClientRect().left
    );
    expect(events.getBoundingClientRect().top).to.be.below(
      chart.getBoundingClientRect().bottom
    );
    el.style.width = '390px';
    expect(events.getBoundingClientRect().top).to.be.at.least(
      chart.getBoundingClientRect().bottom
    );
    expect(slider.getAttribute('aria-valuetext')).to.include('Sessions 0');
    slider.focus();
    slider.value = '0';
    slider.dispatchEvent(new Event('input'));
    const reading = slider.getAttribute('aria-valuetext')!;
    expect(reading).to.include('Model requests 60 · Failed 1');
    expect(reading).to.include('Tool call failure rate 50%');
    expect(reading).to.include('Sessions Not measured');
    expect(reading).to.include('Failed runs 2');
    expect(root.querySelector('output')!.textContent).to.equal(reading);
    expect(
      root.querySelector('rect')!.getBoundingClientRect().width
    ).to.be.at.most(21.1);
  });

  it('omits tool lanes when the selection is sessions even with an account tool plane', async () => {
    fetch.callsFake(async () =>
      json(
        activity([], {
          details: {
            counts: { calls: 0, errors: 0, work: 0, total: 3 },
            histogram: {
              calls: [0, 0],
              errors: [0, 0],
              work: [0, 0],
              sessions: [1, 2],
              total: [1, 2],
            },
          },
        })
      )
    );
    const gateway = {
      ...base,
      details: { planes: { tool: { requests: 14, failed: 1 } } },
    };
    const el = await fixture<BriefingActivity>(
      html`<briefing-activity
        .data=${activity([])}
        .gateway=${gateway}
      ></briefing-activity>`
    );
    const root = el.shadowRoot!;
    const kind = root.querySelector<HTMLSelectElement>('[aria-label=Kind]')!;
    kind.value = 'session';
    kind.dispatchEvent(new Event('change'));
    await waitUntil(() =>
      root.querySelector('figure title')?.textContent?.includes('Sessions 1')
    );
    expect(root.querySelectorAll('figure svg')).to.have.length(1);
    expect(root.querySelector('figure')!.textContent).not.to.contain(
      'Tool call'
    );
  });

  const leanActivity = () =>
    activity([item({})], {
      details: {
        totals_deferred: true,
        counts: { calls: 14, errors: 1, work: 2 },
        histogram: { calls: [6, 8], errors: [0, 1], work: [1, 1] },
      },
    });
  const fullActivity = () =>
    activity([item({ subject: 'replacement' })], {
      details: {
        counts: {
          calls: 14,
          errors: 1,
          work: 2,
          total: 25,
          decided: 3,
          sessions: 2,
          audit: 20,
        },
      },
    });
  const totalsButton = (root: ShadowRoot) =>
    [...root.querySelectorAll('button')].find(
      (button) =>
        button.textContent!.trim() ===
        'Count decisions, sessions and audit events'
    )!;

  it('loads event totals only on demand without replacing the visible feed', async () => {
    fetch.resolves(json(fullActivity()));
    const el = await fixture<BriefingActivity>(
      html`<briefing-activity .data=${leanActivity()}></briefing-activity>`
    );
    const root = el.shadowRoot!;
    expect(root.textContent).to.contain('14 calls');
    expect(root.textContent).not.to.contain('0 sessions');
    expect(root.querySelector('figure.series')).to.exist;
    expect(fetch.called).to.be.false;
    totalsButton(root).click();
    totalsButton(root).click();
    await waitUntil(() => root.textContent!.includes('25 events'));
    expect(root.textContent).to.contain('3 decisions');
    expect(root.textContent).not.to.contain('replacement');
    expect(fetch.callCount).to.equal(1);
    expect(String(fetch.firstCall.args[0])).not.to.include('lean=');
    expect(fetch.firstCall.args[1].headers.has('X-Preloop-Lean-Activity')).to.be
      .false;
    el.data = { ...el.data! };
    await el.updateComplete;
    expect(totalsButton(root)).to.exist;
    expect(root.textContent).not.to.contain('25 events');
    expect(fetch.callCount).to.equal(1);
  });

  it('uses the same cursor to request exact totals on a later page', async () => {
    fetch.onFirstCall().resolves(json(leanActivity()));
    fetch.onSecondCall().resolves(json(fullActivity()));
    const el = await fixture<BriefingActivity>(
      html`<briefing-activity
        .data=${{ ...leanActivity(), next_cursor: 'frozen' }}
      ></briefing-activity>`
    );
    const root = el.shadowRoot!;
    [...root.querySelectorAll('button')]
      .find((b) => b.textContent!.trim() === 'Show more')!
      .click();
    await waitUntil(() => root.textContent!.includes('Previous'));
    totalsButton(root).click();
    await waitUntil(() => root.textContent!.includes('25 events'));
    expect(fetch.callCount).to.equal(2);
    expect(String(fetch.secondCall.args[0])).to.include('cursor=frozen');
    expect(fetch.secondCall.args[1].headers.has('X-Preloop-Lean-Activity')).to
      .be.false;
  });

  it('discards late event totals after a new feed arrives', async () => {
    let finish!: (response: Response) => void;
    fetch.returns(new Promise<Response>((resolve) => (finish = resolve)));
    const el = await fixture<BriefingActivity>(
      html`<briefing-activity .data=${leanActivity()}></briefing-activity>`
    );
    const root = el.shadowRoot!;
    totalsButton(root).click();
    await waitUntil(() => fetch.called);
    el.data = { ...el.data! };
    await el.updateComplete;
    expect(fetch.firstCall.args[1].signal.aborted).to.be.true;
    finish(json(fullActivity()));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(totalsButton(root)).to.exist;
    expect(root.textContent).not.to.contain('25 events');
  });

  it('refreshes without restoring an old activity projection', async () => {
    const cache = new ConsoleReadCache({
      person: 'reader',
      effectivePerson: 'reader',
      account: 'account',
      accessRevision: '1',
      scope: 'report',
    });
    try {
      await cache.read(
        { resource: 'console.briefing.activity', range: '30d', filters: {} },
        async () => activity([item({ id: 'previous' })])
      ).refresh;
      fetch.resolves(json(activity([item({ id: 'shared' })])));
      const read = readSection(cache, 'activity', '30d');
      expect(read.hit).to.be.undefined;
      expect((await read.refresh).items).to.deep.equal([
        item({ id: 'shared' }),
      ]);
      expect(
        fetch.firstCall.args[1].headers.get('X-Preloop-Lean-Activity')
      ).to.equal('1');
    } finally {
      cache.dispose();
    }
  });

  it('gives Activity rows readable height without touching Delivery rows', async () => {
    await loadShoelaceTokens();
    fetch.callsFake(async () => json(activity([item({}), item({ id: 'e2' })])));
    const el = await fixture<BriefingActivity>(
      html`<briefing-activity
        .data=${activity([item({}), item({ id: 'e2' })])}
      ></briefing-activity>`
    );
    await waitUntil(() => el.shadowRoot!.querySelector('.item'), 'rows');
    const row = el.shadowRoot!.querySelector<HTMLElement>('.item')!;
    expect(row.getBoundingClientRect().height).to.be.at.least(40);
    const bar = getComputedStyle(el.shadowRoot!.querySelector('.bar')!);
    expect(parseFloat(bar.marginBottom)).to.be.greaterThan(
      parseFloat(getComputedStyle(document.documentElement).fontSize) * 0.75
    );
    const delivery = document.createElement('briefing-delivery');
    document.body.append(delivery);
    await (delivery as BriefingDelivery).updateComplete;
    const styles = (
      delivery.constructor as typeof BriefingDelivery
    ).elementStyles
      .map((s) => String(s))
      .join('');
    expect(styles).not.to.contain('min-height: 2.5rem');
    delivery.remove();
  });

  it('reads audit facts in the preview and preserves the actual outcome in evidence', async () => {
    const el = await fixture<BriefingActivity>(
      html`<briefing-activity
        .data=${activity([
          item({
            kind: 'audit',
            subject: 'policy_deny',
            status: 'denied',
            agent_name: 'Build agent',
            object_name: 'publish_change',
            audit_id: 'e1',
          }),
          item({
            id: 'e2',
            kind: 'audit',
            subject: 'runtime_session_created',
            actor_name: 'You',
            status: 'created',
          }),
          item({
            id: 'e3',
            kind: 'audit',
            subject: 'audit',
            status: 'success',
          }),
        ])}
      ></briefing-activity>`
    );
    const root = el.shadowRoot!;
    const rows = [...root.querySelectorAll<HTMLButtonElement>('.disclose')];
    expect(rows[0].textContent).to.include(
      'A rule blocked Build agent from calling publish_change'
    );
    expect(rows[1].textContent).to.include('You started a session');
    expect(rows[2].textContent).to.include('Event recorded');
    rows[0].click();
    await el.updateComplete;
    expect(root.querySelector('.evidence a[href^="/console/audit?event=e1"]'))
      .to.exist;
    expect(root.querySelector('.evidence')!.textContent).to.include('Copy id');
    rows[2].click();
    await el.updateComplete;
    expect(root.querySelector('.evidence')!.textContent).not.to.include('ran');
  });

  it('says why a call to a silent server failed, in the words its caller got', async () => {
    const el = await fixture<BriefingActivity>(
      html`<briefing-activity
        .data=${activity([
          item({
            subject: 'find_order',
            status: 'failed',
            unreachable: 'Shop',
          }),
          item({ id: 'other', subject: 'refund', status: 'failed' }),
        ])}
      ></briefing-activity>`
    );
    const root = el.shadowRoot!;
    const rows = [...root.querySelectorAll<HTMLButtonElement>('.disclose')];
    rows[0].click();
    await el.updateComplete;
    const evidence = root.querySelector('.evidence')!;
    expect(evidence.textContent!.replace(/\s+/g, ' ')).to.include(
      "The 'Shop' MCP server is temporarily unavailable, so the 'find_order' tool could not run."
    );
    expect(evidence.querySelector('a[href="/console/tools"]')).to.exist;
    rows[1].click();
    await el.updateComplete;
    expect(root.querySelector('.evidence')!.textContent).not.to.include(
      'unavailable'
    );
  });

  it('folds calls of one tool, expands evidence with links and Copy id, and ends with the record line', async () => {
    const write = sinon.stub().resolves();
    sinon.stub(navigator, 'clipboard').value({ writeText: write });
    const el = await fixture<BriefingActivity>(
      html`<briefing-activity
        .data=${activity([
          item({
            count: 12,
            agent_id: 'a1',
            agent_name: 'Support agent',
            audit_id: 'e1',
          }),
          item({
            id: 'r1',
            kind: 'run',
            status: 'FAILED',
            subject: 'Nightly check',
            execution_id: 'r1',
            flow_id: 'f1',
            estimated_cost: 0.04,
          }),
        ])}
      ></briefing-activity>`
    );
    const root = el.shadowRoot!;
    const first = root.querySelector<HTMLButtonElement>('button.disclose')!;
    expect(first.textContent!.replace(/\s+/g, ' ')).to.contain(
      'Support agent ran jira_search_issues ×12'
    );
    expect(first.getAttribute('aria-expanded')).to.equal('false');
    first.click();
    await el.updateComplete;
    expect(first.getAttribute('aria-expanded')).to.equal('true');
    const evidence = root.querySelector('#ev-e1')!;
    expect(evidence.textContent).to.contain('12 calls, newest first');
    expect(evidence.querySelector('a[href="/console/agents/a1"]')).to.exist;
    expect(
      evidence.querySelector('a[href^="/console/audit?"]')!.getAttribute('href')
    ).to.contain('event=e1');
    evidence.querySelector<HTMLButtonElement>('button.link')!.click();
    expect(write.firstCall.args[0]).to.equal('e1');
    expect(root.textContent).to.contain(
      'Decided approvals, sessions and audit events stay in the record.'
    );
    expect(
      [...root.querySelectorAll('.bar .end a')].map((a) =>
        a.textContent!.trim()
      )
    ).to.deep.equal(['Open audit log']);
    expect(root.querySelector('figure.series')).to.exist;
    // The failed run is marked and keeps its estimated cost.
    expect(root.querySelector('.what.failed')!.textContent).to.contain(
      'Nightly check run failed'
    );
  });

  it('leads with exceptions, folds routine calls and keeps every event', async () => {
    const data = activity([
      item({ id: 'x1', subject: 'Bash' }),
      item({ id: 'x2', subject: 'Read' }),
    ]);
    data.details = {
      ...data.details,
      digest: {
        exceptions: [
          item({
            id: 'd1',
            status: 'denied',
            subject: 'drop_table',
            agent_name: 'Support agent',
            count: 2,
          }),
        ],
        more: 0,
        events: 230,
        routine: [
          {
            agent_id: 'a1',
            agent_name: 'Support agent',
            at,
            calls: 212,
            allowed: 212,
            other: 0,
          },
          {
            agent_id: null,
            agent_name: null,
            at,
            calls: 0,
            allowed: 0,
            other: 6,
          },
        ],
      },
    };
    fetch.callsFake(async () => json(activity([])));
    const el = await fixture<BriefingActivity>(
      html`<briefing-activity .data=${data}></briefing-activity>`
    );
    const root = el.shadowRoot!;
    const lines = () =>
      [...root.querySelectorAll('ul.feed .what')].map((line) =>
        line.textContent!.replace(/\s+/g, ' ').trim()
      );
    expect(lines()).to.deep.equal([
      'Support agent was blocked from calling drop_table ×2',
      'Support agent · 212 calls allowed',
      'Other activity · 6 events',
    ]);
    const every = root.querySelector<HTMLButtonElement>('button.every')!;
    expect(every.getAttribute('aria-expanded')).to.equal('false');
    every.click();
    await el.updateComplete;
    expect(every.getAttribute('aria-expanded')).to.equal('true');
    expect(lines()).to.have.length(5);
    // See failures on the closed row lands on the failures, not the digest.
    await el.showFailures();
    await waitUntil(() => fetch.called);
    expect(String(fetch.firstCall.args[0])).to.contain('filter=errors');
    expect(Boolean(root.querySelector('button.every'))).to.equal(false);
  });

  it('filters by kind and agent with one read for chart and list together', async () => {
    fetch.callsFake(async () =>
      json(activity([item({ id: 'x', subject: 'filtered_tool' })]))
    );
    const el = await fixture<BriefingActivity>(
      html`<briefing-activity
        .data=${activity([
          item({ agent_id: 'a1', agent_name: 'Support agent' }),
        ])}
      ></briefing-activity>`
    );
    const root = el.shadowRoot!;
    const kind = root.querySelector<HTMLSelectElement>(
      'select[aria-label="Kind"]'
    )!;
    kind.value = 'tool';
    kind.dispatchEvent(new Event('change'));
    await waitUntil(() => root.textContent!.includes('filtered_tool'));
    const agent = root.querySelector<HTMLSelectElement>(
      'select[aria-label="Agent"]'
    )!;
    agent.value = 'a1';
    agent.dispatchEvent(new Event('change'));
    await waitUntil(() => fetch.callCount === 2);
    const url = new URL(String(fetch.lastCall.args[0]), location.origin);
    expect(url.pathname).to.contain('/console/briefing/activity');
    expect(url.searchParams.get('kind')).to.equal('tool');
    expect(url.searchParams.get('agent_id')).to.equal('a1');
    expect(fetch.lastCall.args[1].headers.has('X-Preloop-Lean-Activity')).to.be
      .false;
  });

  it('counts failed runs as errors, in the totals and the chart', async () => {
    const failed = (extra: object) =>
      activity([item({ kind: 'run' })], {
        details: {
          counts: { calls: 0, errors: 0, work: 0, total: 20, ...extra },
          histogram: {
            calls: [0, 0],
            errors: [0, null],
            work: [0, 0],
            failed_runs: [5, 15],
          },
        },
      });
    fetch.callsFake(async () => json(failed({ failed_runs: 20 })));
    const el = await fixture<BriefingActivity>(
      html`<briefing-activity
        .data=${failed({ failed_runs: 20 })}
      ></briefing-activity>`
    );
    const root = el.shadowRoot!;
    expect(root.querySelector('.bar .meta')!.textContent).to.contain(
      '20 errors (20 failed runs)'
    );
    const show = root.querySelector<HTMLSelectElement>(
      'select[aria-label="Show"]'
    )!;
    show.value = 'errors';
    show.dispatchEvent(new Event('change'));
    await waitUntil(() =>
      root
        .querySelector('figure.series title')
        ?.textContent?.includes('Errors 5')
    );
    expect(
      root.querySelectorAll('figure.series title')[1].textContent
    ).to.contain('Errors 15');
  });

  it('offers Clear filters when nothing matches', async () => {
    fetch.callsFake(async () => json(activity([])));
    const el = await fixture<BriefingActivity>(
      html`<briefing-activity
        .data=${activity([item({})])}
      ></briefing-activity>`
    );
    const root = el.shadowRoot!;
    const show = root.querySelector<HTMLSelectElement>(
      'select[aria-label="Show"]'
    )!;
    show.value = 'errors';
    show.dispatchEvent(new Event('change'));
    await waitUntil(() => root.textContent!.includes('Clear filters'));
    [...root.querySelectorAll('button')]
      .find((b) => b.textContent!.includes('Clear filters'))!
      .click();
    await el.updateComplete;
    expect(root.textContent).to.contain('jira_search_issues');
  });

  it('pages on with the cursor and starts over on a stale continuation', async () => {
    fetch
      .onFirstCall()
      .resolves(
        json(activity([item({ id: 'n2', subject: 'next_page_tool' })]))
      );
    const el = await fixture<BriefingActivity>(
      html`<briefing-activity
        .data=${activity([item({})], { next_cursor: 'cur1' })}
      ></briefing-activity>`
    );
    const root = el.shadowRoot!;
    [...root.querySelectorAll('button')]
      .find((b) => b.textContent!.trim() === 'Show more')!
      .click();
    await waitUntil(() => root.textContent!.includes('next_page_tool'));
    expect(
      new URL(
        String(fetch.firstCall.args[0]),
        location.origin
      ).searchParams.get('cursor')
    ).to.equal('cur1');
    expect(
      fetch.firstCall.args[1].headers.get('X-Preloop-Lean-Activity')
    ).to.equal('1');
  });

  it('says personal activity is personal and hides the account audit links', async () => {
    const data = activity([item({})]);
    (data.details as { personal: boolean }).personal = true;
    const el = await fixture<BriefingActivity>(
      html`<briefing-activity .data=${data}></briefing-activity>`
    );
    expect(el.shadowRoot!.textContent).to.contain('Only your activity');
    expect(el.shadowRoot!.querySelector('a[href="/console/audit"]')).to.equal(
      null
    );
  });

  const delivery = (extra: Record<string, unknown> = {}) =>
    ({
      ...base,
      section: 'delivery',
      unit: 'outputs',
      headline: 3,
      prior: 2,
      series: [1, 2],
      details: {
        counts: { review: 2, pull_request: 1 },
        prior_counts: { review: 1, pull_request: 1 },
        can_view_report: true,
        attributed: 2,
        total: 3,
        per_output_usd: null,
      },
      items: [
        {
          id: 'o1',
          kind: 'review',
          at,
          subject: 'example/api#12',
          definition_id: null,
          action: 'posted',
          execution_id: 'r1',
        },
      ],
      ...extra,
    }) as unknown as BriefingSection;

  it('shows counts with their change, unknown cost, recent outputs, report and Manage delivery', async () => {
    const el = await fixture<BriefingDelivery>(
      html`<briefing-delivery
        .data=${delivery()}
        .manageHref=${'/console/delivery'}
      ></briefing-delivery>`
    );
    const root = el.shadowRoot!;
    const text = root.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('+50% vs the previous 30d');
    expect(text).to.contain('2 reviews (+100% vs the previous 30d)');
    expect(text).to.contain('Cost per output unknown');
    expect(text).to.contain('Cost known for 2 of 3');
    expect(text).to.contain('Cost unknown');
    expect(
      root.querySelector('a[href="/console/runs/r1"]')!.textContent
    ).to.equal('example/api#12');
    // One link per section: the report is one step from Manage delivery.
    expect(
      [...root.querySelectorAll('.bar .end a')].map((a) => a.textContent)
    ).to.deep.equal(['Manage delivery']);
  });

  it('names and links defined outputs, and explains missing cost once', async () => {
    const shown = (id: string, extra: Record<string, unknown>) => ({
      id,
      kind: 'pull_request',
      at,
      subject: 'Pull request',
      definition_id: null,
      action: 'merged',
      ...extra,
    });
    const url = 'https://github.com/example/api/pull/42';
    const data = delivery();
    const el = await fixture<BriefingDelivery>(
      html`<briefing-delivery
        .data=${{
          ...data,
          details: {
            ...data.details,
            revision: 1,
            attributed: 0,
            total: 3,
            per_review_usd: 0.4,
          },
          items: [
            shown('o1', { subject: 'example/api#42', pull_request: url }),
            shown('o2', {
              kind: 'approval',
              subject: 'Request',
              action: 'approved',
              approval_id: 'a1',
            }),
            shown('o3', { kind: 'issue', subject: 'EX-7', action: 'closed' }),
          ],
        }}
      ></briefing-delivery>`
    );
    const root = el.shadowRoot!;
    const links = [...root.querySelectorAll('.what > a')].map((a) => [
      a.textContent,
      a.getAttribute('href'),
    ]);
    expect(links).to.deep.equal([
      [
        'example/api#42',
        '/console/spend?group=pull_request&pr=' + encodeURIComponent(url),
      ],
      ['Request', '/console/approval/a1'],
    ]);
    const text = root.textContent!.replace(/\s+/g, ' ');
    expect(text).to.contain('EX-7');
    expect(text).to.contain('Cost per review $0.40 est.');
    expect(text).to.contain('Cost known for 0 of 3 outputs.');
    expect(text.split('No output here has a cost')).to.have.length(2);
    expect(text).to.not.contain('Cost unknown');
    expect(
      root
        .querySelector('[data-testid="output-coverage"] a')
        ?.getAttribute('href')
    ).to.equal('/console/reports/delivery');
  });

  it('gives readers a definition link and keeps recorded outputs separate', async () => {
    fetch.callsFake(async () => json(delivery()));
    const data = delivery({
      headline: 0,
      items: [],
      details: { counts: {}, can_view_definition: true, revision: 0 },
    });
    const el = await fixture<BriefingDelivery>(
      html`<briefing-delivery .data=${data}></briefing-delivery>`
    );
    const root = el.shadowRoot!;
    expect(
      root.querySelector('a[href="/console/delivery"]')?.textContent
    ).to.equal('View definition');
    expect(root.textContent).not.to.contain('Manage delivery');
    const select = root.querySelector<HTMLSelectElement>(
      '[aria-label="Delivery measure"]'
    )!;
    select.value = 'recorded';
    select.dispatchEvent(new Event('change'));
    await waitUntil(() => root.querySelector('a[href="/console/runs/r1"]'));
    expect(String(fetch.firstCall.args[0])).to.include('measure=recorded');
    select.value = 'definition';
    select.dispatchEvent(new Event('change'));
    await el.updateComplete;
    expect(root.querySelector('a[href="/console/runs/r1"]')).to.be.null;
  });

  it('filters outputs by kind', async () => {
    fetch.callsFake(async () => json(delivery({ headline: 1 })));
    const el = await fixture<BriefingDelivery>(
      html`<briefing-delivery .data=${delivery()}></briefing-delivery>`
    );
    const select = el.shadowRoot!.querySelector<HTMLSelectElement>(
      'select[aria-label="Output"]'
    )!;
    select.value = 'review';
    select.dispatchEvent(new Event('change'));
    await waitUntil(() => fetch.called);
    expect(
      new URL(
        String(fetch.firstCall.args[0]),
        location.origin
      ).searchParams.get('kind')
    ).to.equal('review');
  });

  it('offers the shared session window and filters outputs by definition', async () => {
    const el = await fixture<BriefingActivity>(
      html`<briefing-activity
        .data=${activity([item({ kind: 'session', case_id: 's1' })])}
      ></briefing-activity>`
    );
    el.shadowRoot!.querySelector<HTMLButtonElement>('button.disclose')!.click();
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('a[href*="window=1"]')).to.exist;
    const data = delivery();
    data.details.outcomes = { o1: 3 };
    fetch.resolves(json(data));
    const outputs = await fixture<BriefingDelivery>(
      html`<briefing-delivery .data=${data}></briefing-delivery>`
    );
    const select = outputs.shadowRoot!.querySelector<HTMLSelectElement>(
      'select[aria-label="Output"]'
    )!;
    select.value = 'outcome:o1';
    select.dispatchEvent(new Event('change'));
    await waitUntil(() => fetch.called);
    expect(String(fetch.firstCall.args[0])).to.include('outcome_id=o1');
  });
  it('does not present a previous selection under a failed filter', async () => {
    fetch.callsFake(async () => json({}, 503));
    const el = await fixture<BriefingActivity>(
      html`<briefing-activity
        .data=${activity([item({})])}
      ></briefing-activity>`
    );
    const root = el.shadowRoot!;
    const kind = root.querySelector<HTMLSelectElement>(
      'select[aria-label="Kind"]'
    )!;
    kind.value = 'session';
    kind.dispatchEvent(new Event('change'));
    await waitUntil(() => root.querySelector('[role=alert]'));
    expect(root.querySelectorAll('figure.series')).to.have.length(0);
    expect(root.textContent).not.to.contain('14 calls');
  });
  it('keeps the open evidence in place until the reader accepts a prepend', async () => {
    const first = item({ id: 'first' });
    const el = await fixture<BriefingActivity>(
      html`<briefing-activity .data=${activity([first])}></briefing-activity>`
    );
    const root = el.shadowRoot!;
    const toggle = root.querySelector<HTMLButtonElement>('.disclose')!;
    toggle.focus();
    toggle.click();
    await el.updateComplete;
    el.data = activity([
      item({ id: 'new' }),
      first,
    ]) as unknown as typeof el.data;
    await el.updateComplete;
    expect(root.querySelector('li')?.dataset.event).to.equal('first');
    expect(root.activeElement === toggle).to.equal(true);
    const newest = Array.from(root.querySelectorAll('button')).find((b) =>
      b.textContent!.includes('New activity')
    )!;
    newest.click();
    await el.updateComplete;
    expect(root.querySelector('li')?.dataset.event).to.equal('new');
  });

  it('pages distinct outputs without appending to the visible preview', async () => {
    fetch.resolves(
      json(
        delivery({
          items: [{ id: 'o2', kind: 'review', subject: 'Older review', at }],
        })
      )
    );
    const el = await fixture<BriefingDelivery>(
      html`<briefing-delivery
        .data=${delivery({ next_cursor: 'next-output' })}
      ></briefing-delivery>`
    );
    const root = el.shadowRoot!;
    const button = (label: string) =>
      [...root.querySelectorAll('button')].find((b) =>
        b.textContent!.includes(label)
      )!;
    button('Show more').click();
    await waitUntil(() => root.textContent!.includes('Older review'));
    expect(root.querySelectorAll('li')).to.have.length(1);
    expect(String(fetch.firstCall.args[0])).to.include('cursor=next-output');
    button('Previous').click();
    await el.updateComplete;
    expect(root.textContent).to.contain('example/api#12');
  });

  it('continues a filtered read with the same agent and expires a refused selection', async () => {
    fetch.onFirstCall().resolves(
      json(
        activity(
          [
            item({
              subject: 'matched',
              agent_id: 'a1',
              agent_name: 'Example',
            }),
          ],
          { next_cursor: 'c1' }
        )
      )
    );
    fetch.onSecondCall().resolves(json({}, 403));
    const el = await fixture<BriefingActivity>(
      html`<briefing-activity
        .data=${activity([item({ agent_id: 'a1', agent_name: 'Example' })])}
      ></briefing-activity>`
    );
    const root = el.shadowRoot!;
    const select = root.querySelector<HTMLSelectElement>('[aria-label=Agent]')!;
    select.value = 'a1';
    select.dispatchEvent(new Event('change'));
    await waitUntil(() => root.textContent!.includes('matched'));
    Array.from(root.querySelectorAll('button'))
      .find((b) => b.textContent!.includes('Show more'))!
      .click();
    await waitUntil(() => root.querySelector('[role=alert]') != null);
    expect(String(fetch.lastCall.args[0])).to.include('agent_id=a1');
    expect(root.textContent).not.to.contain('matched');
  });

  it('lets the reader choose a named agent outside the first events without a bulk read', async () => {
    fetch.onFirstCall().resolves(
      json({
        ...base,
        section: 'inventory',
        details: { tab: 'agents' },
        items: [{ id: 'a2', name: 'Other worker' }],
      })
    );
    fetch
      .onSecondCall()
      .resolves(
        json(activity([item({ agent_id: 'a2', agent_name: 'Other worker' })]))
      );
    const el = await fixture<BriefingActivity>(
      html`<briefing-activity
        .agentCount=${10000}
        .data=${activity([item({})])}
      ></briefing-activity>`
    );
    const root = el.shadowRoot!;
    const select = root.querySelector<HTMLSelectElement>('[aria-label=Agent]')!;
    select.value = ':more';
    select.dispatchEvent(new Event('change'));
    await waitUntil(() => root.textContent!.includes('Other worker'));
    expect(String(fetch.firstCall.args[0])).to.include('inventory/page?');
    expect(String(fetch.firstCall.args[0])).to.include('limit=50');
    select.value = 'a2';
    select.dispatchEvent(new Event('change'));
    await waitUntil(() => fetch.calledTwice);
    expect(String(fetch.lastCall.args[0])).to.include('agent_id=a2');
  });
  it('identifies sessions by the reported herdr tab alone', async () => {
    const el = await fixture<BriefingActivity>(
      html`<briefing-activity
        .data=${activity([item({ kind: 'session', case_id: 's1', terminal_location: { multiplexer: 'herdr', tab_label: 'Build checks' } })])}
      ></briefing-activity>`
    );
    expect(el.shadowRoot!.querySelector('li')!.textContent).to.contain(
      'Build checks'
    );
  });
  it('discards a stale continuation and asks for a fresh first page', async () => {
    fetch.resolves(json({}, 409));
    const refresh = sinon.spy();
    const el = await fixture<BriefingActivity>(
      html`<briefing-activity
        .data=${activity([item({})], { next_cursor: 'expired' })}
        @refresh-feed=${refresh}
      ></briefing-activity>`
    );
    Array.from(el.shadowRoot!.querySelectorAll('button'))
      .find((b) => b.textContent!.includes('Show more'))!
      .click();
    await waitUntil(() => refresh.calledOnce);
    expect(el.shadowRoot!.querySelectorAll('li')).to.have.length(0);
  });
  it('restores a history visit only inside the same authorized session', async () => {
    const original = location.href;
    const previous = history.state;
    const setReader = (revision: string) =>
      setConsoleSession({
        enabled: true,
        permissions: [],
        cache: new ConsoleReadCache({
          scope: 'one',
          person: 'p',
          effectivePerson: 'p',
          account: 'a',
          accessRevision: revision,
        }),
      });
    const mount = () =>
      fixture<BriefingActivity>(
        html`<briefing-activity
          .data=${activity([item({})])}
        ></briefing-activity>`
      );
    try {
      history.replaceState({}, '', '/console');
      setReader('1');
      fetch.callsFake(async () =>
        json(activity([item({ subject: 'matched_tool' })]))
      );
      const el = await mount();
      const kind =
        el.shadowRoot!.querySelector<HTMLSelectElement>('[aria-label=Kind]')!;
      kind.value = 'tool';
      kind.dispatchEvent(new Event('change'));
      await waitUntil(() =>
        el.shadowRoot!.textContent!.includes('matched_tool')
      );
      el.shadowRoot!.querySelector<HTMLButtonElement>('.disclose')!.click();
      await el.updateComplete;
      el.remove();
      expect(Object.keys(history.state)).to.deep.equal(['briefingVisit']);
      const back = await mount();
      await waitUntil(
        () =>
          back.shadowRoot!.querySelector('.disclose[aria-expanded=true]') !=
          null
      );
      expect(
        back.shadowRoot!.querySelector<HTMLSelectElement>('[aria-label=Kind]')!
          .value
      ).to.equal('tool');
      setReader('2');
      back.remove();
      const next = await mount();
      expect(
        next.shadowRoot!.querySelector<HTMLSelectElement>('[aria-label=Kind]')!
          .value
      ).to.equal('');
      expect(next.shadowRoot!.textContent).not.to.include('matched_tool');
    } finally {
      history.replaceState(previous, '', original);
      setConsoleSession(null);
    }
  });
});
