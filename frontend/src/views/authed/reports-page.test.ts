import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession } from '../../console-session';
import {
  mockApi,
  signInForTest,
  type MockApi,
  type MockRoute,
  type RecordedCall,
} from '../../test-helpers/capability-api';
import { csvCell } from './delivery-report-view';
import './delivery-reports-view';
import { weekName } from './delivery-reports-view';
import './governance-view';
import type { GovernanceView } from './governance-view';
import './settings/compliance-view';

const path = '/api/v1/delivery-reports';
const dates = { from: '2026-12-07', to: '2026-12-14' };
const items = Array.from({ length: 50 }, (_, i) => ({
  id: String(i),
  window: dates,
  projects: ['example/' + 'project'.repeat(16)],
  shipped: 1,
  status: 'SUCCEEDED',
}));
const schedules = {
  self: 'self',
  email: false,
  projects: ['example/api'],
  members: [],
  schedules: [],
  receipts: [],
  failing: [],
};
const weeks: MockRoute[] = [
  {
    path: path + '/page',
    method: 'POST',
    body: { items, nextCursor: 'second' },
  },
  { path: path + '/count', method: 'POST', body: { matched: 500, total: 500 } },
  { path: path + '/schedules', body: schedules },
];
function button(root: ShadowRoot, text: string): HTMLElement {
  const result = Array.from(
    root.querySelectorAll<HTMLElement>('sl-button,button')
  ).find((b) => b.textContent?.trim() === text);
  if (!result) throw Error('Missing button ' + text);
  return result;
}
describe('Reports in the new frame', () => {
  let api: MockApi;
  let cache: ConsoleReadCache;
  function setup(
    routes: MockRoute[],
    permissions: string[] | null = null
  ): void {
    signInForTest();
    cache = new ConsoleReadCache({
      person: 'operator',
      effectivePerson: 'operator',
      account: 'account',
      scope: 'account',
      accessRevision: '1',
    });
    setConsoleSession({ enabled: true, permissions, cache });
    api = mockApi({ routes, capabilities: ['governance_review'] });
  }
  afterEach(() => {
    api.restore();
    setConsoleSession(null);
    history.replaceState({}, '', '/');
    localStorage.removeItem('preloop.delivery_reports.view_mode');
  });
  for (const width of [390, 820, 1280, 1440])
    it(
      'windows delivery at ' + width + ' and isolates access loss',
      async () => {
        await setViewport({ width, height: 844 });
        setup(weeks);
        const el = await fixture(
          html`<delivery-reports-view></delivery-reports-view>`
        );
        const root = el.shadowRoot!;
        await waitUntil(() => root.textContent?.includes('500 results'));
        const rows = root
          .querySelector('console-windowed-list')!
          .shadowRoot!.querySelectorAll('tr.data');
        expect(rows.length).greaterThan(0).and.lessThan(50);
        expect(el.scrollWidth).to.be.at.most(width);
        expect(api.callsTo(path + '/page')[0].search).to.contain('limit=50');
        expect(api.callsTo(path + '/count')).to.have.length(1);
        expect(
          root.querySelectorAll('sl-button[variant=primary]')
        ).to.have.length(1);
        button(root, 'Schedule report').click();
        await waitUntil(() => root.querySelector('dialog[open]'));
        const dialog = root.querySelector('dialog')!;
        expect(
          dialog.querySelector('input[type=time]')?.getAttribute('type')
        ).to.equal('time');
        if (width < 768)
          expect(dialog.getBoundingClientRect().width).to.equal(width);
        cache.dispose();
        await waitUntil(() => root.textContent?.includes('An admin can grant'));
        expect(root.querySelector('dialog')).to.equal(null);
        expect(root.querySelector('console-windowed-list')).to.equal(null);
      }
    );
  it('never shows the flow of a failed week as its repository', async () => {
    const week = (id: string, extra: object) => ({
      ...items[0],
      id,
      projects: [],
      flow_id: 'flow-1',
      flow_name: 'Delivery Report',
      status: 'FAILED',
      report_status: 'error',
      ...extra,
    });
    setup([
      {
        path: path + '/page',
        method: 'POST',
        body: {
          items: [
            week('known', { targeted_repositories: 12 }),
            week('unknown', { targeted_repositories: null }),
          ],
          nextCursor: null,
        },
      },
      ...weeks.slice(1),
    ]);
    const el = await fixture(
      html`<delivery-reports-view></delivery-reports-view>`
    );
    const list = await waitUntil(() => {
      const found = el.shadowRoot!.querySelector('console-windowed-list');
      return found?.shadowRoot?.querySelectorAll('tr.data').length === 2;
    }).then(
      () => el.shadowRoot!.querySelector('console-windowed-list')!.shadowRoot!
    );
    const [known, unknown] = list.querySelectorAll('tr.data');
    expect(known.textContent).to.contain('12 repositories targeted');
    expect(unknown.textContent).to.contain('No repository data');
    for (const row of [known, unknown])
      expect(
        row.querySelector('.fact:nth-child(3)')!.textContent
      ).not.to.contain('Delivery Report');
    known.querySelector<HTMLElement>('.action button')!.click();
    await waitUntil(() =>
      list.querySelector('a[href="/console/flows/flow-1"]')
    );
  });
  for (const [name, extra, words] of [
    [
      'a flow',
      { flow: { id: 'flow-1', name: 'Weekly delivery' } },
      'Scheduled by the flow Weekly delivery.',
    ],
    [
      'other people',
      { others: true },
      'A weekly report is scheduled for other people.',
    ],
  ] as const)
    it(`does not deny a schedule kept by ${name}`, async () => {
      setup([
        { path: path + '/page', method: 'POST', body: { items: [] } },
        {
          path: path + '/count',
          method: 'POST',
          body: { matched: 0, total: 0 },
        },
        { path: path + '/schedules', body: { ...schedules, ...extra } },
      ]);
      const el = await fixture(
        html`<delivery-reports-view></delivery-reports-view>`
      );
      const root = el.shadowRoot!;
      await waitUntil(
        () =>
          root.querySelector('view-header')?.getAttribute('description') ===
          words
      );
      expect(
        root.querySelector('[data-report-flow]')?.getAttribute('href') ?? null
      ).to.equal('flow' in extra ? '/console/flows/flow-1' : null);
    });
  for (const width of [390, 1440])
    it(`shows the account card in place at ${width} px, not on its way up`, async () => {
      await setViewport({ width, height: 844 });
      let answer!: (body: unknown) => void;
      const body = new Promise((resolve) => (answer = resolve));
      setup([
        { path: path + '/page', method: 'POST', body: () => body },
        {
          path: path + '/count',
          method: 'POST',
          body: { matched: 0, total: 0 },
        },
        { path: path + '/schedules', body: schedules },
      ]);
      const el = await fixture(
        html`<delivery-reports-view></delivery-reports-view>`
      );
      const root = el.shadowRoot!;
      const shown = () =>
        !!root.querySelector('aside') &&
        getComputedStyle(root.querySelector('aside')!).display !== 'none';
      await waitUntil(() => root.querySelector('console-windowed-list'));
      expect(shown()).to.equal(width > 767);
      answer({ items: [] });
      await waitUntil(() =>
        root.textContent?.includes('A weekly report brings')
      );
      expect(shown()).to.equal(true);
      expect(root.textContent).not.to.contain('Loading cost');
    });
  it('says the pitch once when no week and no schedule exist', async () => {
    setup([
      { path: path + '/page', method: 'POST', body: { items: [] } },
      { path: path + '/count', method: 'POST', body: { matched: 0, total: 0 } },
      { path: path + '/schedules', body: schedules },
    ]);
    const el = await fixture(
      html`<delivery-reports-view></delivery-reports-view>`
    );
    const root = el.shadowRoot!;
    const pitch = 'A weekly report brings delivery and cost together.';
    await waitUntil(() => root.textContent?.includes(pitch));
    const header = root.querySelector('view-header')!;
    expect(header.getAttribute('description')).to.equal(
      'No weekly report is scheduled.'
    );
    expect(root.textContent!.split(pitch).length - 1).to.equal(1);
  });

  it('does not say nothing is scheduled over a failed scheduled week (#3357)', async () => {
    setup([
      {
        path: path + '/page',
        method: 'POST',
        body: { items: [{ ...items[0], status: 'FAILED' }] },
      },
      { path: path + '/count', method: 'POST', body: { matched: 1, total: 1 } },
      {
        path: path + '/schedules',
        body: {
          ...schedules,
          failing: [
            { reason: 'The last week failed.', latest_execution_id: '0' },
          ],
        },
      },
    ]);
    const el = await fixture(
      html`<delivery-reports-view></delivery-reports-view>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() =>
      root
        .querySelector('view-header')
        ?.getAttribute('description')
        ?.includes('earlier schedule')
    );
    expect(weekName('2026-12-07', '2026-12-14')).to.equal(
      '7 Dec 2026 to 14 Dec 2026'
    );
    expect(weekName('2026-12-07', null)).to.equal('Week of 7 Dec 2026');
  });

  it('previews the wall time and scope before sending the reviewed version', async () => {
    const post: MockRoute = {
      path: path + '/schedules',
      method: 'POST',
      body: (call: RecordedCall) => ({
        review: 'version',
        recipients: [{ id: 'self', name: 'You', scope: 'example/api' }],
        next_at: '2026-12-21T09:00:00+00:00',
        ...((call.body as { review: string }).review
          ? { id: 'saved', revision: 1 }
          : {}),
      }),
    };
    setup([...weeks, post]);
    const root = (
      await fixture(html`<delivery-reports-view></delivery-reports-view>`)
    ).shadowRoot!;
    await waitUntil(() => root.textContent?.includes('500 results'));
    button(root, 'Schedule report').click();
    await waitUntil(() => root.querySelector('dialog[open]'));
    button(root, 'Review schedule').click();
    await waitUntil(() => root.textContent?.includes('What this allows'));
    expect(api.callsTo(path + '/schedules', 'POST')[0].body).to.deep.include({
      weekday: 0,
      at: '09:00',
      zone: 'UTC',
      email: false,
    });
    root.querySelector<HTMLElement>('dialog sl-button')!.click();
    await waitUntil(() => root.textContent?.includes('Could not verify yet'));
    expect(api.callsTo(path + '/schedules', 'POST')[1].body).to.deep.include({
      review: 'version',
    });
  });
  it('brings the refusal of a schedule into view with the way on', async () => {
    await setViewport({ width: 1440, height: 600 });
    setup([
      ...weeks,
      {
        path: path + '/schedules',
        method: 'POST',
        status: 422,
        body: {
          detail: 'Connect a project with a delivery report flow first.',
        },
      },
    ]);
    const root = (
      await fixture(html`<delivery-reports-view></delivery-reports-view>`)
    ).shadowRoot!;
    await waitUntil(() => root.textContent?.includes('500 results'));
    button(root, 'Schedule report').click();
    await waitUntil(() => root.querySelector('dialog[open]'));
    button(root, 'Review schedule').click();
    await waitUntil(
      () => (root as ShadowRoot).activeElement?.getAttribute('role') === 'alert'
    );
    const alert = root.querySelector<HTMLElement>('dialog [role=alert]')!;
    expect(alert.querySelector('a')!.getAttribute('href')).to.equal(
      '/console/flows/new'
    );
    const body = root.querySelector('.dialog-body')!.getBoundingClientRect();
    expect(alert.getBoundingClientRect().bottom).to.be.at.most(body.bottom + 1);
  });
  it('keeps selection on regional failure and permits retry', async () => {
    const read: MockRoute = { ...weeks[0], status: 500 };
    setup([read, ...weeks.slice(1)]);
    const root = (
      await fixture(html`<delivery-reports-view></delivery-reports-view>`)
    ).shadowRoot!;
    await waitUntil(() => root.textContent?.includes('Could not load'));
    read.status = 200;
    button(root, 'Retry').click();
    await waitUntil(() => root.querySelector('console-windowed-list'));
    expect(api.callsTo(path + '/count')).to.have.length(1);
  });
  it('hides compliance controls without both rights', async () => {
    setup([], ['view_agents']);
    const root = (await fixture(html`<compliance-view></compliance-view>`))
      .shadowRoot!;
    expect(root.textContent).to.contain('An admin can grant');
    expect(root.querySelector('sl-button[variant=primary]')).to.equal(null);
    expect(api.callsTo(/compliance-checks/)).to.have.length(0);
  });
  it('checks one revision and verifies that the denominator agrees', async () => {
    let saved = false;
    const base = '/api/v1/compliance-checks';
    setup([
      {
        path: base,
        body: () => ({
          id: saved ? 'check' : null,
          history: [],
          facts: { eligible: 8 },
          rules: { 'Device reporting': 1 },
          enabled: true,
        }),
      },
      {
        path: base,
        method: 'POST',
        body: () => {
          saved = true;
          return { id: 'check', eligible: 8 };
        },
      },
      {
        path: base + '/page',
        method: 'POST',
        body: { items: [], nextCursor: null },
      },
      { path: base + '/count', method: 'POST', body: { matched: 0, total: 0 } },
    ]);
    const root = (await fixture(html`<compliance-view></compliance-view>`))
      .shadowRoot!;
    await waitUntil(() => root.textContent?.includes('Run a check to see'));
    // What Classic showed on this page is named, not behind a vague link.
    const link = (words: string) =>
      [...root.querySelectorAll('a')]
        .find((item) => item.textContent?.includes(words))
        ?.getAttribute('href');
    expect(link('Agent types')).to.contain('#agent-types');
    expect(link('Decision history and its CSV')).to.contain('#decisions');
    button(root, 'Run check').click();
    await waitUntil(() => root.querySelector('dialog[open]'));
    button(root, 'Review check').click();
    await waitUntil(
      () =>
        root.textContent?.includes('Review check') &&
        root.textContent?.includes('Revision 1')
    );
    root.querySelector<HTMLElement>('dialog sl-button')!.click();
    await waitUntil(() => root.textContent?.includes('8 eligible devices'));
    expect(api.callsTo(base, 'POST')[0].body).to.deep.equal({
      rules: { 'Device reporting': 1 },
    });
  });
  it('keeps personal unsubscribe reachable without loading findings', async () => {
    history.replaceState(
      {},
      '',
      '/console/reports/weekly-review?unsubscribe=weekly-report'
    );
    setup([]);
    const root = (await fixture(html`<governance-view></governance-view>`))
      .shadowRoot!;
    expect(root.textContent).to.contain('Stop my weekly emails');
    expect(api.callsTo(/weekly-findings/)).to.have.length(0);
  });
  it('offers later owners independently of loaded findings', async () => {
    const path = '/api/v1/weekly-findings';
    setup([
      {
        path: path + '/owners',
        body: (call: RecordedCall) =>
          call.search.includes('cursor=next')
            ? {
                items: [{ id: 'later', name: 'Later member' }],
                nextCursor: null,
              }
            : {
                items: [{ id: 'first', name: 'First member' }],
                nextCursor: 'next',
              },
      },
      {
        path: path + '/page',
        method: 'POST',
        body: {
          items: [
            {
              id: 'example',
              title: 'Review coverage',
              week: '2026-12-07',
              kind: 'anomaly',
              category: 'price_gap',
              severity: 'low',
              state: 'Open',
              user_id: 'first',
              user_name: 'First member',
            },
          ],
          nextCursor: 'more',
        },
      },
      {
        path: path + '/count',
        method: 'POST',
        body: { matched: 51, total: 51 },
      },
    ]);
    const el = await fixture(html`<governance-view></governance-view>`);
    const root = el.shadowRoot!;
    await waitUntil(() => root.textContent?.includes('More owners'));
    button(root, 'More owners').click();
    await waitUntil(() =>
      root.querySelector('[aria-label=Owner] option[value=later]')
    );
    const owner = root.querySelector<HTMLSelectElement>('[aria-label=Owner]')!;
    owner.value = 'later';
    owner.dispatchEvent(new Event('change'));
    await waitUntil(() =>
      api
        .callsTo(path + '/page')
        .some((c) => (c.body as Record<string, unknown>).user_id === 'later')
    );
    expect(root.querySelector('[aria-label=Owner]')!.textContent).to.include(
      'First member'
    );
  });
  it('links a price gap to the exact editor and back to the finding', async () => {
    setup([
      {
        path: '/api/v1/features',
        body: {
          features: { governance_review: true, model_price_overrides: true },
        },
      },
      {
        path: '/api/v1/weekly-findings/finding-1',
        body: {
          id: 'finding-1',
          title: 'Missing rate',
          kind: 'anomaly',
          category: 'price_gap',
          severity: 'low',
          created_at: '2026-12-14',
          session_ids: [],
          history: [],
          evidence: [
            { source: 'usage', excerpt: 'No price', ai_model_id: 'model-1' },
          ],
        },
      },
    ]);
    const el = document.createElement('governance-view') as GovernanceView;
    el.onBeforeEnter({ params: { findingId: 'finding-1' } });
    document.body.append(el);
    try {
      await waitUntil(() =>
        el.shadowRoot?.querySelector('a[href*="pricing=edit"]')
      );
      const link = new URL(
        el.shadowRoot!.querySelector<HTMLAnchorElement>(
          'a[href*="pricing=edit"]'
        )!.href
      );
      expect(link.pathname).to.equal('/console/models/model-1');
      expect(link.searchParams.get('back')).to.equal(
        '/console/reports/weekly-review/findings/finding-1'
      );
    } finally {
      el.remove();
    }
  });
  it('retains the reason across a stale decision and checks the new receipt', async () => {
    const path = '/api/v1/weekly-findings/finding-1';
    const row = {
      id: 'finding-1',
      title: 'Review coverage',
      category: 'unapproved_tool',
      severity: 'medium',
      kind: 'violation',
      state: 'Open',
      created_at: '2026-12-14',
      week: '2026-12-07',
      revision: 'v1',
      suggestion: 'Check the rule.',
      session_ids: [],
      evidence: [{ source: '', excerpt: 'Evidence unavailable' }],
      history: [] as object[],
    };
    const decide: MockRoute = {
      path: path + '/decisions',
      method: 'POST',
      status: 409,
      body: () => {
        if (row.revision === 'v1') {
          row.revision = 'v2';
          row.state = 'Reviewed';
          return { detail: 'Review the change again.' };
        }
        row.revision = 'v3';
        row.state = 'Open';
        row.history.push({
          decision: 'reopen',
          reviewer: 'member',
          at: row.created_at,
          reason: 'Needs another look.',
        });
        return { revision: 'v3' };
      },
    };
    setup([{ path, body: () => row }, decide]);
    const el = document.createElement('governance-view') as GovernanceView;
    el.onBeforeEnter({ params: { findingId: 'finding-1' } });
    document.body.append(el);
    try {
      const root = el.shadowRoot!;
      await waitUntil(() => root.textContent?.includes('Evidence unavailable'));
      button(root, 'Review finding').click();
      await waitUntil(() => root.querySelector('dialog[open]'));
      button(root, 'Review decision').click();
      await waitUntil(() => root.querySelector('[role=alert]'));
      const reason = root.querySelector('textarea')!;
      reason.value = 'Needs another look.';
      reason.dispatchEvent(new Event('input'));
      button(root, 'Review decision').click();
      await waitUntil(() => root.textContent?.includes('Edit decision'));
      button(root, 'Acknowledge').click();
      await waitUntil(() =>
        root.textContent?.includes('Review updated finding')
      );
      expect(root.textContent).to.contain('Review the change again.');
      decide.status = 200;
      button(root, 'Review updated finding').click();
      await waitUntil(() => root.querySelector('textarea'));
      expect(root.querySelector('textarea')!.value).to.equal(
        'Needs another look.'
      );
      button(root, 'Review decision').click();
      await waitUntil(() => root.textContent?.includes('Edit decision'));
      button(root, 'Reopen').click();
      await waitUntil(() => root.textContent?.includes('Decision recorded.'));
      expect(api.callsTo(path + '/decisions')[1].body).to.deep.include({
        revision: 'v2',
        decision: 'reopen',
      });
    } finally {
      el.remove();
    }
  });
  it('clears cached finding evidence after a denied refresh', async () => {
    const path = '/api/v1/weekly-findings/finding-1';
    const read: MockRoute = {
      path,
      body: {
        id: 'finding-1',
        title: 'Visible finding',
        kind: 'violation',
        severity: 'low',
        history: [],
        session_ids: [],
        evidence: [{ source: 'metadata', excerpt: 'Visible evidence' }],
      },
    };
    setup([read]);
    const connect = () => {
      const el = document.createElement('governance-view') as GovernanceView;
      el.onBeforeEnter({ params: { findingId: 'finding-1' } });
      document.body.append(el);
      return el;
    };
    const first = connect();
    await waitUntil(() =>
      first.shadowRoot!.textContent?.includes('Visible evidence')
    );
    first.remove();
    read.status = 403;
    const second = connect();
    try {
      await waitUntil(() =>
        second.shadowRoot!.textContent?.includes('An admin can grant')
      );
      expect(second.shadowRoot!.textContent).not.to.include('Visible evidence');
    } finally {
      second.remove();
    }
  });
  it('escapes spreadsheet expressions and double quotes', () => {
    expect(csvCell(' =1+1')).to.equal('"\' =1+1"');
    expect(csvCell('a"b')).to.equal('"a""b"');
  });
});
