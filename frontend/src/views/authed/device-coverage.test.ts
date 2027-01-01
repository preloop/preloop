import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { sendKeys } from '@web/test-runner-commands';
import { ConsoleReadCache } from '../../console-read-cache';
import { setConsoleSession, type ConsoleSession } from '../../console-session';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../../utils/console-preferences';
import {
  mockApi,
  signInForTest,
  type MockApi,
  type RecordedCall,
} from '../../test-helpers/capability-api';
import { CONSOLE_ROUTE_ALIASES } from '../../console-route-aliases';
import {
  classicSort,
  headerSentence,
  lastSeenHref,
  lastSeenDropped,
  sectionLink,
  stripParts,
  type DeviceCoverage,
} from './device-coverage';
import './device-coverage';
import './device-fleet-view';
import { notGoverned } from './agent-inventory';
import {
  EMPTY_QUERY,
  nextAction,
  windowLabel,
  type ProgressCounts,
  type ProgressRow,
} from '../../discovery-progress-api';
import { render as litRender } from 'lit';

const fp = (n: number): string => n.toString(16).padStart(64, '0');
const START = '2026-12-16T00:00:00Z';
const END = '2026-12-17T00:00:00Z';

/** The issue's example: 30 expected, 29 fresh, 28 current, one locked, one missing. */
export const COUNTS: ProgressCounts = {
  total: 31,
  reporting: 30,
  expected: 30,
  matched: 29,
  missing: 1,
  missing_device: fp(4),
  unmatched: 1,
  current: 28,
  locked: 1,
  failed: 1,
  channels: { organization: 15, cli: 14, managed_settings: 1, unknown: 1 },
  discovered: 3,
  governed: 37,
  agents: 40,
  not_governed: 4,
  roster_source: 'roster_import',
  unlinked: 2,
  window_start: START,
  window_end: END,
  revision: 7,
  roster_unavailable: false,
};

export function row(n: number, extra: Partial<ProgressRow> = {}): ProgressRow {
  return {
    fingerprint: fp(n),
    expected: true,
    state: 'current',
    channel: n % 2 ? 'cli' : 'organization',
    label: 'Workstation ' + String(n).padStart(2, '0'),
    owners: 1,
    runners: 0,
    platform: 'darwin',
    reporter: n % 2 ? 'cli' : 'organization',
    observed_at: '2026-12-16T23:50:00Z',
    received_at: '2026-12-16T23:50:00Z',
    completeness: 'complete',
    complete_at: '2026-12-16T23:50:00Z',
    first_report_at: '2026-12-16T08:00:00Z',
    first_reporter: 'cli',
    bootstrap_state: null,
    identity_state: null,
    claimed_at: null,
    plugin_report_at: null,
    discovered: 0,
    governed: 1,
    settings: 'current',
    delivery_platform: 'darwin',
    delivery_at: '2026-12-16T23:50:00Z',
    receipt_source: 'runner',
    delivery_observed_at: null,
    extensions: { total: 3, needs_decision: 1, not_allowed: 0, changed: 0 },
    runtime: null,
    load_evidence: 'unavailable',
    next_action: null,
    fleet_key: 'fp:' + fp(n),
    ...extra,
  };
}

const progress = '/api/v1/agents/discovery-progress';

function routes(
  opts: {
    counts?: Partial<ProgressCounts>;
    pages?: ProgressRow[][];
    summary?: Record<string, unknown>;
  } = {}
) {
  const pages = opts.pages ?? [
    [
      row(1, { label: 'Maya laptop' }),
      row(2),
      row(3, { settings: 'locked', next_action: 'managed_settings' }),
      row(4, {
        state: 'missing',
        channel: 'unknown',
        reporter: null,
        observed_at: null,
        received_at: null,
        settings: 'missing',
        receipt_source: null,
        governed: 0,
      }),
    ],
  ];
  return [
    {
      path: progress,
      body: (call: RecordedCall) => {
        const q = new URLSearchParams(call.search);
        if (q.get('count') === 'true') return { ...COUNTS, ...opts.counts };
        const index = Number(q.get('cursor') ?? 0);
        return {
          items: pages[index] ?? [],
          next_cursor: index + 1 < pages.length ? String(index + 1) : null,
        };
      },
    },
    {
      path: '/api/v1/agents/discovery-summary',
      body: opts.summary ?? {
        agents: 40,
        machines: 30,
        definitions: 12,
        failed: 1,
        failed_device: fp(3),
        missing: 1,
        missing_device: fp(4),
        not_governed: 4,
        discovered: 3,
      },
    },
  ];
}

describe('Devices coverage (new console)', () => {
  let session: ConsoleSession, api: MockApi | undefined, original: string;
  beforeEach(() => {
    signInForTest();
    original = location.href;
    history.replaceState(null, '', '/console/devices');
    setNewConsoleForTest(true);
    session = {
      enabled: true,
      permissions: ['view_agents', 'manage_agents', 'view_device_fleet'],
      cache: new ConsoleReadCache({
        person: 'self',
        effectivePerson: 'self',
        account: 'account',
        scope: 'account',
        accessRevision: '1',
      }),
    };
    setConsoleSession(session);
  });
  afterEach(() => {
    api?.restore();
    api = undefined;
    session.cache.dispose();
    setConsoleSession(null);
    resetConsolePreferencesForTest();
    history.replaceState(null, '', original);
    sinon.restore();
  });

  async function mount(): Promise<ShadowRoot> {
    const el = await fixture<DeviceCoverage>(
      html`<device-coverage></device-coverage>`
    );
    const root = el.shadowRoot!;
    await waitUntil(
      () =>
        root.querySelector('console-windowed-list') ||
        root.querySelector('.empty') ||
        root.querySelector('[role=alert]'),
      'list renders'
    );
    return root;
  }
  const text = (root: ShadowRoot): string =>
    (root.textContent ?? '').replace(/\s+/g, ' ');
  const skeletonText = (root: ShadowRoot): string =>
    (
      root.querySelector('console-route-skeleton')?.shadowRoot?.textContent ??
      ''
    ).replace(/\s+/g, ' ');

  it('states the strip and header from the numeric example and hides the strip when clear', () => {
    expect(
      stripParts({
        agents: 40,
        machines: 30,
        definitions: 12,
        failed: 1,
        failed_device: fp(3),
        missing: 1,
        missing_device: fp(4),
      })
    ).to.deep.equal({
      text: '40 agents in coverage. 30 machines on the roster. 12 extensions need a decision on devices. 1 write failed. 1 machine has not reported.',
      review: '/console/devices/' + fp(3) + '?tab=evidence',
    });
    // Review: failed delivery first, then the missing report, then definitions.
    expect(
      stripParts({ missing: 1, missing_device: fp(4), definitions: 2 })?.review
    ).to.equal('/console/devices/' + fp(4) + '?tab=evidence');
    expect(stripParts({ definitions: 2 })?.review).to.equal(
      '/console/agents/extensions?state=waiting_on_devices'
    );
    // A hostname is never turned into a device link.
    expect(
      stripParts({ missing: 1, missing_device: 'host.example.com' })?.review
    ).to.equal(undefined);
    expect(stripParts({ agents: 40, machines: 30 })).to.equal(null);
    expect(headerSentence(COUNTS)).to.equal(
      '29 of 30 machines reported · Last 24 hours'
    );
    expect(
      headerSentence({
        ...COUNTS,
        expected: null,
        matched: null,
        missing: null,
        unmatched: null,
        reporting: 29,
      })
    ).to.equal('29 machines reported · Last 24 hours');
    // Without a roster the total is the one the list counts.
    expect(
      headerSentence(
        { ...COUNTS, expected: null, matched: null, reporting: 4 },
        8
      )
    ).to.equal('4 of 8 machines reported · Last 24 hours');
    expect(windowLabel('2026-12-10T00:00:00Z', END)).to.equal('Last 7 days');
  });

  it('labels agent ownership separately from the machine roster', () => {
    const coverage = document.createElement('device-coverage');
    const fact = (owners: number): HTMLElement => {
      const host = document.createElement('div');
      litRender(
        coverage['present'](row(1, { owners, discovered: 1 })).facts[3],
        host
      );
      return host;
    };
    expect(fact(0).textContent!.trim()).to.equal('No owner linked');
    const link = fact(2).querySelector('a')!;
    expect(link.textContent).to.equal('2 owners');
    expect(link.title).to.contain('agents linked to this machine');
    expect(link.getAttribute('href')).to.match(/^\/console\/devices\/./);
  });

  it('compares 30 expected machines with 29 fresh reports, two unlinked records, one locked and one missing', async () => {
    api = mockApi({ routes: routes() });
    const root = await mount();
    await waitUntil(() => root.querySelector('[data-testid=coverage-compare]'));
    await waitUntil(() => skeletonText(root).includes('29 of 30'));
    expect(api.callsTo('/api/v1/agents/directory')).to.have.length(0);
    expect(api.callsTo('/api/v1/agents/discovery-summary')).to.have.length(1);
    // The comparison line, then the details that fold on narrow screens.
    const compare = [...root.querySelectorAll('.compare')]
      .map((p) => p.textContent)
      .join(' ')
      .replace(/\s+/g, ' ');
    expect(compare).to.contain('30 expected');
    expect(compare).to.contain('30 reporting');
    expect(compare).to.contain('1 not on the roster');
    expect(compare).to.contain('1 missing');
    expect(compare).to.contain('1 locked');
    expect(compare).to.contain('28 machines have the current settings');
    // One line of counters. The rest opens with one click, on any screen.
    const more = root.querySelector<HTMLDetailsElement>('.coverage-more')!;
    expect(more.open).to.equal(false);
    expect(more.querySelector('summary')!.checkVisibility()).to.equal(true);
    expect(
      [...root.querySelectorAll('.compare')].filter((p) => p.checkVisibility())
    ).to.have.length(1);
    for (const select of root.querySelectorAll('select'))
      expect(getComputedStyle(select).appearance).to.equal('none');
    expect(compare).to.contain('2 fleet records without a device fingerprint');
    expect(compare).to.contain('Expected list from a roster import');
    expect(skeletonText(root)).to.contain(
      '29 of 30 machines reported · Last 24 hours'
    );
    // Rollout channels as counts on one line, each a filter.
    const channels = root.querySelector('[data-testid=rollout-channels]')!;
    expect(channels.textContent!.replace(/\s+/g, ' ')).to.contain(
      'Claude organization 15'
    );
    expect(channels.textContent!.replace(/\s+/g, ' ')).to.contain(
      'Managed settings 1'
    );
    // Not governed adds discovered agents and silent expected machines, and opens both.
    const ng = root.querySelector('[data-testid=not-governed]')!;
    expect(ng.textContent!.replace(/\s+/g, ' ')).to.contain('4 not governed');
    expect(
      [...ng.querySelectorAll('a')].map((a) => a.getAttribute('href'))
    ).to.deep.equal([
      '/console/agents?state=discovered',
      '/console/devices?state=missing',
    ]);
    // The strip names the gaps once, with one Review.
    const strip = root.querySelector('[data-testid=devices-strip]')!;
    expect(strip.textContent!.replace(/\s+/g, ' ')).to.contain(
      '40 agents in coverage. 30 machines on the roster. 12 extensions need a decision on devices. 1 write failed. 1 machine has not reported.'
    );
    expect(strip.querySelectorAll('a')).to.have.length(1);
  });

  it('hides a strip read before once the summary is refused', async () => {
    api = mockApi({ routes: routes() });
    let root = await mount();
    await waitUntil(() => root.querySelector('[data-testid=devices-strip]'));
    api.restore();
    api = mockApi({
      routes: [
        {
          path: '/api/v1/agents/discovery-summary',
          status: 403,
          body: { detail: 'Not permitted' },
        },
        ...routes(),
      ],
    });
    root = await mount();
    const el = root.host as DeviceCoverage;
    await waitUntil(() =>
      api!.calls.some((c) => c.path.endsWith('/discovery-summary'))
    );
    await waitUntil(
      () => !root.querySelector('[data-testid=devices-strip]'),
      'the earlier strip is not shown'
    );
    await el.updateComplete;
    expect(session.cache.disposed).to.equal(false);
    expect(root.querySelector('console-windowed-list')).to.exist;
  });

  it('still ends the scope when the summary read is not authenticated', async () => {
    api = mockApi({
      routes: [
        {
          path: '/api/v1/agents/discovery-summary',
          status: 401,
          body: { detail: 'Sign in' },
        },
        ...routes(),
      ],
    });
    await fixture<DeviceCoverage>(html`<device-coverage></device-coverage>`);
    await waitUntil(() => session.cache.disposed, 'scope ends on 401');
  });

  it('says the total is unknown without a roster instead of inventing one', async () => {
    api = mockApi({
      routes: routes({
        counts: {
          expected: null,
          matched: null,
          missing: null,
          unmatched: null,
          roster_source: null,
          unlinked: 0,
          reporting: 29,
        },
        summary: { agents: 40 },
      }),
    });
    const root = await mount();
    await waitUntil(() => root.querySelector('[data-testid=coverage-compare]'));
    const compare = [...root.querySelectorAll('.compare')]
      .map((p) => p.textContent)
      .join(' ');
    expect(compare).to.contain('No list of expected machines');
    expect(compare).not.to.contain('expected list from');
    expect(root.querySelector('[data-testid=devices-strip]')).to.equal(null);
  });

  it('separates covered, locked, missing and unverified rows and keeps the locked next step', async () => {
    api = mockApi({
      routes: routes({
        pages: [
          [
            row(1),
            row(3, { settings: 'locked', next_action: 'managed_settings' }),
            row(4, {
              state: 'missing',
              channel: 'unknown',
              observed_at: null,
              settings: 'missing',
            }),
            row(5, { state: 'stale' }),
            row(6, { state: 'partial', completeness: 'partial' }),
            row(7, { state: 'unverified', reporter: null }),
            row(8, { settings: 'manual', receipt_source: 'manual' }),
            row(9, { expected: false }),
          ],
        ],
      }),
    });
    const root = await mount();
    const list = root.querySelector('console-windowed-list')!;
    await waitUntil(() => list.shadowRoot?.querySelectorAll('tr.data').length);
    const rows = [...list.shadowRoot!.querySelectorAll('tr.data')].map((r) =>
      r.textContent!.replace(/\s+/g, ' ')
    );
    expect(rows[0]).to.contain('Covered').and.contain('Settings current');
    expect(rows[1]).to.contain('Settings locked');
    expect(rows[2]).to.contain('Missing').and.contain('No report yet');
    expect(rows[2]).to.contain('Expected roster');
    expect(rows[3]).to.contain('Stale');
    expect(rows[4]).to.contain('Incomplete');
    expect(rows[5]).to.contain('Unverified');
    expect(rows[6]).to.contain('Reported manually, not device proof');
    expect(rows[7]).to.contain('Not on roster');
    // Source and People are read whole, on more lines when the cell is small.
    for (const cell of list
      .shadowRoot!.querySelectorAll('tr.data')[2]!
      .querySelectorAll('td.fact'))
      expect(cell.scrollWidth, cell.textContent!).to.be.at.most(
        cell.clientWidth + 1
      );
    // The locked device shows its manual step beside it when expanded.
    list
      .shadowRoot!.querySelectorAll<HTMLButtonElement>('td.action button')[1]
      .click();
    await waitUntil(() => list.shadowRoot!.querySelector('td.details'));
    const details = list.shadowRoot!.querySelector('td.details')!.textContent!;
    expect(details.replace(/\s+/g, ' ')).to.contain(
      'The settings file is locked. Deliver settings through managed settings or MDM.'
    );
    expect(details).to.contain('Later runtime check · Cannot tell yet');
    expect(nextAction(row(1))).to.equal(null);
  });

  it('pages with a cursor under the same filters and keeps totals independent of loaded rows', async () => {
    history.replaceState(null, '', '/console/devices?state=current&q=work');
    api = mockApi({
      routes: routes({
        pages: [Array.from({ length: 2 }, (_, i) => row(i + 1)), [row(3)]],
      }),
    });
    const root = await mount();
    await waitUntil(() => skeletonText(root).includes('31 of 31 machines'));
    const list = root.querySelector('console-windowed-list')!;
    list.dispatchEvent(new CustomEvent('load-more'));
    await waitUntil(() =>
      api!
        .callsTo(progress)
        .some((c) => new URLSearchParams(c.search).get('cursor') === '1')
    );
    const reads = api!
      .callsTo(progress)
      .map((c) => new URLSearchParams(c.search));
    const pages = reads.filter((q) => q.get('count') !== 'true');
    const counts = reads.filter((q) => q.get('count') === 'true');
    for (const q of [...pages, counts.find((c) => c.get('state'))!]) {
      expect(q.get('state')).to.equal('current');
      expect(q.get('query')).to.equal('work');
    }
    // A filtered count and a separate account count, never derived from rows.
    expect(counts.filter((q) => q.get('state'))).to.have.length(1);
    expect(counts.filter((q) => !q.get('state'))).to.have.length(1);
    expect(pages.map((q) => q.get('cursor'))).to.deep.equal([null, '1']);
    expect(skeletonText(root)).to.contain('31 of 31 machines');
  });

  it('asks for the page and one account count when nothing is filtered', async () => {
    api = mockApi({ routes: routes() });
    const root = await mount();
    await waitUntil(() => skeletonText(root).includes('31 machines'));
    const reads = api
      .callsTo(progress)
      .map((c) => new URLSearchParams(c.search).get('count') === 'true');
    expect(reads.filter(Boolean)).to.have.length(1);
    expect(reads).to.have.length(2);
  });

  it('writes filters to the address and asks the server again', async () => {
    api = mockApi({ routes: routes() });
    const root = await mount();
    const select = root.querySelector<HTMLSelectElement>(
      'select[aria-label="Coverage"]'
    )!;
    select.value = 'missing';
    select.dispatchEvent(new Event('change'));
    await waitUntil(() =>
      api!
        .callsTo(progress)
        .some((c) => new URLSearchParams(c.search).get('state') === 'missing')
    );
    expect(new URLSearchParams(location.search).get('state')).to.equal(
      'missing'
    );
    expect(text(root)).to.contain('Clear filters');
  });

  it('refuses without view_agents and sends no request', async () => {
    session.permissions = ['view_flows'];
    api = mockApi({ routes: routes() });
    const root = await mount();
    expect(text(root)).to.contain('You cannot see devices here.');
    expect(api.callsTo(progress)).to.have.length(0);
  });

  it('asks each owner once from the selected exceptions and confirms from the server', async () => {
    const put = sinon.spy();
    api = mockApi({
      routes: [
        ...routes(),
        {
          path: /\/evidence$/,
          body: (call: RecordedCall) => ({
            fingerprint: call.path.split('/')[5],
            gaps: call.path.includes(fp(3)) ? ['failed'] : ['missing'],
            token: 'a'.repeat(64),
            recipients: [
              { id: 'admin-1', name: 'You', role: 'Account admin' },
              { id: 'owner-1', name: 'Jane Doe', role: 'Owner' },
            ],
            assignments: [],
          }),
        },
        {
          method: 'PUT',
          path: /\/follow-up$/,
          body: (call: RecordedCall) => {
            put(call.body);
            return { id: 'x', state: 'waiting' };
          },
        },
      ],
    });
    const root = await mount();
    const el = root.host as DeviceCoverage;
    await waitUntil(() => root.querySelector('console-windowed-list'));
    await (el as unknown as { openAsk(): Promise<void> }).openAsk();
    await waitUntil(() => text(root).includes('Jane Doe · Owner'));
    const send = [...root.querySelectorAll('dialog sl-button')].find((b) =>
      b.textContent?.includes('Send requests')
    ) as HTMLElement;
    send.click();
    await waitUntil(() => text(root).includes('sent to Inbox'));
    expect(put.callCount).to.equal(2);
    expect(put.firstCall.args[0]).to.deep.include({
      recipient_id: 'owner-1',
      withdraw: false,
    });
    expect(text(root)).to.contain('Gaps close only after a new report.');
  });

  it('opens Ask owners from a cold address only after the first page arrives', async () => {
    // A cold cache and a slow first page: the dialog must not freeze empty.
    history.replaceState(null, '', '/console/devices?dialog=ask-owners');
    api = mockApi({
      routes: [
        ...routes(),
        {
          path: /\/evidence$/,
          body: (call: RecordedCall) => ({
            fingerprint: call.path.split('/')[5],
            gaps: ['missing'],
            token: 'a'.repeat(64),
            recipients: [{ id: 'owner-1', name: 'Jane Doe', role: 'Owner' }],
            assignments: [],
          }),
        },
      ],
    });
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const mocked = window.fetch;
    window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input instanceof Request ? input.url : input);
      if (url.includes('/discovery-progress') && !url.includes('count=true'))
        await gate;
      return mocked(input, init);
    };
    try {
      const el = await fixture<DeviceCoverage>(
        html`<device-coverage></device-coverage>`
      );
      const root = el.shadowRoot!;
      await waitUntil(() => root.querySelector('dialog')?.open, 'dialog opens');
      expect(text(root)).to.contain('Loading machines in this view');
      expect(text(root)).not.to.contain('No machine in this view has a gap');
      release();
      await waitUntil(
        () => text(root).includes('Jane Doe · Owner'),
        'rows arrive'
      );
      expect(text(root)).not.to.contain('Loading machines in this view');
    } finally {
      release();
      window.fetch = mocked;
    }
  });

  it('reads no evidence when the page is left before a cold Ask owners loads', async () => {
    history.replaceState(null, '', '/console/devices?dialog=ask-owners');
    api = mockApi({
      routes: [
        ...routes(),
        { path: /\/evidence$/, body: { gaps: [], token: '', recipients: [] } },
      ],
    });
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const mocked = window.fetch;
    window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input instanceof Request ? input.url : input);
      if (url.includes('/discovery-progress') && !url.includes('count=true'))
        await gate;
      return mocked(input, init);
    };
    try {
      const el = await fixture<DeviceCoverage>(
        html`<device-coverage></device-coverage>`
      );
      const root = el.shadowRoot!;
      await waitUntil(() => root.querySelector('dialog')?.open, 'dialog opens');
      el.remove();
      release();
      await new Promise((r) => setTimeout(r, 50));
      expect(api.callsTo(/\/evidence$/)).to.have.length(0);
    } finally {
      release();
      window.fetch = mocked;
    }
  });

  it('says the machines could not load when a cold first page fails', async () => {
    history.replaceState(null, '', '/console/devices?dialog=ask-owners');
    api = mockApi({
      routes: [
        {
          path: progress,
          body: { detail: 'Unavailable' },
          status: 500,
        },
        ...routes(),
      ],
    });
    const el = await fixture<DeviceCoverage>(
      html`<device-coverage></device-coverage>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('dialog')?.open, 'dialog opens');
    await waitUntil(
      () => !text(root).includes('Loading machines in this view'),
      'loading ends'
    );
    expect(root.querySelector('dialog')!.getAttribute('aria-busy')).to.equal(
      'false'
    );
    expect(text(root)).to.contain('Could not load devices. Close and retry.');
    expect(text(root)).not.to.contain('No machine in this view has a gap');
  });

  it('keeps a late answer from a closed Ask owners out of a reopened list', async () => {
    // Two machine sets: the first opening covers one, the second (after a
    // filter or page change) another, so their evidence reads are distinct.
    const gap = (n: number): ProgressRow =>
      row(n, { state: 'missing', settings: 'missing', governed: 0 });
    let machines = [gap(4), gap(6)];
    api = mockApi({
      routes: [
        {
          path: progress,
          body: (call: RecordedCall) =>
            new URLSearchParams(call.search).get('count') === 'true'
              ? COUNTS
              : { items: machines, next_cursor: null },
        },
        ...routes(),
        {
          path: /\/evidence$/,
          body: (call: RecordedCall) => ({
            fingerprint: call.path.split('/')[5],
            gaps: ['missing'],
            token: 'b'.repeat(64),
            recipients: [{ id: 'owner-1', name: 'Jane Doe', role: 'Owner' }],
            assignments: [],
          }),
        },
      ],
    });
    const root = await mount();
    const el = root.host as unknown as {
      openAsk(): Promise<void>;
      closeAsk(): void;
      start(): void;
      firstPage: Promise<void>;
    };
    // The first opening's reads hang, then answer late: one with another
    // owner, the other with a failure.
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    let late = 0;
    const mocked = window.fetch;
    window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input instanceof Request ? input.url : input);
      if (url.includes(fp(4)) || url.includes(fp(6))) {
        const failing = url.includes(fp(6));
        late++;
        await gate;
        if (failing) throw new TypeError('network');
        return new Response(
          JSON.stringify({
            fingerprint: fp(4),
            gaps: ['failed'],
            token: 'a'.repeat(64),
            recipients: [{ id: 'old-1', name: 'John Roe', role: 'Owner' }],
            assignments: [],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      return mocked(input, init);
    };
    try {
      const first = el.openAsk();
      await waitUntil(() => late === 2, 'first reads start');
      el.closeAsk();
      machines = [gap(5), gap(7)];
      el.start();
      await el.firstPage;
      await el.openAsk();
      const dialog = (): string => root.querySelector('dialog')!.textContent!;
      await waitUntil(() => dialog().split('Jane Doe · Owner').length === 3);
      const before = dialog();
      release();
      await first;
      await (root.host as DeviceCoverage).updateComplete;
      expect(dialog()).to.equal(before);
      expect(dialog()).not.to.contain('John Roe');
      expect(dialog()).not.to.contain('Could not read evidence');
      expect(dialog()).not.to.contain('Workstation 04');
    } finally {
      release();
      window.fetch = mocked;
    }
  });

  it('keeps Ask owners open when an older close is queued on the same dialog', async () => {
    api = mockApi({
      routes: [
        {
          path: progress,
          body: (call: RecordedCall) =>
            new URLSearchParams(call.search).get('count') === 'true'
              ? COUNTS
              : {
                  items: [
                    row(4, {
                      state: 'missing',
                      settings: 'missing',
                      governed: 0,
                    }),
                  ],
                  next_cursor: null,
                },
        },
        ...routes(),
        {
          path: /\/evidence$/,
          body: (call: RecordedCall) => ({
            fingerprint: call.path.split('/')[5],
            gaps: ['missing'],
            token: 'b'.repeat(64),
            recipients: [{ id: 'owner-1', name: 'Jane Doe', role: 'Owner' }],
            assignments: [],
          }),
        },
      ],
    });
    const root = await mount();
    const el = root.host as unknown as {
      openAsk(): Promise<void>;
      closeAsk(): void;
      firstPage: Promise<void>;
    };
    await el.firstPage;
    await el.openAsk();
    const dialog = root.querySelector('dialog')!;
    expect(dialog.open).to.equal(true);
    // Close and reopen before Lit renders: the same dialog element stays,
    // its close listener is rebound, and the close event fires afterwards.
    el.closeAsk();
    const reopened = el.openAsk();
    await (root.host as DeviceCoverage).updateComplete;
    expect(root.querySelector('dialog')).to.equal(dialog);
    await new Promise((r) => setTimeout(r, 20));
    await reopened;
    await (root.host as DeviceCoverage).updateComplete;
    expect(root.querySelector('dialog')?.open).to.equal(true);
    expect(root.querySelector('dialog')!.textContent).to.contain('Jane Doe');
  });

  it('keeps both old links on the same components', () => {
    const devices = CONSOLE_ROUTE_ALIASES.find((a) => a.path === 'devices')!;
    const device = CONSOLE_ROUTE_ALIASES.find(
      (a) => a.path === 'devices/:fingerprint'
    )!;
    expect(devices.legacy).to.equal('settings/device-fleet');
    expect(devices.component).to.equal('device-fleet-view');
    expect(device.legacy).to.equal('settings/compliance/devices/:fingerprint');
    expect(device.component).to.equal('compliance-device-view');
  });

  it('opens both halves of Not governed on Agents', () => {
    const host = document.createElement('div');
    litRender(
      notGoverned({ not_governed: 4, discovered: 3, missing: 1 }),
      host
    );
    expect(host.textContent!.replace(/\s+/g, ' ')).to.contain('4 not governed');
    expect(
      [...host.querySelectorAll('a')].map((a) => a.getAttribute('href'))
    ).to.deep.equal([
      '/console/agents?state=discovered',
      '/console/devices?state=missing',
    ]);
    const none = document.createElement('div');
    litRender(notGoverned({ not_governed: 0 }), none);
    expect(none.textContent?.trim()).to.equal('');
  });

  const fleetCounts = {
    runner_states: {
      online: 20,
      busy: 0,
      idle: 0,
      asleep: 1,
      offline: 3,
      never: 7,
      with_offline: 4,
    },
    open_findings: 2,
    open_finding_total: 5,
  };
  const params = (key: string) =>
    api!
      .callsTo(progress)
      .map((c) => new URLSearchParams(c.search))
      .filter((q) => q.has(key));

  it('filters by runner state and open findings together, in the address, page and count', async () => {
    session.permissions = [...session.permissions, 'view_flows'];
    api = mockApi({ routes: routes({ counts: fleetCounts }) });
    const root = await mount();
    await waitUntil(() => root.querySelector('[data-testid=fleet-counts]'));
    const counts = text(root.querySelector('[data-testid=fleet-counts]')!);
    expect(counts).to.contain('Runner offline 3');
    expect(counts).to.contain('2 machines have open findings');
    root.querySelector<HTMLButtonElement>('button[aria-expanded]')!.click();
    await waitUntil(() => root.querySelector('select[aria-label="Runner"]'));
    const runner = root.querySelector<HTMLSelectElement>(
      'select[aria-label="Runner"]'
    )!;
    expect([...runner.options].map((o) => o.textContent)).to.include(
      'Runner offline · 3'
    );
    runner.value = 'offline';
    runner.dispatchEvent(new Event('change'));
    await waitUntil(() => params('runner').length >= 2);
    const findings = root.querySelector<HTMLSelectElement>(
      'select[aria-label="Findings"]'
    )!;
    findings.value = 'open';
    findings.dispatchEvent(new Event('change'));
    await waitUntil(() => params('findings').length >= 2);
    const both = params('findings');
    // The first page and the filtered count carry both filters.
    expect(both.some((q) => q.get('count') === 'true')).to.equal(true);
    expect(both.some((q) => q.get('count') !== 'true')).to.equal(true);
    for (const q of both) expect(q.get('runner')).to.equal('offline');
    const address = new URLSearchParams(location.search);
    expect(address.get('runner')).to.equal('offline');
    expect(address.get('findings')).to.equal('open');
    expect(text(root)).to.contain('Clear filters');
  });

  it('keeps the classic attention links on the new list', async () => {
    session.permissions = [...session.permissions, 'view_flows'];
    history.replaceState(null, '', '/console/devices?attention=open');
    api = mockApi({ routes: routes({ counts: fleetCounts }) });
    await mount();
    await waitUntil(() => params('findings').length >= 1);
    const page = params('findings').find((q) => q.get('count') !== 'true')!;
    expect(page.get('findings')).to.equal('open');
    expect(page.has('attention')).to.equal(false);
    const address = new URLSearchParams(location.search);
    expect(address.get('findings')).to.equal('open');
    expect(address.has('attention')).to.equal(false);
  });

  it('maps classic inventory and device sort links onto the server filter and sort', async () => {
    history.replaceState(
      null,
      '',
      '/console/devices?inventory=needs_decision&sort=device&desc=1'
    );
    api = mockApi({ routes: routes() });
    await mount();
    await waitUntil(() => params('inventory').length >= 2);
    for (const q of params('inventory')) {
      expect(q.get('inventory')).to.equal('needs_decision');
      if (q.get('count') !== 'true') expect(q.get('sort')).to.equal('-label');
    }
    expect(params('inventory').some((q) => q.get('count') === 'true')).to.equal(
      true
    );
    const address = new URLSearchParams(location.search);
    expect(address.get('inventory')).to.equal('needs_decision');
    expect(address.get('sort')).to.equal('-label');
    expect(address.has('desc')).to.equal(false);
    expect(classicSort('device', true)).to.equal('-label');
    expect(classicSort('owner', true)).to.equal('');
  });

  it('never reads a classic last seen sort as the last inventory report', async () => {
    // Last seen is the latest fleet signal, heartbeats included; the last
    // report is a different fact, so there is no silent mapping.
    expect(classicSort('last_seen', true)).to.equal('');
    expect(classicSort('last_seen', false)).to.equal('');
    const host = document.createElement('device-fleet-view') as unknown as {
      routeSearch: string;
      coverageList: boolean;
    };
    host.routeSearch = '?sort=last_seen&desc=1&inventory=not_allowed';
    expect(host.coverageList).to.equal(false);
    host.routeSearch = '?sort=last_seen';
    expect(host.coverageList).to.equal(false);
    host.routeSearch = '?sort=-report&inventory=not_allowed';
    expect(host.coverageList).to.equal(true);
    host.routeSearch = '?sort=device&desc=1';
    expect(host.coverageList).to.equal(true);
  });

  it('offers last seen as the classic sort, carrying the filters it understands', async () => {
    history.replaceState(
      null,
      '',
      '/console/devices?inventory=not_allowed&sort=-report'
    );
    api = mockApi({ routes: routes() });
    const root = await mount();
    const link = root.querySelector<HTMLAnchorElement>('p.last-seen a')!;
    expect(link.textContent).to.include('Sort by last seen');
    const target = new URL(link.href);
    expect(target.pathname).to.equal('/console/devices');
    expect(target.searchParams.get('sort')).to.equal('last_seen');
    expect(target.searchParams.get('desc')).to.equal('1');
    expect(target.searchParams.get('inventory')).to.equal('not_allowed');
    expect(lastSeenHref({ inventory: 'none', findings: 'open' })).to.equal(
      '/console/devices?sort=last_seen&desc=1&inventory=none&attention=open'
    );
    expect(lastSeenHref({ inventory: '', findings: '' })).to.equal(
      '/console/devices?sort=last_seen&desc=1'
    );
  });

  it('opens Map, Roster and Coverage settings with the list filters', () => {
    const search = '?state=missing&sort=-report&dialog=ask-owners&view=list';
    expect(
      sectionLink(
        { label: 'Map', href: '/console/devices?view=canvas' },
        search
      ).href
    ).to.equal('/console/devices?view=canvas&state=missing&sort=-report');
    expect(
      sectionLink(
        { label: 'Roster', href: '/console/devices?tab=roster' },
        search
      ).href
    ).to.equal('/console/devices?tab=roster&state=missing&sort=-report');
    const agents = { label: 'Agents', href: '/console/agents' };
    expect(sectionLink(agents, search)).to.equal(agents);
    const classic = {
      label: 'Classic device list',
      href: '/console/devices?classic=1',
    };
    expect(sectionLink(classic, search)).to.equal(classic);
  });

  it('carries the runner filter to the Last seen list and names what it cannot carry', async () => {
    const q = { ...EMPTY_QUERY, sort: 'label' };
    for (const runner of [
      'online',
      'busy',
      'idle',
      'asleep',
      'offline',
      'never',
    ] as const)
      expect(lastSeenHref({ ...q, runner })).to.equal(
        `/console/devices?sort=last_seen&desc=1&runner=${runner}`
      );
    expect(lastSeenHref({ ...q, runner: 'with_offline' })).to.equal(
      '/console/devices?sort=last_seen&desc=1&attention=offline'
    );
    // One attention only: open findings is kept, the offline runner named.
    const both = {
      ...q,
      runner: 'with_offline' as const,
      findings: 'open' as const,
    };
    expect(lastSeenHref(both)).to.equal(
      '/console/devices?sort=last_seen&desc=1&attention=open'
    );
    expect(lastSeenDropped(both)).to.deep.equal(['with an offline runner']);
    expect(lastSeenDropped({ ...q, runner: 'idle' })).to.deep.equal([]);
    expect(
      lastSeenDropped(
        { ...q, query: 'x', state: 'missing', channel: 'cli' },
        '7d'
      )
    ).to.deep.equal(['search', 'coverage', 'source', 'report window']);

    history.replaceState(
      null,
      '',
      '/console/devices?inventory=none&state=missing'
    );
    api = mockApi({ routes: routes() });
    const root = await mount();
    const link = root.querySelector<HTMLAnchorElement>('p.last-seen a')!;
    const target = new URL(link.href);
    expect(target.searchParams.get('inventory')).to.equal('none');
    expect(target.searchParams.has('state')).to.equal(false);
    expect(
      root.querySelector('[data-testid=last-seen-dropped]')!.textContent
    ).to.match(/cannot filter by coverage/);
  });

  it('filters by extensions with counts, intersects, clears and comes back from the address', async () => {
    session.permissions = [...session.permissions, 'view_flows'];
    api = mockApi({
      routes: routes({
        counts: {
          ...fleetCounts,
          inventory: {
            needs_decision: 6,
            not_allowed: 2,
            content_changed: 0,
            none: 9,
          },
        },
      }),
    });
    const root = await mount();
    root.querySelector<HTMLButtonElement>('button[aria-expanded]')!.click();
    await waitUntil(() =>
      root
        .querySelector('select[aria-label="Extensions"] option[value=none]')
        ?.textContent?.includes('9')
    );
    const select = root.querySelector<HTMLSelectElement>(
      'select[aria-label="Extensions"]'
    )!;
    expect([...select.options].map((o) => o.textContent)).to.deep.equal([
      'Any extensions',
      'Need a decision · 6',
      'Not allowed, still in use · 2',
      'Changed since approval · 0',
      'None reported · 9',
    ]);
    select.value = 'not_allowed';
    select.dispatchEvent(new Event('change'));
    const runner = root.querySelector<HTMLSelectElement>(
      'select[aria-label="Runner"]'
    )!;
    runner.value = 'offline';
    runner.dispatchEvent(new Event('change'));
    await waitUntil(() =>
      params('runner').some((q) => q.get('count') !== 'true')
    );
    for (const q of params('runner'))
      expect(q.get('inventory')).to.equal('not_allowed');
    expect(new URLSearchParams(location.search).get('inventory')).to.equal(
      'not_allowed'
    );
    // Back or a reload reads the same filter from the address.
    const before = location.search;
    (root.host as HTMLElement).remove();
    history.replaceState(null, '', '/console/devices' + before);
    const again = await mount();
    await waitUntil(() =>
      again.querySelector<HTMLSelectElement>('select[aria-label="Extensions"]')
    );
    const restored = again.querySelector<HTMLSelectElement>(
      'select[aria-label="Extensions"]'
    );
    if (restored) expect(restored.value).to.equal('not_allowed');
    const clear = [...again.querySelectorAll('a')].find(
      (a) => a.textContent?.trim() === 'Clear filters'
    )!;
    clear.click();
    await waitUntil(
      () => !new URLSearchParams(location.search).has('inventory')
    );
  });

  it('keeps the extensions filter when its counts fail, and says when nothing matches', async () => {
    history.replaceState(
      null,
      '',
      '/console/devices?inventory=content_changed'
    );
    api = mockApi({ routes: routes({ pages: [[]] }) });
    const mocked = window.fetch;
    window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input instanceof Request ? input.url : input);
      if (url.includes('/discovery-progress') && url.includes('count=true'))
        return new Response('{"detail":"Unavailable"}', { status: 500 });
      return mocked(input, init);
    };
    try {
      const root = await mount();
      await waitUntil(
        () => text(root).includes('No machine matches these filters'),
        'empty filtered state'
      );
      const page = api
        .callsTo(progress)
        .map((c) => new URLSearchParams(c.search))
        .find((q) => q.get('count') !== 'true')!;
      expect(page.get('inventory')).to.equal('content_changed');
      expect(new URLSearchParams(location.search).get('inventory')).to.equal(
        'content_changed'
      );
    } finally {
      window.fetch = mocked;
    }
  });

  it('names a runner filter this person cannot use and never sends it', async () => {
    history.replaceState(null, '', '/console/devices?runner=offline');
    api = mockApi({ routes: routes({ counts: fleetCounts }) });
    const root = await mount();
    await waitUntil(() =>
      root.querySelector('[data-testid=filters-unavailable]')
    );
    expect(
      text(root.querySelector('[data-testid=filters-unavailable]')!)
    ).to.contain('Runner filter is not available to you here');
    expect(params('runner')).to.have.length(0);
    expect(new URLSearchParams(location.search).has('runner')).to.equal(false);
    expect(root.querySelector('select[aria-label="Runner"]')).to.equal(null);
    expect(session.cache.disposed).to.equal(false);
  });

  it('waits for the account count before a findings filter and drops it when the server hides findings', async () => {
    history.replaceState(null, '', '/console/devices?findings=open');
    api = mockApi({
      routes: routes({ counts: { open_findings: null, runner_states: null } }),
    });
    const root = await mount();
    await waitUntil(() =>
      root.querySelector('[data-testid=filters-unavailable]')
    );
    expect(params('findings')).to.have.length(0);
    // Pages only start after the account answer arrived.
    const first = api!.callsTo(progress)[0];
    expect(new URLSearchParams(first.search).get('count')).to.equal('true');
    expect(root.querySelector('[data-testid=fleet-counts]')).to.equal(null);
  });

  it('shows runner presence and links open findings to the device page', async () => {
    session.permissions = [...session.permissions, 'view_flows'];
    api = mockApi({
      routes: routes({
        counts: fleetCounts,
        pages: [
          [
            row(1, { runners: 2, runner_state: 'online', open_findings: 2 }),
            row(2, { runner_state: null, open_findings: null }),
          ],
        ],
      }),
    });
    const root = await mount();
    const list = root.querySelector('console-windowed-list')!;
    await waitUntil(() => list.shadowRoot?.querySelectorAll('tr.data').length);
    const inner = list.shadowRoot!;
    const rows = [...inner.querySelectorAll('tr.data')].map((r) =>
      r.textContent!.replace(/\s+/g, ' ')
    );
    expect(rows[0]).to.contain('2 open findings');
    expect(rows[1]).not.to.contain('open finding');
    inner.querySelectorAll<HTMLButtonElement>('td.action button')[0].click();
    await waitUntil(() => inner.querySelector('td.details'));
    expect((inner.textContent ?? '').replace(/\s+/g, ' ')).to.contain(
      'Runners · 2 · Runner online'
    );
    const link = [...inner.querySelectorAll('a')].find(
      (a) => a.textContent!.trim() === 'Findings'
    )!;
    expect(link.getAttribute('href')).to.equal(
      '/console/devices/' + fp(1) + '?tab=findings'
    );
    expect(
      [...inner.querySelectorAll('a')].some((a) =>
        a.textContent!.includes('Fleet detail and findings')
      )
    ).to.equal(false);
  });

  describe('Back into the list', () => {
    const deepActive = (): Element | null => {
      let active: Element | null = document.activeElement;
      while (active?.shadowRoot?.activeElement)
        active = active.shadowRoot.activeElement;
      return active;
    };
    /** Leave by the Last seen link, then come Back to a fresh list. */
    async function leaveAndReturn(
      before?: (el: DeviceCoverage) => void
    ): Promise<ShadowRoot> {
      history.replaceState(null, '', '/console/devices?runner=online');
      const root = await mount();
      const link = root.querySelector<HTMLAnchorElement>('p.last-seen a')!;
      const stop = (e: Event) => e.preventDefault();
      window.addEventListener('click', stop);
      link.click();
      window.removeEventListener('click', stop);
      root.host.remove();
      history.pushState(null, '', link.href);
      return back(before);
    }
    /** Browser Back; like the router, mount the list during popstate. */
    async function back(
      before?: (el: DeviceCoverage) => void
    ): Promise<ShadowRoot> {
      (document.activeElement as HTMLElement | null)?.blur();
      const el = document.createElement('device-coverage') as DeviceCoverage;
      const popped = new Promise<void>((resolve) =>
        window.addEventListener(
          'popstate',
          () => {
            before?.(el);
            document.body.append(el);
            resolve();
          },
          { once: true }
        )
      );
      history.back();
      await popped;
      return el.shadowRoot!;
    }

    it('returns focus to the link that left the list', async () => {
      api = mockApi({ routes: routes() });
      const root = await leaveAndReturn();
      await waitUntil(
        () => deepActive() === root.querySelector('p.last-seen a'),
        `focus on the Last seen link, not ${deepActive()?.tagName}`
      );
      root.host.remove();
    });

    it('takes focus from the heading of the page being left', async () => {
      api = mockApi({ routes: routes() });
      // The Last seen frame focused its heading on entry; it is still there
      // while the list renders after Back.
      const left = document.createElement('h1');
      left.tabIndex = -1;
      document.body.append(left);
      const root = await leaveAndReturn(() => left.focus());
      await waitUntil(
        () => deepActive() === root.querySelector('p.last-seen a'),
        `focus on the Last seen link, not ${deepActive()?.tagName}`
      );
      left.remove();
      root.host.remove();
    });

    it('lands on the heading when Back returns to an entry entered directly', async () => {
      api = mockApi({ routes: routes() });
      history.replaceState(null, '', '/console/devices?runner=online');
      history.pushState(null, '', '/console/devices?sort=last_seen');
      const root = await back();
      const el = root.host;
      const h1 = (): Element | null | undefined =>
        root
          .querySelector('console-route-skeleton')
          ?.shadowRoot?.querySelector('h1');
      await waitUntil(
        () => h1() && deepActive() === h1(),
        `focus on the heading, not ${deepActive()?.tagName}`
      );
      el.remove();
    });

    it('keeps focus the person moved while the list loaded', async () => {
      api = mockApi({ routes: routes() });
      const other = document.createElement('button');
      document.body.append(other);
      const root = await leaveAndReturn();
      other.focus();
      await waitUntil(() => root.querySelector('p.last-seen a'));
      await new Promise((r) => setTimeout(r, 300));
      expect(document.activeElement).to.equal(other);
      other.remove();
      root.host.remove();
    });

    it('does not move focus on a fresh load', async () => {
      api = mockApi({ routes: routes() });
      history.replaceState(null, '', '/console/devices?runner=online');
      (document.activeElement as HTMLElement | null)?.blur();
      const root = await mount();
      await new Promise((r) => setTimeout(r, 300));
      expect(deepActive() === root.querySelector('p.last-seen a')).to.equal(
        false
      );
    });
  });

  describe('Ask owners dismissal', () => {
    const evidence = {
      path: /\/evidence$/,
      body: (call: RecordedCall) => ({
        fingerprint: call.path.split('/')[5],
        gaps: ['missing'],
        token: 'a'.repeat(64),
        recipients: [{ id: 'owner-1', name: 'Jane Doe', role: 'Owner' }],
        assignments: [],
      }),
    };
    const deepActive = (): Element | null => {
      let active: Element | null = document.activeElement;
      while (active?.shadowRoot?.activeElement)
        active = active.shadowRoot.activeElement;
      return active;
    };
    const skeleton = (root: ShadowRoot): ShadowRoot =>
      root.querySelector('console-route-skeleton')!.shadowRoot!;

    async function openFromMore(root: ShadowRoot): Promise<HTMLDialogElement> {
      const summary =
        skeleton(root).querySelector<HTMLElement>('.more summary')!;
      summary.focus();
      await sendKeys({ press: 'Enter' });
      const askLink = (): HTMLAnchorElement | undefined =>
        [
          ...skeleton(root).querySelectorAll<HTMLAnchorElement>('.more a'),
          ...root.querySelectorAll<HTMLAnchorElement>('a'),
        ].find((a) => a.href.includes('dialog=ask-owners'));
      await waitUntil(askLink, 'Ask owners link');
      askLink()!.focus();
      await sendKeys({ press: 'Enter' });
      await waitUntil(() => root.querySelector('dialog')?.open, 'opens');
      const dialog = root.querySelector('dialog')!;
      await waitUntil(() => text(root).includes('Jane Doe · Owner'), 'rows');
      return dialog;
    }

    for (const how of ['Escape', 'Cancel'] as const) {
      it(`returns focus to More after ${how} from More`, async () => {
        api = mockApi({ routes: [...routes(), evidence] });
        const root = await mount();
        await openFromMore(root);
        if (how === 'Escape') await sendKeys({ press: 'Escape' });
        else {
          const cancel = [...root.querySelectorAll('dialog sl-button')].find(
            (b) => b.textContent?.trim() === 'Cancel'
          ) as HTMLElement;
          cancel.focus();
          await sendKeys({ press: 'Enter' });
        }
        await waitUntil(() => !root.querySelector('dialog'), 'dialog closes');
        await new Promise((r) => setTimeout(r, 1000));
        expect(
          deepActive() === skeleton(root).querySelector('.more summary'),
          `focus on More, not ${deepActive()?.tagName}`
        ).to.equal(true);
        expect(location.search).not.to.contain('dialog=');
      });

      it(`clears the address and lands on the heading after cold ${how}`, async () => {
        history.replaceState(null, '', '/console/devices?dialog=ask-owners');
        api = mockApi({ routes: [...routes(), evidence] });
        const el = await fixture<DeviceCoverage>(
          html`<device-coverage></device-coverage>`
        );
        const root = el.shadowRoot!;
        await waitUntil(() => root.querySelector('dialog')?.open, 'opens');
        await waitUntil(() => text(root).includes('Jane Doe · Owner'), 'rows');
        if (how === 'Escape') await sendKeys({ press: 'Escape' });
        else
          (
            [...root.querySelectorAll('dialog sl-button')].find(
              (b) => b.textContent?.trim() === 'Cancel'
            ) as HTMLElement
          ).click();
        await waitUntil(() => !root.querySelector('dialog'), 'dialog closes');
        expect(location.search).not.to.contain('dialog=');
        expect(
          deepActive() === skeleton(root).querySelector('h1'),
          `focus on the heading, not ${deepActive()?.tagName}`
        ).to.equal(true);
        expect(api.callsTo(/\/follow-up$/)).to.have.length(0);
      });
    }
  });
});
